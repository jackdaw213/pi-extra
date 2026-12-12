"""Where the overlay keeps its sockets and lock.

The runtime-directory rule is the launcher's (game-control/index.ts): when $XDG_RUNTIME_DIR
is missing or not writable (the sandbox's /run/user), the overlay uses
~/.cache/game-control/runtime (0700) and makes WAYLAND_DISPLAY absolute first. The overlay
is also started by the Pi extension (pill_bridge.py), which has no launcher, so it applies
the same rule itself. Both then share one socket and one lock.
"""

from __future__ import annotations

import os
from typing import Optional

from protocol import PILL_EVENTS_SOCKET_NAME, PILL_SOCKET_NAME, SOCKET_NAME

DEFAULT_PILL_DIR = "/tmp/game-control"


def _writable_dir(path: str) -> bool:
    return bool(path) and os.path.isdir(path) and os.access(path, os.W_OK)


def ensure_private_dir(path: str) -> str:
    """Create `path` with mode 0700 when missing. Refuse a directory another user owns."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.stat(path)
    if st.st_uid != os.getuid():
        raise PermissionError(f"{path} is not owned by this user")
    if (st.st_mode & 0o777) != 0o700:
        os.chmod(path, 0o700)
    return path


# The platform theme the overlay runs with. Qt's KDE theme (QT_QPA_PLATFORMTHEME=kde) blocks at
# startup on D-Bus round trips and writes KConfig files ("Configuration file ... not writable").
# The generic theme is Qt's own and draws nothing the overlay uses.
QT_THEME = "generic"
KDE_DIR_DEFAULT = "/tmp/game-control/kde-xdg"


def qt_environment(env: dict[str, str], home: str) -> None:
    """Set the environment Qt needs before QGuiApplication starts, in place. The same rules as bin/kde-run.

    The theme is forced, whatever the session set. The XDG config, data and state dirs are
    replaced by writable copies when the real ones are read-only (the sandbox makes ~/.config
    read-only), so nothing this process writes can meet a read-only config file.
    """
    env["QT_QPA_PLATFORMTHEME"] = QT_THEME
    base = env.get("GAME_CONTROL_KDE_DIR") or KDE_DIR_DEFAULT
    cfg = env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    data = env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    state = env.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state")
    if not _writable_dir(cfg):
        copy = _private_copy(base, "config")
        if copy:
            env["XDG_CONFIG_DIRS"] = f"{cfg}:{env.get('XDG_CONFIG_DIRS') or '/etc/xdg'}"
            env["XDG_CONFIG_HOME"] = copy
    if not _writable_dir(data):
        copy = _private_copy(base, "data")
        if copy:
            env["XDG_DATA_DIRS"] = f"{data}:{env.get('XDG_DATA_DIRS') or '/usr/local/share:/usr/share'}"
            env["XDG_DATA_HOME"] = copy
    if not _writable_dir(state):
        copy = _private_copy(base, "state")
        if copy:
            env["XDG_STATE_HOME"] = copy


def _private_copy(base: str, name: str) -> Optional[str]:
    """A private directory under the writable base, created when missing. None when it cannot be."""
    path = os.path.join(base, name)
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
    except OSError:
        return None
    return path


def fix_environment(env: dict[str, str], home: str) -> str:
    """Apply the launcher's runtime rules to `env` in place and return the runtime directory."""
    xdg = env.get("XDG_RUNTIME_DIR", "")
    if _writable_dir(xdg):
        return xdg
    wayland = env.get("WAYLAND_DISPLAY", "")
    if xdg and wayland and not wayland.startswith("/"):
        env["WAYLAND_DISPLAY"] = os.path.join(xdg, wayland)
    cache = env.get("XDG_CACHE_HOME") or os.path.join(home, ".cache")
    runtime = ensure_private_dir(os.path.join(cache, "game-control", "runtime"))
    env["XDG_RUNTIME_DIR"] = runtime
    return runtime


def indicator_socket(runtime: str) -> str:
    return os.path.join(runtime, SOCKET_NAME)


def indicator_lock(runtime: str) -> str:
    """The single-instance lock (upstream: the socket path with `.lock`)."""
    return os.path.join(runtime, SOCKET_NAME[: -len(".sock")] + ".lock")


def capture_lock(runtime: str) -> str:
    """The capture lock (upstream: the socket path with `.capture`)."""
    return os.path.join(runtime, SOCKET_NAME[: -len(".sock")] + ".capture")


def pill_dir(env: dict[str, str]) -> str:
    return env.get("GAME_CONTROL_PILL_DIR") or DEFAULT_PILL_DIR


def pill_socket(directory: str) -> str:
    return os.path.join(directory, PILL_SOCKET_NAME)


def pill_events_socket(directory: str) -> str:
    return os.path.join(directory, PILL_EVENTS_SOCKET_NAME)
