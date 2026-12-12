"""How far the island sits below the top panel.

Plasma keeps its panels in ~/.config/plasma-org.kde.plasma.desktop-appletsrc: one [Containments][N]
section per panel, with plugin=org.kde.panel and location=3 for a panel on the top edge. The
thickness of a panel is in ~/.config/plasmashellrc, in [PlasmaViews][Panel N][Defaults].

A panel that dodges windows reserves no exclusive zone. The compositor does not move the island
for it, so the overlay moves the island itself.

The files are only read. Any read error counts as no panel (0 px).
"""

from __future__ import annotations

import os
import re
from typing import Callable, Optional

ISLAND_TOP_ENV = "GAME_CONTROL_ISLAND_TOP"
APPLETS_FILE = "plasma-org.kde.plasma.desktop-appletsrc"
VIEWS_FILE = "plasmashellrc"
PANEL_PLUGIN = "org.kde.panel"
# Plasma's location number of a panel on the top edge.
TOP_LOCATION = "3"
# A thickness above this is not a top panel. It is clamped, so a wrong value cannot push the island off screen.
MAX_TOP_PX = 300
# Panels change rarely. The island's offset is read again after this many seconds.
REFRESH_S = 30.0

_CONTAINMENT = re.compile(r"\[Containments\]\[([0-9]+)\]")
_PANEL_DEFAULTS = re.compile(r"\[PlasmaViews\]\[Panel ([0-9]+)\]\[Defaults\]")


def config_home(env: dict[str, str], home: str) -> str:
    """The XDG config folder: $XDG_CONFIG_HOME, else ~/.config."""
    return env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")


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
    applets = _sections(os.path.join(config, APPLETS_FILE), lambda header: _CONTAINMENT.fullmatch(header) is not None)
    if not applets:
        return 0
    views = _sections(os.path.join(config, VIEWS_FILE), lambda header: _PANEL_DEFAULTS.fullmatch(header) is not None)
    best = 0
    for header, keys in applets.items():
        match = _CONTAINMENT.fullmatch(header)
        if match is None or keys.get("plugin") != PANEL_PLUGIN or keys.get("location") != TOP_LOCATION:
            continue
        thickness = views.get(f"[PlasmaViews][Panel {match.group(1)}][Defaults]", {}).get("thickness", "")
        if thickness.isdigit():
            best = max(best, min(int(thickness), MAX_TOP_PX))
    return best


def island_top(env: dict[str, str], config: str) -> int:
    """The island's top offset in px. GAME_CONTROL_ISLAND_TOP wins when it is a whole number (0 = flush top)."""
    raw = env.get(ISLAND_TOP_ENV, "").strip()
    if raw.isdigit():
        return int(raw)
    return top_panel_thickness(config)


class TopOffset:
    """The island's top offset. Read on the first refresh, then again after REFRESH_S seconds."""

    def __init__(self, read: Callable[[], int]) -> None:
        self.read = read
        self.value = 0
        self._checked: Optional[float] = None

    def refresh(self, now: float) -> int:
        """Read the offset when it is due. Returns the current value (px)."""
        if self._checked is None or now - self._checked >= REFRESH_S:
            self._checked = now
            try:
                self.value = max(0, int(self.read()))
            except (OSError, ValueError):
                self.value = 0
        return self.value
