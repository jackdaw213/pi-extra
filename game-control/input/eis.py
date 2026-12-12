#!/usr/bin/env python3
"""Keyboard and pointer input for game-control, through KWin's EIS interface.

KWin's private D-Bus method org.kde.KWin.EIS.RemoteDesktop.connectToEIS returns
a libei file descriptor with no portal dialog. This daemon keeps one libei
sender context alive and serves JSON-lines commands on a Unix socket. It holds
no portal token, so parallel processes do not compete for one.

Usage:
  eis.py serve  [--socket PATH] [--idle-exit SECONDS] [--ydotoold-socket PATH | --no-ydotoold]
  eis.py client '<json>'        [--socket PATH]   (use - to read JSON from stdin)
  eis.py ensure [--socket PATH] [--ydotoold-socket PATH]

  The client starts the daemon detached (setsid) when the socket is absent.
  The daemon exits after 10 minutes without a client. Every command gets one
  reply line: {"ok": true, ...} or {"ok": false, "error": "..."}.

  The daemon also serves a ydotool-compatible datagram socket (ydotoold's wire
  format, see bin/ydotool). It is on by default at /tmp/game-control/.ydotool_socket.
  "ensure" starts the daemon unless that socket already answers.

Credit and license
------------------
The libei binding (ctypes prototypes, seat and device negotiation, device
replacement handling, ping/pong sync and the press-before-release workaround
for a replaced device) and the one-pixel approach before an absolute move are
adapted from kwin-mcp, src/kwin_mcp/input.py (https://github.com/isac322/kwin-mcp):

MIT License

Copyright (c) 2026 Byeonghoon Yoo

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import fcntl
import json
import math
import os
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

# Same folder: the takeover watcher's journal writer (input/takeover.py).
from takeover import append_span

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

STATE_DIR = "/tmp/game-control"
DEFAULT_SOCKET = os.path.join(STATE_DIR, "input.sock")
SOCKET_ENV = "GAME_CONTROL_INPUT_SOCKET"
LOCK_NAME = "input.lock"
LOG_NAME = "input.log"

IDLE_EXIT_S = 600.0  # daemon exits after this long without a client
CLIENT_IDLE_S = 120.0  # a silent client is dropped after this long; its keys are released
MAX_LINE_BYTES = 65536
MAX_HOLD_MS = 30000
MAX_TYPE_CHARS = 2000
MAX_CHORD_KEYS = 8
MAX_MOVE_PX = 10000
MAX_ABS_COORD = 100000
MAX_SCROLL_PX = 10000
MAX_SCROLL_CLICKS = 100
KEY_GAP_S = 0.01  # between two presses of one chord or hold
KEY_TAP_S = 0.012  # between press and release of a tap
TYPE_GAP_S = 0.02  # between two typed characters
CLICK_S = 0.025  # between press and release of a click
ABS_APPROACH_PX = 1  # a same-position absolute move is a no-op in KWin
REPLACEMENT_WAIT_S = 1.0  # wait for KWin to replace a removed or paused device
HANDSHAKE_TIMEOUT_S = 5.0
SYNC_TIMEOUT_S = 1.0
WHEEL_UNIT = 120  # libei counts discrete scroll in 120ths of a detent
KEY_MAX = 0x2FF
DAEMON_START_TIMEOUT_S = 15.0
CLIENT_TIMEOUT_S = 60.0
SELECT_TICK_S = 1.0
DGRAM_HOLD_TIMEOUT_S = 5.0  # keys a ydotool client pressed are released after this much silence

# ydotool's wire format: one struct input_event per datagram, native layout
# (24 bytes on 64-bit Linux: timeval, type, code, value). Other sizes are ignored,
# as ydotoold ignores them.
YDOTOOL_EVENT = struct.Struct("@llHHi")
EV_SYN = 0
EV_KEY = 1
EV_REL = 2
SYN_REPORT = 0
REL_X = 0
REL_Y = 1
REL_HWHEEL = 0x06
REL_WHEEL = 0x08
INT32_MIN = -(2**31)  # ydotool's absolute move starts with this relative value
DEFAULT_YDOTOOLD_SOCKET = os.path.join(STATE_DIR, ".ydotool_socket")
# Ops that send input. Each one is recorded as a span in the takeover journal, so the
# takeover watcher does not take our own input for the operator's (input/takeover.py).
INJECTING_OPS = frozenset({"key", "chord", "hold", "type", "move_rel", "move_abs", "button", "scroll", "release_all", "shutdown"})


class CommandError(ValueError):
    """A bad command. Nothing was sent."""


class InputError(RuntimeError):
    """KWin or libei could not take an event."""


class EISLost(InputError):
    """KWin closed the EIS connection. The daemon cannot send input any more."""


class Shutdown(BaseException):
    """SIGTERM or SIGINT. A BaseException, so command handlers do not swallow it."""


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------

# Linux evdev names and codes for codes 1..255 (linux/input-event-codes.h).
# Codes above 255 are given as JSON integers only.
_EVDEV_KEYS: dict[str, int] = {
    "KEY_RESERVED": 0, "KEY_ESC": 1, "KEY_1": 2, "KEY_2": 3,
    "KEY_3": 4, "KEY_4": 5, "KEY_5": 6, "KEY_6": 7,
    "KEY_7": 8, "KEY_8": 9, "KEY_9": 10, "KEY_0": 11,
    "KEY_MINUS": 12, "KEY_EQUAL": 13, "KEY_BACKSPACE": 14, "KEY_TAB": 15,
    "KEY_Q": 16, "KEY_W": 17, "KEY_E": 18, "KEY_R": 19,
    "KEY_T": 20, "KEY_Y": 21, "KEY_U": 22, "KEY_I": 23,
    "KEY_O": 24, "KEY_P": 25, "KEY_LEFTBRACE": 26, "KEY_RIGHTBRACE": 27,
    "KEY_ENTER": 28, "KEY_LEFTCTRL": 29, "KEY_A": 30, "KEY_S": 31,
    "KEY_D": 32, "KEY_F": 33, "KEY_G": 34, "KEY_H": 35,
    "KEY_J": 36, "KEY_K": 37, "KEY_L": 38, "KEY_SEMICOLON": 39,
    "KEY_APOSTROPHE": 40, "KEY_GRAVE": 41, "KEY_LEFTSHIFT": 42, "KEY_BACKSLASH": 43,
    "KEY_Z": 44, "KEY_X": 45, "KEY_C": 46, "KEY_V": 47,
    "KEY_B": 48, "KEY_N": 49, "KEY_M": 50, "KEY_COMMA": 51,
    "KEY_DOT": 52, "KEY_SLASH": 53, "KEY_RIGHTSHIFT": 54, "KEY_KPASTERISK": 55,
    "KEY_LEFTALT": 56, "KEY_SPACE": 57, "KEY_CAPSLOCK": 58, "KEY_F1": 59,
    "KEY_F2": 60, "KEY_F3": 61, "KEY_F4": 62, "KEY_F5": 63,
    "KEY_F6": 64, "KEY_F7": 65, "KEY_F8": 66, "KEY_F9": 67,
    "KEY_F10": 68, "KEY_NUMLOCK": 69, "KEY_SCROLLLOCK": 70, "KEY_KP7": 71,
    "KEY_KP8": 72, "KEY_KP9": 73, "KEY_KPMINUS": 74, "KEY_KP4": 75,
    "KEY_KP5": 76, "KEY_KP6": 77, "KEY_KPPLUS": 78, "KEY_KP1": 79,
    "KEY_KP2": 80, "KEY_KP3": 81, "KEY_KP0": 82, "KEY_KPDOT": 83,
    "KEY_ZENKAKUHANKAKU": 85, "KEY_102ND": 86, "KEY_F11": 87, "KEY_F12": 88,
    "KEY_RO": 89, "KEY_KATAKANA": 90, "KEY_HIRAGANA": 91, "KEY_HENKAN": 92,
    "KEY_KATAKANAHIRAGANA": 93, "KEY_MUHENKAN": 94, "KEY_KPJPCOMMA": 95, "KEY_KPENTER": 96,
    "KEY_RIGHTCTRL": 97, "KEY_KPSLASH": 98, "KEY_SYSRQ": 99, "KEY_RIGHTALT": 100,
    "KEY_LINEFEED": 101, "KEY_HOME": 102, "KEY_UP": 103, "KEY_PAGEUP": 104,
    "KEY_LEFT": 105, "KEY_RIGHT": 106, "KEY_END": 107, "KEY_DOWN": 108,
    "KEY_PAGEDOWN": 109, "KEY_INSERT": 110, "KEY_DELETE": 111, "KEY_MACRO": 112,
    "KEY_MUTE": 113, "KEY_VOLUMEDOWN": 114, "KEY_VOLUMEUP": 115, "KEY_POWER": 116,
    "KEY_KPEQUAL": 117, "KEY_KPPLUSMINUS": 118, "KEY_PAUSE": 119, "KEY_SCALE": 120,
    "KEY_KPCOMMA": 121, "KEY_HANGEUL": 122, "KEY_HANJA": 123, "KEY_YEN": 124,
    "KEY_LEFTMETA": 125, "KEY_RIGHTMETA": 126, "KEY_COMPOSE": 127, "KEY_STOP": 128,
    "KEY_AGAIN": 129, "KEY_PROPS": 130, "KEY_UNDO": 131, "KEY_FRONT": 132,
    "KEY_COPY": 133, "KEY_OPEN": 134, "KEY_PASTE": 135, "KEY_FIND": 136,
    "KEY_CUT": 137, "KEY_HELP": 138, "KEY_MENU": 139, "KEY_CALC": 140,
    "KEY_SETUP": 141, "KEY_SLEEP": 142, "KEY_WAKEUP": 143, "KEY_FILE": 144,
    "KEY_SENDFILE": 145, "KEY_DELETEFILE": 146, "KEY_XFER": 147, "KEY_PROG1": 148,
    "KEY_PROG2": 149, "KEY_WWW": 150, "KEY_MSDOS": 151, "KEY_COFFEE": 152,
    "KEY_ROTATE_DISPLAY": 153, "KEY_CYCLEWINDOWS": 154, "KEY_MAIL": 155, "KEY_BOOKMARKS": 156,
    "KEY_COMPUTER": 157, "KEY_BACK": 158, "KEY_FORWARD": 159, "KEY_CLOSECD": 160,
    "KEY_EJECTCD": 161, "KEY_EJECTCLOSECD": 162, "KEY_NEXTSONG": 163, "KEY_PLAYPAUSE": 164,
    "KEY_PREVIOUSSONG": 165, "KEY_STOPCD": 166, "KEY_RECORD": 167, "KEY_REWIND": 168,
    "KEY_PHONE": 169, "KEY_ISO": 170, "KEY_CONFIG": 171, "KEY_HOMEPAGE": 172,
    "KEY_REFRESH": 173, "KEY_EXIT": 174, "KEY_MOVE": 175, "KEY_EDIT": 176,
    "KEY_SCROLLUP": 177, "KEY_SCROLLDOWN": 178, "KEY_KPLEFTPAREN": 179, "KEY_KPRIGHTPAREN": 180,
    "KEY_NEW": 181, "KEY_REDO": 182, "KEY_F13": 183, "KEY_F14": 184,
    "KEY_F15": 185, "KEY_F16": 186, "KEY_F17": 187, "KEY_F18": 188,
    "KEY_F19": 189, "KEY_F20": 190, "KEY_F21": 191, "KEY_F22": 192,
    "KEY_F23": 193, "KEY_F24": 194, "KEY_PLAYCD": 200, "KEY_PAUSECD": 201,
    "KEY_PROG3": 202, "KEY_PROG4": 203, "KEY_ALL_APPLICATIONS": 204, "KEY_SUSPEND": 205,
    "KEY_CLOSE": 206, "KEY_PLAY": 207, "KEY_FASTFORWARD": 208, "KEY_BASSBOOST": 209,
    "KEY_PRINT": 210, "KEY_HP": 211, "KEY_CAMERA": 212, "KEY_SOUND": 213,
    "KEY_QUESTION": 214, "KEY_EMAIL": 215, "KEY_CHAT": 216, "KEY_SEARCH": 217,
    "KEY_CONNECT": 218, "KEY_FINANCE": 219, "KEY_SPORT": 220, "KEY_SHOP": 221,
    "KEY_ALTERASE": 222, "KEY_CANCEL": 223, "KEY_BRIGHTNESSDOWN": 224, "KEY_BRIGHTNESSUP": 225,
    "KEY_MEDIA": 226, "KEY_SWITCHVIDEOMODE": 227, "KEY_KBDILLUMTOGGLE": 228, "KEY_KBDILLUMDOWN": 229,
    "KEY_KBDILLUMUP": 230, "KEY_SEND": 231, "KEY_REPLY": 232, "KEY_FORWARDMAIL": 233,
    "KEY_SAVE": 234, "KEY_DOCUMENTS": 235, "KEY_BATTERY": 236, "KEY_BLUETOOTH": 237,
    "KEY_WLAN": 238, "KEY_UWB": 239, "KEY_UNKNOWN": 240, "KEY_VIDEO_NEXT": 241,
    "KEY_VIDEO_PREV": 242, "KEY_BRIGHTNESS_CYCLE": 243, "KEY_BRIGHTNESS_AUTO": 244, "KEY_DISPLAY_OFF": 245,
    "KEY_WWAN": 246, "KEY_RFKILL": 247, "KEY_MICMUTE": 248,
}

_BUTTONS: dict[str, int] = {"left": 0x110, "right": 0x111, "middle": 0x112}  # BTN_LEFT..
_BUTTON_NAMES: dict[int, str] = {code: name for name, code in _BUTTONS.items()}

# Friendly names that the evdev table does not spell out.
_ALIASES: dict[str, int] = {
    "return": 28,
    "esc": 1,
    "escape": 1,
    "ctrl": 29,
    "control": 29,
    "lctrl": 29,
    "rctrl": 97,
    "shift": 42,
    "lshift": 42,
    "rshift": 54,
    "alt": 56,
    "lalt": 56,
    "ralt": 100,
    "altgr": 100,
    "super": 125,
    "meta": 125,
    "win": 125,
    "lsuper": 125,
    "rsuper": 126,
    "del": 111,
    "ins": 110,
    "pgup": 104,
    "pgdn": 109,
    "page_up": 104,
    "page_down": 109,
    "bksp": 14,
    "caps": 58,
    "capslock": 58,
}

_CODE_NAMES: dict[int, str] = {code: name for name, code in _EVDEV_KEYS.items()}
_SHIFT = _EVDEV_KEYS["KEY_LEFTSHIFT"]
_ENTER = _EVDEV_KEYS["KEY_ENTER"]
_TAB = _EVDEV_KEYS["KEY_TAB"]
_SPACE = _EVDEV_KEYS["KEY_SPACE"]

# US QWERTY: (unshifted chars, shifted chars, evdev codes), one row per key row.
_ROWS: tuple[tuple[str, str, tuple[int, ...]], ...] = (
    ("`1234567890-=", "~!@#$%^&*()_+", (41, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13)),
    ("qwertyuiop[]\\", "QWERTYUIOP{}|", (16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 43)),
    ("asdfghjkl;'", 'ASDFGHJKL:"', (30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40)),
    ("zxcvbnm,./", "ZXCVBNM<>?", (44, 45, 46, 47, 48, 49, 50, 51, 52, 53)),
)

# Character -> (evdev code, needs shift) for every character type can produce.
_CHAR_KEYS: dict[str, tuple[int, bool]] = {}
for _normal, _shifted, _codes in _ROWS:
    for _char, _code in zip(_normal, _codes, strict=True):
        _CHAR_KEYS[_char] = (_code, False)
    for _char, _code in zip(_shifted, _codes, strict=True):
        _CHAR_KEYS[_char] = (_code, True)
_CHAR_KEYS[" "] = (_SPACE, False)
_CHAR_KEYS["\t"] = (_TAB, False)
_CHAR_KEYS["\n"] = (_ENTER, False)


def key_code(spec: object) -> int:
    """Return the evdev code for a JSON integer or a key name.

    A JSON integer is an evdev code (1..767). A string is a name: KEY_A, a, enter,
    ctrl, F5, and so on (case-insensitive). A shifted symbol such as "!" is refused:
    send it with type, or as a chord with shift.
    """
    if isinstance(spec, bool):
        raise CommandError("key must be an evdev code or a key name, not a boolean")
    if isinstance(spec, int):
        if 1 <= spec <= KEY_MAX:
            return spec
        raise CommandError(f"evdev code {spec} is outside 1..{KEY_MAX}")
    if not isinstance(spec, str):
        raise CommandError("key must be an evdev code (integer) or a key name (string)")
    name = spec.strip()
    if not name:
        raise CommandError("key name is empty")
    low = name.lower()
    if (code := _ALIASES.get(low)) is not None:
        return code
    if len(low) == 1 and low in _CHAR_KEYS:
        code, shifted = _CHAR_KEYS[low]
        if shifted:
            raise CommandError(
                f"{name!r} needs shift; send it with type, or as a chord with shift"
            )
        return code
    key = name.upper()
    if not key.startswith("KEY_"):
        key = "KEY_" + key
    if (code := _EVDEV_KEYS.get(key)) is not None:
        return code
    raise CommandError(
        f"unknown key {name!r}; use an evdev code (integer) or a name such as KEY_A, a, enter, ctrl"
    )


def key_name(code: int) -> str:
    """Return the evdev name of a code, for replies and status."""
    return _CODE_NAMES.get(code, f"code:{code}")


def key_list(value: object, what: str = "keys") -> list[int]:
    """Resolve a JSON list of keys to evdev codes. Duplicates and empty lists are refused."""
    if not isinstance(value, list) or not value:
        raise CommandError(f"{what} must be a non-empty list of keys")
    if len(value) > MAX_CHORD_KEYS:
        raise CommandError(f"{what} takes at most {MAX_CHORD_KEYS} keys")
    codes = [key_code(item) for item in value]
    if len(set(codes)) != len(codes):
        raise CommandError(f"{what} lists the same key twice")
    return codes


def text_keys(text: str) -> list[tuple[int, bool]]:
    """Return (evdev code, needs shift) for each character, on a US layout.

    Refuses the whole text, naming every character it cannot type, before any key is sent.
    """
    bad = list(dict.fromkeys(char for char in text if char not in _CHAR_KEYS))
    if bad:
        shown = ", ".join(repr(char) for char in bad)
        raise CommandError(
            f"type cannot type {shown} on the US layout; send those with key names or change the text"
        )
    return [_CHAR_KEYS[char] for char in text]


# ---------------------------------------------------------------------------
# Command validation helpers
# ---------------------------------------------------------------------------


def _require(msg: dict[str, Any], field_name: str) -> Any:
    if field_name not in msg:
        raise CommandError(f"missing field {field_name!r}")
    return msg[field_name]


def _choice(msg: dict[str, Any], field_name: str, options: tuple[str, ...], default: str) -> str:
    value = msg.get(field_name, default)
    if value not in options:
        raise CommandError(f"{field_name} must be one of {', '.join(options)}")
    return value


_MISSING: Any = object()  # default marker: the field is required


def _int_field(msg: dict[str, Any], field_name: str, limit: int, default: Any = _MISSING) -> int:
    value = msg.get(field_name, default) if default is not _MISSING else _require(msg, field_name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise CommandError(f"{field_name} must be an integer")
    if abs(value) > limit:
        raise CommandError(f"{field_name} must be within ±{limit}")
    return value


def _num_field(msg: dict[str, Any], field_name: str, limit: float, default: Any = _MISSING) -> float:
    value = msg.get(field_name, default) if default is not _MISSING else _require(msg, field_name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CommandError(f"{field_name} must be a number")
    if not math.isfinite(value):
        raise CommandError(f"{field_name} must be finite")
    if abs(value) > limit:
        raise CommandError(f"{field_name} must be within ±{limit:g}")
    return float(value)


def _button_name(msg: dict[str, Any]) -> str:
    name = _require(msg, "button")
    if name not in _BUTTONS:
        raise CommandError("button must be left, right or middle")
    return name


# ---------------------------------------------------------------------------
# Backend interface
# ---------------------------------------------------------------------------


class Backend(ABC):
    """Where events go. LibeiBackend sends them to KWin; tests use a fake one."""

    name = "abstract"

    @abstractmethod
    def key(self, code: int, pressed: bool) -> None:
        """Press or release a key on the keyboard device."""

    @abstractmethod
    def button(self, code: int, pressed: bool) -> None:
        """Press or release a button (evdev BTN_* code)."""

    @abstractmethod
    def move_rel(self, dx: int, dy: int) -> None:
        """Move the pointer by a relative delta."""

    @abstractmethod
    def move_abs(self, x: float, y: float) -> None:
        """Move the pointer to KWin global logical coordinates."""

    @abstractmethod
    def scroll(self, dx: float, dy: float, discrete: bool) -> None:
        """Scroll: pixels when smooth, wheel clicks when discrete. Positive dy is down."""

    def wait(self, seconds: float) -> None:
        """Pause for input timing. A live backend keeps processing KWin events meanwhile."""
        time.sleep(max(0.0, seconds))

    def pump(self) -> None:
        """Handle events KWin already sent, without blocking."""

    def sync(self) -> bool:
        """Wait until KWin has handled every request sent so far."""
        return True

    def devices(self) -> list[dict[str, Any]]:
        """Describe the devices KWin offered."""
        return []

    @property
    def disconnected(self) -> bool:
        return False

    def fileno(self) -> int | None:
        """A file descriptor to watch in the server loop, or None."""
        return None

    def close(self) -> None:
        """Release devices and the KWin connection."""


# ---------------------------------------------------------------------------
# Controller: validation, held-state bookkeeping, and the command set
# ---------------------------------------------------------------------------


class Controller:
    """Runs commands against a backend and tracks what is held down.

    Only keys and buttons this controller pressed are tracked. release_all
    releases them in reverse press order. A refused command sends no event.
    """

    def __init__(
        self,
        backend: Backend,
        log: Callable[[str], None] | None = None,
        mark: Callable[[float, float], None] | None = None,
    ) -> None:
        self._b = backend
        self._mark = mark  # records (begin, end) of each injection; None in tests
        self._keys: dict[int, str] = {}  # press order; value: "json" or "ydotool"
        self._buttons: dict[str, str] = {}
        self._frame: dict[int, int] = {}  # relative axes of the ydotool frame being built
        self._abs_pending = False  # a ydotool absolute move's reset frame came first
        self._dgram_at: float | None = None  # last ydotool datagram (monotonic)
        self._log = log or (lambda _message: None)
        self.fatal = False
        self.stop_requested = False
        self._ops: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "ping": self._op_ping,
            "status": self._op_status,
            "key": self._op_key,
            "chord": self._op_chord,
            "hold": self._op_hold,
            "type": self._op_type,
            "move_rel": self._op_move_rel,
            "move_abs": self._op_move_abs,
            "button": self._op_button,
            "scroll": self._op_scroll,
            "release_all": self._op_release_all,
            "shutdown": self._op_shutdown,
        }

    # -- entry points -------------------------------------------------------

    def handle_line(self, raw: bytes) -> dict[str, Any]:
        """Parse one JSON line and run it."""
        try:
            msg = json.loads(raw)
        except ValueError as exc:
            return {"ok": False, "error": f"not JSON: {exc}"}
        return self.handle(msg)

    def handle(self, msg: object) -> dict[str, Any]:
        """Run one command. Never raises except Shutdown."""
        started = time.time()
        reply = self._handle(msg)
        if isinstance(msg, dict) and msg.get("op") in INJECTING_OPS:
            self.span(started, time.time())
        return reply

    def span(self, begin: float, end: float) -> None:
        """Record one injection in the takeover journal. Never raises."""
        if self._mark is None:
            return
        try:
            self._mark(begin, end)
        except Exception:  # the journal must never stop input
            pass

    def _handle(self, msg: object) -> dict[str, Any]:
        try:
            if not isinstance(msg, dict):
                raise CommandError("a command is a JSON object with an 'op' field")
            op = msg.get("op")
            handler = self._ops.get(op) if isinstance(op, str) else None
            if handler is None:
                raise CommandError(f"unknown op {op!r}; ops: {', '.join(self._ops)}")
            reply = handler(msg)
            reply.setdefault("ok", True)
            return reply
        except CommandError as exc:
            return {"ok": False, "error": str(exc)}
        except EISLost as exc:
            self._lost(str(exc))
            return {"ok": False, "error": str(exc), "fatal": True}
        except InputError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # keep serving; the traceback goes to the log
            self._log(f"internal error in op {msg.get('op')!r}: {type(exc).__name__}: {exc}")
            return {"ok": False, "error": f"internal error: {type(exc).__name__}: {exc}"}

    def pump(self) -> None:
        """Handle KWin events that arrived since the last call."""
        self._b.pump()
        if self._b.disconnected and not self.fatal:
            self._lost("KWin closed the EIS connection")

    def note(self, message: str) -> None:
        """Write a line to the daemon log."""
        self._log(message)

    def release_held(self, reason: str, source: str | None = None) -> None:
        """Release what is held: all of it, or only what one source pressed. Never raises.

        A JSON client's disconnect passes source="json", so it never releases a key
        that a ydotool client holds.
        """
        if not self._keys and not self._buttons:
            return
        started = time.time()
        try:
            result = self.release_all(source)
        except EISLost as exc:
            self._lost(str(exc))
            return
        except InputError as exc:
            self._log(f"{reason}: release failed: {exc}")
            return
        finally:
            self.span(started, time.time())
        self._log(f"{reason}: released {result['released']}")
        for failure in result["failed"]:
            self._log(f"{reason}: could not release {failure}")

    def shutdown(self) -> None:
        """Release everything. Used when the daemon exits."""
        self.release_held("shutdown")

    def fileno(self) -> int | None:
        """The backend's event descriptor, for the server loop to watch."""
        return self._b.fileno()

    def held(self) -> dict[str, list[str]]:
        return {"keys": [key_name(code) for code in self._keys], "buttons": list(self._buttons)}

    def release_all(self, source: str | None = None) -> dict[str, Any]:
        """Release held keys (reverse press order), then held buttons. source limits it to one owner."""
        released: list[str] = []
        failed: list[str] = []
        for code in reversed(list(self._keys)):
            if source is not None and self._keys[code] != source:
                continue
            try:
                self._release_key(code)
            except EISLost:
                raise
            except InputError as exc:
                failed.append(f"{key_name(code)}: {exc}")
            else:
                released.append(key_name(code))
        for name in reversed(list(self._buttons)):
            if source is not None and self._buttons[name] != source:
                continue
            try:
                self._release_button(name)
            except EISLost:
                raise
            except InputError as exc:
                failed.append(f"{name} button: {exc}")
            else:
                released.append(f"{name} button")
        if released:
            self._b.sync()
        return {"released": released, "failed": failed}

    def _lost(self, message: str) -> None:
        self.fatal = True
        self._keys.clear()
        self._buttons.clear()
        self._log(f"fatal: {message}")

    # -- held-state primitives ---------------------------------------------

    def _press_key(self, code: int, source: str = "json") -> None:
        self._b.key(code, True)
        self._keys[code] = source

    def _release_key(self, code: int) -> None:
        if code not in self._keys:
            return
        self._b.key(code, False)
        self._keys.pop(code, None)

    def _release_button(self, name: str) -> None:
        if name not in self._buttons:
            return
        self._b.button(_BUTTONS[name], False)
        self._buttons.pop(name, None)

    def _release_many(self, codes: Iterable[int]) -> None:
        """Release each held code. Attempts every one; raises the first InputError."""
        first: InputError | None = None
        for code in codes:
            try:
                self._release_key(code)
            except EISLost:
                raise
            except InputError as exc:
                first = first or exc
        if first is not None:
            raise first

    def _hold(self, codes: list[int], hold_s: float) -> None:
        """Press codes in order, wait, release in reverse. Releases on any failure."""
        pressed: list[int] = []
        try:
            for index, code in enumerate(codes):
                if index:
                    self._b.wait(KEY_GAP_S)
                self._press_key(code)
                pressed.append(code)
            self._b.wait(hold_s)
        finally:
            self._release_many(reversed(pressed))

    def _require_free(self, codes: Iterable[int]) -> None:
        busy = [key_name(code) for code in codes if code in self._keys]
        if busy:
            raise CommandError(f"{', '.join(busy)} already held; release it first")

    def _hold_button(self, name: str, hold_s: float) -> None:
        self._b.button(_BUTTONS[name], True)
        self._buttons[name] = "json"
        try:
            self._b.wait(hold_s)
        finally:
            self._release_button(name)

    # -- ydotool datagrams --------------------------------------------------

    def ydotool_event(self, etype: int, code: int, value: int) -> None:
        """Apply one struct input_event from a ydotool client. Never raises except Shutdown.

        Keys and buttons press and release as the datagrams say. Relative motion
        and wheel steps are collected until the SYN_REPORT that ends their frame,
        as the kernel's uinput does. A failed event is logged and the next one still runs.
        """
        self._dgram_at = time.monotonic()
        try:
            if etype == EV_SYN:
                if code == SYN_REPORT:
                    self._flush_frame()
            elif etype == EV_REL:
                if code in (REL_X, REL_Y, REL_WHEEL, REL_HWHEEL):
                    self._frame[code] = value
            elif etype == EV_KEY:
                self._flush_frame()
                self._abs_pending = False
                self._ydotool_key(code, value)
        except EISLost as exc:
            self._lost(str(exc))
        except InputError as exc:
            self._log(f"ydotool event refused: {exc}")
        except Exception as exc:  # keep serving; the traceback goes to the log
            self._log(f"internal error in ydotool event: {type(exc).__name__}: {exc}")

    def _ydotool_key(self, code: int, value: int) -> None:
        """Press (value 1) or release (value 0) a key or button. Autorepeat (2) is ignored."""
        if code in _BUTTON_NAMES:
            name = _BUTTON_NAMES[code]
            if value == 1 and name not in self._buttons:
                self._b.button(_BUTTONS[name], True)
                self._buttons[name] = "ydotool"
            elif value == 0 and self._buttons.get(name) == "ydotool":
                self._release_button(name)
            return
        if not 1 <= code <= KEY_MAX:
            return
        if value == 1 and code not in self._keys:
            self._press_key(code, "ydotool")
        elif value == 0 and self._keys.get(code) == "ydotool":
            self._release_key(code)

    def _flush_frame(self) -> None:
        """Send the relative motion or wheel steps collected since the last SYN_REPORT."""
        frame, self._frame = self._frame, {}
        if not frame:
            return
        dx, dy = frame.get(REL_X), frame.get(REL_Y)
        if dx == INT32_MIN or dy == INT32_MIN:
            # ydotool's absolute move: the pointer goes to the corner first, and the
            # next position frame is where it ends up.
            self._abs_pending = True
            return
        if dx is not None or dy is not None:
            x, y = dx or 0, dy or 0
            if self._abs_pending:
                self._abs_pending = False
                if abs(x) <= MAX_ABS_COORD and abs(y) <= MAX_ABS_COORD:
                    self._move_abs(float(x), float(y))
            elif (x or y) and abs(x) <= MAX_MOVE_PX and abs(y) <= MAX_MOVE_PX:
                self._b.move_rel(x, y)
        wheel_x, wheel_y = frame.get(REL_HWHEEL, 0), -frame.get(REL_WHEEL, 0)  # ydotool: up is positive
        if wheel_x or wheel_y:
            clicks_x = max(-MAX_SCROLL_CLICKS, min(MAX_SCROLL_CLICKS, wheel_x))
            clicks_y = max(-MAX_SCROLL_CLICKS, min(MAX_SCROLL_CLICKS, wheel_y))
            self._b.scroll(float(clicks_x), float(clicks_y), True)

    def release_stale_ydotool(self, now: float | None = None) -> None:
        """Release what a ydotool client pressed once it has been silent for a while.

        A client that dies between a press and its release would leave a key down.
        Never raises.
        """
        if self._dgram_at is None:
            return
        now = time.monotonic() if now is None else now
        if now - self._dgram_at < DGRAM_HOLD_TIMEOUT_S:
            return
        self._dgram_at = None
        self._frame = {}
        self._abs_pending = False
        if any(owner == "ydotool" for owner in (*self._keys.values(), *self._buttons.values())):
            self.release_held("ydotool client silent", source="ydotool")

    # -- operations ---------------------------------------------------------

    def _op_ping(self, _msg: dict[str, Any]) -> dict[str, Any]:
        return {"pong": True, "pid": os.getpid()}

    def _op_status(self, _msg: dict[str, Any]) -> dict[str, Any]:
        return {
            "backend": self._b.name,
            "devices": self._b.devices(),
            "held": self.held(),
            "fatal": self.fatal,
        }

    def _op_key(self, msg: dict[str, Any]) -> dict[str, Any]:
        code = key_code(_require(msg, "code"))
        action = _choice(msg, "action", ("press", "release", "tap"), "tap")
        if action == "release":
            was_held = code in self._keys
            self._release_key(code)
            return {"key": key_name(code), "was_held": was_held}
        self._require_free([code])
        if action == "press":
            self._press_key(code)
            return {"key": key_name(code), "held": self.held()}
        self._hold([code], KEY_TAP_S)
        return {"key": key_name(code)}

    def _op_chord(self, msg: dict[str, Any]) -> dict[str, Any]:
        codes = key_list(_require(msg, "keys"))
        self._require_free(codes)
        self._hold(codes, KEY_TAP_S)
        return {"keys": [key_name(code) for code in codes]}

    def _op_hold(self, msg: dict[str, Any]) -> dict[str, Any]:
        codes = key_list(_require(msg, "keys"))
        ms = _require(msg, "ms")
        if isinstance(ms, bool) or not isinstance(ms, int) or not 0 <= ms <= MAX_HOLD_MS:
            raise CommandError(f"ms must be an integer from 0 to {MAX_HOLD_MS}")
        self._require_free(codes)
        self._hold(codes, ms / 1000.0)
        return {"keys": [key_name(code) for code in codes], "ms": ms}

    def _op_type(self, msg: dict[str, Any]) -> dict[str, Any]:
        text = _require(msg, "text")
        if not isinstance(text, str):
            raise CommandError("text must be a string")
        if len(text) > MAX_TYPE_CHARS:
            raise CommandError(f"text is longer than {MAX_TYPE_CHARS} characters")
        sequence = text_keys(text)
        needed = {code for code, _shift in sequence}
        if any(shift for _code, shift in sequence):
            needed.add(_SHIFT)
        self._require_free(needed)
        for index, (code, shift) in enumerate(sequence):
            if index:
                self._b.wait(TYPE_GAP_S)
            self._hold([_SHIFT, code] if shift else [code], KEY_TAP_S)
        return {"typed": len(sequence)}

    def _op_move_rel(self, msg: dict[str, Any]) -> dict[str, Any]:
        dx = _int_field(msg, "dx", MAX_MOVE_PX)
        dy = _int_field(msg, "dy", MAX_MOVE_PX)
        if dx or dy:
            self._b.move_rel(dx, dy)
        return {"dx": dx, "dy": dy}

    def _op_move_abs(self, msg: dict[str, Any]) -> dict[str, Any]:
        x = _num_field(msg, "x", MAX_ABS_COORD)
        y = _num_field(msg, "y", MAX_ABS_COORD)
        self._move_abs(x, y)
        return {"x": x, "y": y}

    def _move_abs(self, x: float, y: float) -> None:
        if not self._buttons:
            # KWin ignores an absolute move to the current position, so a client
            # keeps a stale pointer position. Step off first (kwin-mcp, see credit).
            self._b.move_abs(x - ABS_APPROACH_PX if x > 0 else x + ABS_APPROACH_PX, y)
        self._b.move_abs(x, y)

    def _op_button(self, msg: dict[str, Any]) -> dict[str, Any]:
        name = _button_name(msg)
        action = _choice(msg, "action", ("press", "release", "click"), "click")
        if action == "release":
            was_held = name in self._buttons
            self._release_button(name)
            return {"button": name, "was_held": was_held}
        if name in self._buttons:
            raise CommandError(f"{name} button already held; release it first")
        if action == "press":
            self._b.button(_BUTTONS[name], True)
            self._buttons[name] = "json"
            return {"button": name, "held": True}
        self._hold_button(name, CLICK_S)
        return {"button": name}

    def _op_scroll(self, msg: dict[str, Any]) -> dict[str, Any]:
        discrete = msg.get("discrete", False)
        if not isinstance(discrete, bool):
            raise CommandError("discrete must be true or false")
        if discrete:
            dx: float = _int_field(msg, "dx", MAX_SCROLL_CLICKS, default=0)
            dy: float = _int_field(msg, "dy", MAX_SCROLL_CLICKS, default=0)
        else:
            dx = _num_field(msg, "dx", MAX_SCROLL_PX, default=0.0)
            dy = _num_field(msg, "dy", MAX_SCROLL_PX, default=0.0)
        if dx or dy:
            self._b.scroll(dx, dy, discrete)
        return {"dx": dx, "dy": dy, "discrete": discrete}

    def _op_release_all(self, _msg: dict[str, Any]) -> dict[str, Any]:
        result = self.release_all()
        if result["failed"]:
            result["error"] = "could not release: " + "; ".join(result["failed"])
            result["ok"] = False
        return result

    def _op_shutdown(self, _msg: dict[str, Any]) -> dict[str, Any]:
        self.release_all()
        self.stop_requested = True
        return {"stopping": True}


