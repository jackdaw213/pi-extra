"""How far the island sits below the top panel, and when it moves to the top edge.

Plasma keeps its panels in ~/.config/plasma-org.kde.plasma.desktop-appletsrc: one [Containments][N]
section per panel, with plugin=org.kde.panel and location=3 for a panel on the top edge. The
thickness of a panel is in ~/.config/plasmashellrc, in [PlasmaViews][Panel N][Defaults].

A panel that dodges windows reserves no exclusive zone. The compositor does not move the island
for it, so the overlay moves the island itself. When KWin reports the top panel (fullscreen.py), that
report wins: the island sits under the panel while it shows and at the top edge while it is hidden,
and it moves the moment the panel shows or hides. Without a report, the config files give the offset.

While a full-screen window is active on the island's output, the island moves up to the top edge
(0 px). It moves back when that window leaves full screen or stops being active. fullscreen.py
reports that state. The move takes MOVE_S seconds. KDE_AGENT_ISLAND_TOP, when set, is the
offset for good: it never moves.

The overlay watches the two files (ConfigWatch). A change is read at once. The files are also read
at least every REFRESH_S seconds. They are only read. Any read error counts as no panel (0 px).
"""

from __future__ import annotations

import os
import re
from typing import Callable, Optional

ISLAND_TOP_ENV = "KDE_AGENT_ISLAND_TOP"
APPLETS_FILE = "plasma-org.kde.plasma.desktop-appletsrc"
VIEWS_FILE = "plasmashellrc"
PANEL_PLUGIN = "org.kde.panel"
# Plasma's location number of a panel on the top edge.
TOP_LOCATION = "3"
# A thickness above this is not a top panel. It is clamped, so a wrong value cannot push the island off screen.
MAX_TOP_PX = 300
# The panel is read again after this many seconds, in case a change was missed. A change is read at once (ConfigWatch).
REFRESH_S = 30.0
# A change of the offset takes this long (ease-out). The same time for the move up and the move back.
MOVE_S = 0.2

_CONTAINMENT = re.compile(r"\[Containments\]\[([0-9]+)\]")
_PANEL_DEFAULTS = re.compile(r"\[PlasmaViews\]\[Panel ([0-9]+)\]\[Defaults\]")


def config_home(env: dict[str, str], home: str) -> str:
    """The XDG config folder: $XDG_CONFIG_HOME, else ~/.config."""
    return env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")


def config_files(config: str) -> tuple[str, str]:
    """The two Plasma files the offset is read from: the panels, then their thickness."""
    return os.path.join(config, APPLETS_FILE), os.path.join(config, VIEWS_FILE)


def _sections(path: str, wanted: Callable[[str], bool]) -> dict[str, dict[str, str]]:
    """The keys of each section of a KConfig file whose header `wanted` accepts. {} when it cannot be read."""
    sections: dict[str, dict[str, str]] = {}
    current: Optional[dict[str, str]] = None
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                line = raw.strip()
                if line.startswith("[") and line.endswith("]"):
                    current = sections.setdefault(line, {}) if wanted(line) else None
                elif current is not None and "=" in line:
                    key, _, value = line.partition("=")
                    current[key.strip()] = value.strip()
    except OSError:
        return {}
    return sections


def top_panel_thickness(config: str) -> int:
    """The largest thickness in logical px of a panel on the top edge. 0 when there is none.

    The panel's screen (lastScreen) is not used. The screen mapping is not clear, so the largest
    top panel counts for every screen.
    """
    applets_path, views_path = config_files(config)
    applets = _sections(applets_path, lambda header: _CONTAINMENT.fullmatch(header) is not None)
    if not applets:
        return 0
    views = _sections(views_path, lambda header: _PANEL_DEFAULTS.fullmatch(header) is not None)
    best = 0
    for header, keys in applets.items():
        match = _CONTAINMENT.fullmatch(header)
        if match is None or keys.get("plugin") != PANEL_PLUGIN or keys.get("location") != TOP_LOCATION:
            continue
        thickness = views.get(f"[PlasmaViews][Panel {match.group(1)}][Defaults]", {}).get("thickness", "")
        if thickness.isdigit():
            best = max(best, min(int(thickness), MAX_TOP_PX))
    return best