# ---------------------------------------------------------------------------
# libei backend (ctypes)
# ---------------------------------------------------------------------------

_EI_CAP_POINTER = 1 << 0
_EI_CAP_POINTER_ABSOLUTE = 1 << 1
_EI_CAP_KEYBOARD = 1 << 2
_EI_CAP_TOUCH = 1 << 3
_EI_CAP_SCROLL = 1 << 4
_EI_CAP_BUTTON = 1 << 5
_CAP_NAMES: tuple[tuple[int, str], ...] = (
    (_EI_CAP_POINTER, "pointer"),
    (_EI_CAP_POINTER_ABSOLUTE, "pointer_absolute"),
    (_EI_CAP_KEYBOARD, "keyboard"),
    (_EI_CAP_TOUCH, "touch"),
    (_EI_CAP_SCROLL, "scroll"),
    (_EI_CAP_BUTTON, "button"),
)
# Requested from KWin and bound on the seat. Touch is not used, so it is not requested.
_REQUEST_CAPS = _EI_CAP_POINTER | _EI_CAP_POINTER_ABSOLUTE | _EI_CAP_KEYBOARD | _EI_CAP_BUTTON | _EI_CAP_SCROLL

_EI_EVENT_DISCONNECT = 2
_EI_EVENT_SEAT_ADDED = 3
_EI_EVENT_DEVICE_ADDED = 5
_EI_EVENT_DEVICE_REMOVED = 6
_EI_EVENT_DEVICE_PAUSED = 7
_EI_EVENT_DEVICE_RESUMED = 8
_EI_EVENT_PONG = 90

# role -> (name in errors, capability test, preference: lower wins)


@dataclass(eq=False)
class _Device:
    ptr: int
    name: str
    caps: int
    emulating: bool = False
    roles: set[str] = field(default_factory=set)


def _cap(bit: int) -> Callable[[int], bool]:
    return lambda caps: bool(caps & bit)


_ROLES: dict[str, tuple[str, Callable[[int], bool], Callable[[_Device], int]]] = {
        "keyboard": ("keyboard", _cap(_EI_CAP_KEYBOARD), lambda _d: 0),
        # Relative motion needs the POINTER bit. Prefer a device without the absolute bit.
        "relative": ("relative pointer", _cap(_EI_CAP_POINTER), lambda d: 1 if d.caps & _EI_CAP_POINTER_ABSOLUTE else 0),
        "absolute": ("absolute pointer", _cap(_EI_CAP_POINTER_ABSOLUTE), lambda _d: 0),
        "button": ("button", _cap(_EI_CAP_BUTTON), lambda d: 0 if d.caps & _EI_CAP_POINTER else 1),
        "scroll": ("scroll", _cap(_EI_CAP_SCROLL), lambda d: 0 if d.caps & _EI_CAP_POINTER else 1),
}

_SIGNATURES: tuple[tuple[str, Any, list[Any]], ...] = (
    ("ei_new_sender", ctypes.c_void_p, [ctypes.c_void_p]),
    ("ei_configure_name", None, [ctypes.c_void_p, ctypes.c_char_p]),
    ("ei_setup_backend_fd", ctypes.c_int, [ctypes.c_void_p, ctypes.c_int]),
    ("ei_dispatch", None, [ctypes.c_void_p]),
    ("ei_get_fd", ctypes.c_int, [ctypes.c_void_p]),
    ("ei_get_event", ctypes.c_void_p, [ctypes.c_void_p]),
    ("ei_event_get_type", ctypes.c_int, [ctypes.c_void_p]),
    ("ei_event_unref", ctypes.c_void_p, [ctypes.c_void_p]),
    ("ei_unref", ctypes.c_void_p, [ctypes.c_void_p]),
    ("ei_new_ping", ctypes.c_void_p, [ctypes.c_void_p]),
    ("ei_ping", None, [ctypes.c_void_p]),
    ("ei_ping_get_id", ctypes.c_uint64, [ctypes.c_void_p]),
    ("ei_ping_unref", ctypes.c_void_p, [ctypes.c_void_p]),
    ("ei_event_pong_get_ping", ctypes.c_void_p, [ctypes.c_void_p]),
    ("ei_event_get_seat", ctypes.c_void_p, [ctypes.c_void_p]),
    ("ei_seat_has_capability", ctypes.c_int, [ctypes.c_void_p, ctypes.c_uint]),
    ("ei_seat_bind_capabilities", None, [ctypes.c_void_p]),  # variadic, NULL-terminated
    ("ei_event_get_device", ctypes.c_void_p, [ctypes.c_void_p]),
    ("ei_device_get_name", ctypes.c_char_p, [ctypes.c_void_p]),
    ("ei_device_has_capability", ctypes.c_int, [ctypes.c_void_p, ctypes.c_uint]),
    ("ei_device_ref", ctypes.c_void_p, [ctypes.c_void_p]),
    ("ei_device_unref", ctypes.c_void_p, [ctypes.c_void_p]),
    ("ei_device_start_emulating", None, [ctypes.c_void_p, ctypes.c_uint32]),
    ("ei_device_stop_emulating", None, [ctypes.c_void_p]),
    ("ei_device_frame", None, [ctypes.c_void_p, ctypes.c_uint64]),
    ("ei_device_keyboard_key", None, [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int]),
    ("ei_device_button_button", None, [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int]),
    ("ei_device_pointer_motion", None, [ctypes.c_void_p, ctypes.c_double, ctypes.c_double]),
    ("ei_device_pointer_motion_absolute", None, [ctypes.c_void_p, ctypes.c_double, ctypes.c_double]),
    ("ei_device_scroll_delta", None, [ctypes.c_void_p, ctypes.c_double, ctypes.c_double]),
    ("ei_device_scroll_discrete", None, [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32]),
    ("ei_device_scroll_stop", None, [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]),
)