def fixed_top(env: dict[str, str]) -> Optional[int]:
    """KDE_AGENT_ISLAND_TOP as a whole number (0 = flush top). None when it is not set or not a whole number."""
    raw = env.get(ISLAND_TOP_ENV, "").strip()
    return int(raw) if raw.isdigit() else None


def island_top(env: dict[str, str], config: str) -> int:
    """The panel's offset in px. KDE_AGENT_ISLAND_TOP wins when it is a whole number (0 = flush top)."""
    fixed = fixed_top(env)
    if fixed is not None:
        return fixed
    return top_panel_thickness(config)


class TopOffset:
    """The island's top offset in px. It eases to a new goal over MOVE_S seconds.

    The goal is the panel's thickness. It is 0 while `fullscreen` is set, on an offset that moves
    (`moves` is True). `moves` is False for a fixed offset (KDE_AGENT_ISLAND_TOP): it never moves.
    The panel is read on the first refresh, after REFRESH_S seconds, and after invalidate().

    `value` is the offset drawn now (whole px). `moving` is True while the offset is on its way.
    """

    def __init__(self, read: Callable[[], int], moves: bool = True) -> None:
        self.read = read
        self.moves = moves
        self.panel = 0
        self.value = 0
        self.moving = False
        self._checked: Optional[float] = None
        self._goal: Optional[int] = None
        self._from = 0.0
        self._at = 0.0
        self._since = 0.0

    def invalidate(self) -> None:
        """Read the panel again at the next refresh (a config file changed)."""
        self._checked = None

    def refresh(self, now: float, fullscreen: bool = False, shown: Optional[int] = None) -> int:
        """Read the panel when it is due, ease toward the goal, and return the offset drawn now (px).

        `shown` is the top panel's height as KWin reports it now (0 = hidden), or None when KWin has not said.
        It wins over the config files on an offset that moves."""
        if self._checked is None or now - self._checked >= REFRESH_S:
            self._checked = now
            try:
                self.panel = max(0, int(self.read()))
            except (OSError, ValueError):
                self.panel = 0
        if not self.moves:
            goal = self.panel
        elif fullscreen:
            goal = 0
        elif shown is not None:
            goal = min(max(0, int(shown)), MAX_TOP_PX)
        else:
            goal = self.panel
        if self._goal is None:
            self._goal = goal
            self._at = float(goal)
        elif goal != self._goal:
            self._goal = goal
            self._from = self._at
            self._since = now
        self.moving = False
        if self._at != self._goal:
            step = (now - self._since) / MOVE_S
            if step >= 1.0:
                self._at = float(self._goal)
            else:
                eased = 1.0 - (1.0 - max(step, 0.0)) ** 3
                self._at = self._from + (self._goal - self._from) * eased
                self.moving = True
        self.value = round(self._at)
        return self.value


class ConfigWatch:
    """Calls `on_change` when one of the two Plasma files changes, so a new thickness shows at once.

    KConfig writes a file by replacing it, which drops the watch on the old file. So each change
    watches the path again. A file that does not exist yet is not watched. The REFRESH_S read finds it.
    The change signal needs the Qt event loop, which the overlay runs.
    """

    def __init__(self, config: str, on_change: Callable[[], None]) -> None:
        from PySide6.QtCore import QFileSystemWatcher

        self.on_change = on_change
        self.watcher = QFileSystemWatcher()
        self.watcher.fileChanged.connect(self._changed)
        for path in config_files(config):
            self._watch(path)

    def _watch(self, path: str) -> None:
        self.watcher.removePath(path)
        if os.path.exists(path):
            self.watcher.addPath(path)

    def _changed(self, path: str) -> None:
        self._watch(path)
        self.on_change()