_libei: ctypes.CDLL | None = None


def _load_libei() -> ctypes.CDLL:
    global _libei
    if _libei is None:
        try:
            lib = ctypes.CDLL("libei.so.1")
        except OSError as exc:
            raise InputError(f"libei.so.1 cannot be loaded ({exc}); install libei") from exc
        for name, restype, argtypes in _SIGNATURES:
            func = getattr(lib, name)
            func.restype = restype
            func.argtypes = argtypes
        _libei = lib
    return _libei


def _now_us() -> int:
    return int(time.monotonic() * 1_000_000)


class LibeiBackend(Backend):
    """Input through libei, on the EIS descriptor KWin hands out over D-Bus."""

    name = "libei"

    def __init__(self) -> None:
        self._lib = _load_libei()
        self._ctx = 0
        self._cookie = 0
        self._iface: Any = None
        self._devices: dict[int, _Device] = {}
        self._pongs: set[int] = set()
        self._lost: set[str] = set()  # roles whose device went away and was not replaced yet
        self._disconnected = False
        self._key_origin: dict[int, int] = {}  # code -> device it was pressed on
        self._button_origin: dict[int, int] = {}
        try:
            self._connect()
        except BaseException:
            self.close()
            raise

    # -- setup --------------------------------------------------------------

    def _connect(self) -> None:
        import dbus  # local import: the unit tests run without D-Bus

        try:
            bus = dbus.SessionBus()
            obj = bus.get_object("org.kde.KWin", "/org/kde/KWin/EIS/RemoteDesktop")
            self._iface = dbus.Interface(obj, "org.kde.KWin.EIS.RemoteDesktop")
            result = self._iface.connectToEIS(dbus.Int32(_REQUEST_CAPS))
        except dbus.DBusException as exc:
            raise InputError(f"KWin EIS interface unavailable: {exc}") from exc
        fd = result[0].take()
        self._cookie = int(result[1])
        lib = self._lib
        ctx = lib.ei_new_sender(None)
        if not ctx:
            os.close(fd)
            raise InputError("failed to create the libei context")
        self._ctx = ctx
        lib.ei_configure_name(ctx, b"game-control")
        # libei owns the descriptor from here on, even when setup fails.
        ret = lib.ei_setup_backend_fd(ctx, fd)
        if ret != 0:
            raise InputError(f"ei_setup_backend_fd failed: {ret}")
        self._handshake()

    def _handshake(self) -> None:
        deadline = time.monotonic() + HANDSHAKE_TIMEOUT_S
        while True:
            self._process_events()
            if self._disconnected:
                raise InputError("KWin closed the EIS connection during the handshake")
            if self._ready("keyboard") and all(d.emulating for d in self._devices.values()):
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._pump(min(remaining, 0.2))
        if not self._ready("keyboard"):
            raise InputError("KWin offers no keyboard device on EIS")
        self._lost.clear()

    def close(self) -> None:
        lib = self._lib
        if self._ctx:
            if not self._disconnected:
                for dev in self._devices.values():
                    if dev.emulating:
                        lib.ei_device_stop_emulating(dev.ptr)
            for dev in self._devices.values():
                lib.ei_device_unref(dev.ptr)
            self._devices.clear()
            # Free the context before KWin drops the socket, or libei's last message fails.
            lib.ei_unref(self._ctx)
            self._ctx = 0
        if self._iface is not None and self._cookie:
            import dbus

            with contextlib.suppress(Exception):
                self._iface.disconnect(dbus.Int32(self._cookie))
        self._cookie = 0

    # -- event pump ---------------------------------------------------------

    def fileno(self) -> int | None:
        return self._lib.ei_get_fd(self._ctx) if self._ctx else None

    @property
    def disconnected(self) -> bool:
        return self._disconnected

    def pump(self) -> None:
        self._pump(0.0)

    def wait(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while (remaining := end - time.monotonic()) > 0:
            self._pump(remaining)
            self._raise_if_lost()

    def _pump(self, timeout: float) -> None:
        """Handle queued events, then wait up to timeout for KWin to send more."""
        self._process_events()
        if self._disconnected or not self._ctx:
            return
        readable, _, _ = select.select([self._lib.ei_get_fd(self._ctx)], [], [], max(0.0, timeout))
        if readable:
            self._lib.ei_dispatch(self._ctx)
            self._process_events()

    def _process_events(self) -> None:
        while self._ctx:
            event = self._lib.ei_get_event(self._ctx)
            if not event:
                return
            self._handle_event(event)

    def _handle_event(self, event: int) -> None:
        lib = self._lib
        try:
            etype = lib.ei_event_get_type(event)
            if etype == _EI_EVENT_DISCONNECT:
                self._disconnected = True
            elif etype == _EI_EVENT_SEAT_ADDED:
                self._bind_seat(event)
            elif etype == _EI_EVENT_DEVICE_ADDED:
                self._add_device(event)
            elif etype == _EI_EVENT_DEVICE_REMOVED:
                self._remove_device(event)
            elif etype == _EI_EVENT_DEVICE_PAUSED:
                if (dev := self._devices.get(int(lib.ei_event_get_device(event) or 0))) is not None:
                    dev.emulating = False
                    self._lost.update(dev.roles)
            elif etype == _EI_EVENT_DEVICE_RESUMED:
                if (dev := self._devices.get(int(lib.ei_event_get_device(event) or 0))) is not None and not dev.emulating:
                    lib.ei_device_start_emulating(dev.ptr, 0)
                    dev.emulating = True
            elif etype == _EI_EVENT_PONG:
                ping = lib.ei_event_pong_get_ping(event)
                if ping:
                    self._pongs.add(int(lib.ei_ping_get_id(ping)))
        finally:
            lib.ei_event_unref(event)

    def _bind_seat(self, event: int) -> None:
        lib = self._lib
        seat = lib.ei_event_get_seat(event)
        wanted = [bit for bit in (_EI_CAP_POINTER, _EI_CAP_POINTER_ABSOLUTE, _EI_CAP_KEYBOARD,
                                  _EI_CAP_BUTTON, _EI_CAP_SCROLL)
                  if lib.ei_seat_has_capability(seat, bit)]
        if not wanted:
            return
        args = [ctypes.c_uint(bit) for bit in wanted] + [ctypes.c_void_p(None)]
        lib.ei_seat_bind_capabilities(seat, *args)

    def _add_device(self, event: int) -> None:
        lib = self._lib
        ptr = int(lib.ei_event_get_device(event) or 0)
        if not ptr or ptr in self._devices:
            return
        lib.ei_device_ref(ptr)
        caps = 0
        for bit, _name in _CAP_NAMES:
            if lib.ei_device_has_capability(ptr, bit):
                caps |= bit
        raw_name = lib.ei_device_get_name(ptr)
        name = raw_name.decode(errors="replace") if raw_name else ""
        dev = _Device(ptr=ptr, name=name, caps=caps)
        dev.roles = {role for role, (_n, pred, _p) in _ROLES.items() if pred(caps)}
        self._devices[ptr] = dev

    def _remove_device(self, event: int) -> None:
        ptr = int(self._lib.ei_event_get_device(event) or 0)
        dev = self._devices.pop(ptr, None)
        if dev is None:
            return
        self._lost.update(dev.roles)
        self._lib.ei_device_unref(ptr)

    # -- device selection ---------------------------------------------------

    def _raise_if_lost(self) -> None:
        if self._disconnected:
            raise EISLost("KWin closed the EIS connection; input is unavailable")

    def _ready(self, role: str) -> list[_Device]:
        _name, pred, _pref = _ROLES[role]
        return [d for d in self._devices.values() if d.emulating and pred(d.caps)]

    def _device(self, role: str) -> _Device:
        """Return a usable device for role. Waits briefly for KWin to replace a lost one."""
        name, pred, pref = _ROLES[role]
        self._process_events()
        self._raise_if_lost()
        deadline: float | None = None
        while True:
            ready = self._ready(role)
            if ready:
                self._lost.discard(role)
                return min(ready, key=lambda d: (pref(d), d.ptr))
            present = any(pred(d.caps) for d in self._devices.values())
            if not present and role not in self._lost:
                raise InputError(f"KWin offers no {name} device")
            now = time.monotonic()
            deadline = deadline if deadline is not None else now + REPLACEMENT_WAIT_S
            if now >= deadline:
                raise InputError(
                    f"KWin's {name} device is removed or paused and no replacement "
                    f"arrived within {REPLACEMENT_WAIT_S:g} s"
                )
            self._pump(deadline - now)
            self._raise_if_lost()

    def _frame(self, dev: _Device) -> None:
        self._lib.ei_device_frame(dev.ptr, _now_us())
        self._lib.ei_dispatch(self._ctx)
        self._process_events()

    def _release_replaced(self, send: Callable[[bool], None]) -> None:
        """Release a control whose press came from a removed device.

        KWin 6.7 ignores a release from a device that never pressed the control.
        A press first is absorbed (the control is already down), so the release
        that follows counts (kwin-mcp).
        """
        send(True)
        self.wait(0.01)
        send(False)

    # -- Backend interface --------------------------------------------------

    def key(self, code: int, pressed: bool) -> None:
        dev = self._device("keyboard")
        if pressed:
            self._send_key(dev, code, True)
            self._key_origin[code] = dev.ptr
            return
        origin = self._key_origin.get(code)
        if origin is None or origin in self._devices:
            self._send_key(dev, code, False)
        else:
            self._release_replaced(lambda state: self._send_key(dev, code, state))
        self._key_origin.pop(code, None)

    def _send_key(self, dev: _Device, code: int, pressed: bool) -> None:
        self._lib.ei_device_keyboard_key(dev.ptr, code, 1 if pressed else 0)
        self._frame(dev)

    def button(self, code: int, pressed: bool) -> None:
        dev = self._device("button")
        if pressed:
            self._send_button(dev, code, True)
            self._button_origin[code] = dev.ptr
            return
        origin = self._button_origin.get(code)
        if origin is None or origin in self._devices:
            self._send_button(dev, code, False)
        else:
            self._release_replaced(lambda state: self._send_button(dev, code, state))
        self._button_origin.pop(code, None)

    def _send_button(self, dev: _Device, code: int, pressed: bool) -> None:
        self._lib.ei_device_button_button(dev.ptr, code, 1 if pressed else 0)
        self._frame(dev)

    def move_rel(self, dx: int, dy: int) -> None:
        dev = self._device("relative")
        self._lib.ei_device_pointer_motion(dev.ptr, float(dx), float(dy))
        self._frame(dev)

    def move_abs(self, x: float, y: float) -> None:
        dev = self._device("absolute")
        self._lib.ei_device_pointer_motion_absolute(dev.ptr, float(x), float(y))
        self._frame(dev)

    def scroll(self, dx: float, dy: float, discrete: bool) -> None:
        dev = self._device("scroll")
        if discrete:
            self._lib.ei_device_scroll_discrete(dev.ptr, int(dx) * WHEEL_UNIT, int(dy) * WHEEL_UNIT)
        else:
            self._lib.ei_device_scroll_delta(dev.ptr, float(dx), float(dy))
        self._frame(dev)
        self._lib.ei_device_scroll_stop(dev.ptr, 1, 1)
        self._frame(dev)

    def sync(self) -> bool:
        """Ping KWin and wait for the pong. Returns False if it did not answer in time."""
        if not self._ctx or self._disconnected:
            return False
        lib = self._lib
        ping = lib.ei_new_ping(self._ctx)
        if not ping:
            return False
        try:
            ping_id = int(lib.ei_ping_get_id(ping))
            lib.ei_ping(ping)
            lib.ei_dispatch(self._ctx)
            self._process_events()
            end = time.monotonic() + SYNC_TIMEOUT_S
            while ping_id not in self._pongs and not self._disconnected:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    break
                self._pump(remaining)
            answered = ping_id in self._pongs
            self._pongs.discard(ping_id)
            return answered
        finally:
            lib.ei_ping_unref(ping)

    def devices(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for dev in self._devices.values():
            names = [label for bit, label in _CAP_NAMES if dev.caps & bit]
            out.append({"name": dev.name, "capabilities": names, "ready": dev.emulating})
        return out


# ---------------------------------------------------------------------------
# Socket server and daemon
# ---------------------------------------------------------------------------


def _encode(reply: dict[str, Any]) -> bytes:
    return (json.dumps(reply, separators=(",", ":"), ensure_ascii=True) + "\n").encode()


def parse_input_event(data: bytes) -> tuple[int, int, int] | None:
    """Return (type, code, value) of one ydotool datagram, or None for any other size."""
    if len(data) != YDOTOOL_EVENT.size:
        return None
    _sec, _usec, etype, code, value = YDOTOOL_EVENT.unpack(data)
    return etype, code, value


class YdotoolReceiver:
    """Reads ydotool datagrams from a non-blocking SOCK_DGRAM socket and applies them."""

    MAX_PER_CALL = 4096  # bounded, so one busy sender cannot starve JSON clients

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        sock.setblocking(False)

    def fileno(self) -> int:
        return self._sock.fileno()

    def drain(self, controller: Controller) -> int:
        """Apply every queued datagram. Returns how many were read."""
        count = 0
        started = time.time()
        while count < self.MAX_PER_CALL:
            try:
                data = self._sock.recv(256)
            except BlockingIOError:
                break
            except OSError as exc:
                controller.note(f"ydotool socket read failed: {exc}")
                break
            count += 1
            event = parse_input_event(data)
            if event is not None:
                controller.ydotool_event(*event)
        if count:
            controller.span(started, time.time())
        return count


class Server:
    """Serves one JSON client at a time, and the ydotool socket and KWin events alongside.

    Serial, so JSON commands never interleave. The select loop keeps the ydotool
    socket, the KWin event queue and the stale-key watchdog running while a JSON
    client is connected.
    """

    def __init__(
        self,
        controller: Controller,
        listener: socket.socket,
        *,
        idle_exit_s: float = IDLE_EXIT_S,
        client_idle_s: float = CLIENT_IDLE_S,
        log: Callable[[str], None] | None = None,
        ydotool: YdotoolReceiver | None = None,
    ) -> None:
        self.controller = controller
        self._listener = listener
        self._idle_exit_s = idle_exit_s
        self._client_idle_s = client_idle_s
        self._log = log or (lambda _message: None)
        self._ydotool = ydotool
        self._stop = False
        self._activity = time.monotonic()

    def _extra_fds(self) -> list[int]:
        fds: list[int] = []
        backend_fd = self.controller.fileno()
        if backend_fd is not None:
            fds.append(backend_fd)
        if self._ydotool is not None:
            fds.append(self._ydotool.fileno())
        return fds

    def _service(self, ready: set[int]) -> None:
        """Handle the ready KWin and ydotool descriptors, then the stale-key watchdog."""
        backend_fd = self.controller.fileno()
        if backend_fd is not None and backend_fd in ready:
            self.controller.pump()
        if self._ydotool is not None and self._ydotool.fileno() in ready:
            if self._ydotool.drain(self.controller):
                self._activity = time.monotonic()
        self.controller.release_stale_ydotool()

    def run(self) -> None:
        while not self._stop and not self.controller.fatal:
            watch: list[Any] = [self._listener, *self._extra_fds()]
            ready, _, _ = select.select(watch, [], [], SELECT_TICK_S)
            ready_fds = {item if isinstance(item, int) else item.fileno() for item in ready}
            self._service(ready_fds)
            if self._listener.fileno() in ready_fds:
                conn, _ = self._listener.accept()
                self.serve_connection(conn)
                self._activity = time.monotonic()
                continue
            if self._idle_exit_s > 0 and time.monotonic() - self._activity >= self._idle_exit_s:
                if self._ydotool is not None:
                    self._ydotool.drain(self.controller)  # datagrams already queued still count
                self._log("idle: no client for the idle limit, exiting")
                return
        if self.controller.fatal:
            self._log("stopping: KWin input is gone")
        elif self._stop or self.controller.stop_requested:
            self._log("stopping: shutdown requested by a client")

    def serve_connection(self, conn: socket.socket) -> None:
        """Run commands from one client until it closes. Releases what that client holds on exit."""
        conn.settimeout(self._client_idle_s)
        buf = bytearray()
        last = time.monotonic()
        try:
            while not self._stop:
                newline = buf.find(b"\n")
                if newline < 0:
                    if len(buf) > MAX_LINE_BYTES:
                        conn.sendall(_encode({"ok": False, "error": "command is longer than 64 KiB"}))
                        return
                    ready, _, _ = select.select([conn, *self._extra_fds()], [], [], SELECT_TICK_S)
                    ready_fds = {item if isinstance(item, int) else item.fileno() for item in ready}
                    self._service(ready_fds)
                    if conn.fileno() not in ready_fds:
                        if time.monotonic() - last >= self._client_idle_s:
                            self._log("client idle: dropped")
                            return
                        continue
                    data = conn.recv(65536)
                    if not data:
                        return
                    buf += data
                    last = time.monotonic()
                    continue
                line = bytes(buf[:newline])
                del buf[: newline + 1]
                if not line.strip():
                    continue
                reply = self.controller.handle_line(line)
                conn.sendall(_encode(reply))
                last = time.monotonic()
                if self.controller.stop_requested or self.controller.fatal:
                    self._stop = True
        except OSError as exc:
            self._log(f"client ended: {exc}")
        finally:
            self.controller.release_held("client disconnected", source="json")
            with contextlib.suppress(OSError):
                conn.close()


def ensure_private_dir(path: str) -> None:
    """Create the socket directory with mode 0700, owned by us. Refuses anything else."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        raise InputError(f"{path} is not a directory")
    if st.st_uid != os.getuid():
        raise InputError(f"{path} is not owned by this user")
    if stat.S_IMODE(st.st_mode) != 0o700:
        if os.path.abspath(path) != STATE_DIR:
            raise InputError(f"{path} must have mode 0700 (chmod 700 {path})")
        os.chmod(path, 0o700)


def acquire_lock(path: str) -> int:
    """Hold an exclusive lock for the daemon's lifetime. Returns the fd to keep open."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise InputError("another EIS input daemon is running (lock held)") from None
    return fd


def bind_listener(path: str) -> socket.socket:
    """Bind the Unix socket with mode 0600. Call only while holding the lock."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISSOCK(st.st_mode):
            raise InputError(f"{path} exists and is not a socket")
        os.unlink(path)  # stale: no daemon holds the lock
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_umask = os.umask(0o177)
    try:
        sock.bind(path)
    except BaseException:
        sock.close()
        raise
    finally:
        os.umask(old_umask)
    os.chmod(path, 0o600)
    sock.listen(8)
    return sock


def bind_ydotoold(path: str) -> socket.socket:
    """Bind the ydotool datagram socket with mode 0600. Call only while holding the lock.

    A socket file that still answers belongs to another daemon, so it is refused.
    One that does not answer is stale and is replaced, as ydotoold does.
    """
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISSOCK(st.st_mode):
            raise InputError(f"{path} exists and is not a socket")
        if _ydotool_answers(path):
            raise InputError(f"another ydotool socket is live at {path}")
        os.unlink(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    old_umask = os.umask(0o177)
    try:
        sock.bind(path)
    except BaseException:
        sock.close()
        raise
    finally:
        os.umask(old_umask)
    os.chmod(path, 0o600)
    return sock


def _ydotool_answers(path: str) -> bool:
    """True when a datagram socket is bound at path. connect() on SOCK_DGRAM sends nothing."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        sock.connect(path)
    except OSError:
        return False
    finally:
        sock.close()
    return True


def _log(message: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} eis: {message}", file=sys.stderr, flush=True)


def _journal_mark(begin: float, end: float) -> None:
    """One injection span for the takeover watcher (input/takeover.py). Fails soft."""
    append_span(begin, end, "eis")


def run_daemon(socket_path: str, idle_exit_s: float, ydotoold_path: str | None = None) -> int:
    """Run the daemon in the foreground. Returns the exit status.

    ydotoold_path, when given, is a second socket for ydotool-compatible clients.
    """
    socket_path = os.path.abspath(socket_path)
    state_dir = os.path.dirname(socket_path)
    ensure_private_dir(state_dir)
    if ydotoold_path is not None:
        ydotoold_path = os.path.abspath(ydotoold_path)
    try:
        lock_fd = acquire_lock(os.path.join(state_dir, LOCK_NAME))
    except InputError as exc:
        _log(str(exc))
        return 3
    backend: LibeiBackend | None = None
    controller: Controller | None = None
    listener: socket.socket | None = None
    ydotoold_sock: socket.socket | None = None
    status = 0
    try:
        backend = LibeiBackend()
        listener = bind_listener(socket_path)
        if ydotoold_path is not None:
            ensure_private_dir(os.path.dirname(ydotoold_path))
            ydotoold_sock = bind_ydotoold(ydotoold_path)
        controller = Controller(backend, log=_log, mark=_journal_mark)

        def on_signal(signum: int, _frame: object) -> None:
            raise Shutdown(signal.Signals(signum).name)

        signal.signal(signal.SIGTERM, on_signal)
        signal.signal(signal.SIGINT, on_signal)
        names = [f"{d['name']} [{', '.join(d['capabilities'])}]" for d in backend.devices()]
        served = f"{socket_path}" + (f" and ydotool socket {ydotoold_path}" if ydotoold_path else "")
        _log(f"ready on {served}; devices: {'; '.join(names) or 'none'}")
        receiver = YdotoolReceiver(ydotoold_sock) if ydotoold_sock is not None else None
        server = Server(controller, listener, idle_exit_s=idle_exit_s, log=_log, ydotool=receiver)
        server.run()
        if controller.fatal:
            status = 1
    except Shutdown as exc:
        _log(f"{exc}: exiting")
    except InputError as exc:
        _log(f"error: {exc}")
        status = 2
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, signal.SIG_IGN)  # cleanup must finish
        if controller is not None:
            controller.shutdown()
        if backend is not None:
            with contextlib.suppress(Exception):
                backend.close()
        if listener is not None:
            listener.close()
            with contextlib.suppress(OSError):
                os.unlink(socket_path)
        if ydotoold_sock is not None:
            ydotoold_sock.close()
            with contextlib.suppress(OSError):
                os.unlink(ydotoold_path)
        os.close(lock_fd)
    return status


# ---------------------------------------------------------------------------
# Client: send one command, starting the daemon when the socket is absent
# ---------------------------------------------------------------------------


def _connect(path: str) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(path)
    except BaseException:
        sock.close()
        raise
    return sock


def start_daemon(socket_path: str, ydotoold_path: str | None = DEFAULT_YDOTOOLD_SOCKET) -> subprocess.Popen[bytes]:
    """Start the daemon detached (own session). Its output goes to the log file."""
    state_dir = os.path.dirname(os.path.abspath(socket_path))
    ensure_private_dir(state_dir)
    log_fd = os.open(os.path.join(state_dir, LOG_NAME), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    args = [sys.executable, os.path.abspath(__file__), "serve", "--socket", socket_path]
    args += ["--ydotoold-socket", ydotoold_path] if ydotoold_path else ["--no-ydotoold"]
    try:
        return subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=log_fd,
            stderr=log_fd,
            cwd="/",
            start_new_session=True,
            close_fds=True,
        )
    finally:
        os.close(log_fd)


def _log_tail(socket_path: str) -> str:
    path = os.path.join(os.path.dirname(os.path.abspath(socket_path)), LOG_NAME)
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()[-5:]
    except OSError:
        return "(no log)"
    return "".join(lines).strip()


def connect_or_start(socket_path: str, *, start: bool = True) -> socket.socket:
    try:
        return _connect(socket_path)
    except (FileNotFoundError, ConnectionRefusedError) as exc:
        if not start:
            raise InputError(f"no daemon at {socket_path}") from exc
    proc = start_daemon(socket_path)
    deadline = time.monotonic() + DAEMON_START_TIMEOUT_S
    while True:
        try:
            return _connect(socket_path)
        except OSError:
            pass
        if proc.poll() is not None:
            raise InputError(f"daemon exited with status {proc.returncode}: {_log_tail(socket_path)}")
        if time.monotonic() > deadline:
            raise InputError(f"daemon did not start in {DAEMON_START_TIMEOUT_S:g} s: {_log_tail(socket_path)}")
        time.sleep(0.05)


def ensure_daemon(socket_path: str, ydotoold_path: str) -> None:
    """Start the daemon unless its ydotool socket already answers. Raises InputError.

    The ydotool socket is bound after the EIS connection is up, so an answer
    means input works. A daemon that predates the ydotool socket holds the lock
    and exits after its idle limit; until then this raises.
    """
    if _ydotool_answers(ydotoold_path):
        return
    proc = start_daemon(socket_path, ydotoold_path)
    deadline = time.monotonic() + DAEMON_START_TIMEOUT_S
    while True:
        if _ydotool_answers(ydotoold_path):
            return
        if proc.poll() is not None:
            raise InputError(f"daemon exited with status {proc.returncode}: {_log_tail(socket_path)}")
        if time.monotonic() > deadline:
            raise InputError(f"daemon did not open {ydotoold_path} in {DAEMON_START_TIMEOUT_S:g} s: {_log_tail(socket_path)}")
        time.sleep(0.05)


def request(socket_path: str, command: dict[str, Any], *, timeout: float = CLIENT_TIMEOUT_S) -> dict[str, Any]:
    """Send one command and return its reply."""
    payload = json.dumps(command, separators=(",", ":")).encode() + b"\n"
    sock = connect_or_start(socket_path)
    with sock:
        sock.settimeout(timeout)
        sock.sendall(payload)
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                raise InputError(f"daemon closed the connection without a reply: {_log_tail(socket_path)}")
            buf += chunk
    reply: dict[str, Any] = json.loads(buf.split(b"\n", 1)[0])
    return reply


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _socket_path(arg: str | None) -> str:
    return arg or os.environ.get(SOCKET_ENV) or DEFAULT_SOCKET


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="KWin EIS input daemon for game-control.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run the daemon in the foreground")
    serve.add_argument("--socket", default=None)
    serve.add_argument("--idle-exit", type=float, default=IDLE_EXIT_S, help="seconds; 0 = never")
    serve.add_argument("--ydotoold-socket", default=DEFAULT_YDOTOOLD_SOCKET, help="ydotool-compatible datagram socket")
    serve.add_argument("--no-ydotoold", action="store_true", help="do not serve the ydotool socket")
    client = sub.add_parser("client", help="send one JSON command and print the reply")
    client.add_argument("json", help="the command, or - to read it from stdin")
    client.add_argument("--socket", default=None)
    ensure = sub.add_parser("ensure", help="start the daemon unless its ydotool socket answers")
    ensure.add_argument("--socket", default=None)
    ensure.add_argument("--ydotoold-socket", default=DEFAULT_YDOTOOLD_SOCKET)
    args = parser.parse_args(argv)

    if args.cmd == "serve":
        ydotoold = None if args.no_ydotoold else args.ydotoold_socket
        return run_daemon(_socket_path(args.socket), args.idle_exit, ydotoold)

    if args.cmd == "ensure":
        try:
            ensure_daemon(_socket_path(args.socket), os.path.abspath(args.ydotoold_socket))
        except InputError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 1
        print(json.dumps({"ok": True, "ydotool_socket": os.path.abspath(args.ydotoold_socket)}))
        return 0

    text = sys.stdin.read() if args.json == "-" else args.json
    try:
        command = json.loads(text)
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": f"not JSON: {exc}"}))
        return 2
    try:
        reply = request(_socket_path(args.socket), command)
    except InputError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps(reply, separators=(",", ":")))
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
