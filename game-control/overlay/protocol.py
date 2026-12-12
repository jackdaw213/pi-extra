"""Wire formats of the overlay. Pure functions, no Qt: the tests need no display.

Indicator socket ($XDG_RUNTIME_DIR/computer-use-linux-indicator.sock), a drop-in for the
upstream computer-use-linux-indicator (agent-sh/computer-use-linux, src/indicator.rs):

- one JSON datagram per action: {"agent", "tool", "x", "y", "space": [w, h], "keys", "text"}
- {"capture": "begin"} and {"capture": "end"} around every screen capture. The overlay
  answers "begin" on the same socket with b"shown" or b"empty".

Pill (shared contract, game-control/PLAN-desktop-agent.md):

- in, on $GAME_CONTROL_PILL_DIR/pill.sock (default /tmp/game-control/pill.sock):
  {"kind": "status" | "thinking" | "text" | "step" | "takeover" | "clear",
   "state": ..., "text": ..., "seconds": ..., "source": ...}
- out, to $GAME_CONTROL_PILL_DIR/pill-events.sock: {"event": "stop" | "pause" | "resume"}
  A missing listener is not an error.

KDE agent (game-control/agent): one more kind, "ask", for the ask panel under the pill:
  {"kind": "ask", "state": "open" | "answer" | "close", "text": <question>}
  and the answer text in {"kind": "text"} messages. Out, to pill-events.sock:
  {"event": "ask", "text": <question>} (Enter) and {"event": "ask_hide"} (Esc).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Optional

# Name used in help and error text, as the upstream binary uses its own name.
BIN = "computer-use-linux-indicator"
USAGE_EXIT = 2

HELP = """computer-use-linux-indicator: the on-screen overlay that shows an agent's actions.

Usage:
  computer-use-linux-indicator

The computer-use-linux server starts it on the first desktop action and sends it one event per action. It shows nothing until an event arrives and exits after ten idle minutes. One instance runs per session. It takes no arguments.

This is the game-control overlay (game-control/overlay/overlay.py). It also draws the Pi status pill.

Options:
  -h, --help  Print this help and exit.
"""

SOCKET_NAME = "computer-use-linux-indicator.sock"
CAPTURE_REPLY_SHOWN = b"shown"
CAPTURE_REPLY_EMPTY = b"empty"
PILL_SOCKET_NAME = "pill.sock"
PILL_EVENTS_SOCKET_NAME = "pill-events.sock"

MAX_DATAGRAM = 16_384
PILL_KINDS = ("status", "thinking", "text", "step", "takeover", "clear", "ask")
PILL_STATES = ("idle", "thinking", "acting", "paused", "done", "error", "stopped")
PILL_EVENTS = ("stop", "pause", "resume")
ASK_STATES = ("open", "answer", "close")
ASK_EVENTS = ("ask", "ask_hide")
ASK_TEXT_LIMIT = 4_000
PILL_TEXT_LIMIT = 4_000
PILL_SOURCE_LIMIT = 40
TAKEOVER_MAX_SECONDS = 3_600

# Agent colours, as upstream's agent_color(). The fallback is upstream's too.
AGENT_COLORS = {
    "claude": (0xE0, 0x8A, 0x67),
    "codex": (0x4C, 0x9D, 0xFF),
    "opencode": (0x8B, 0xD4, 0x7E),
    "gemini": (0x8A, 0xB4, 0xF8),
    "antigravity": (0x8A, 0xB4, 0xF8),
    "hermes": (0xF2, 0xC1, 0x4E),
    "pi": (0xC0, 0x8A, 0xF0),
}
DEFAULT_AGENT_COLOR = (0x9B, 0x8C, 0xFF)


class UsageError(Exception):
    """A command line the overlay does not accept. The message is shown after the binary name."""


def parse_invocation(arguments: list[str]) -> str:
    """Return "run" or "help", or raise UsageError. Same rules as upstream's parse_invocation.

    `-h` or `--help` before `--` prints help, wherever it is. Any other option, or any
    argument at all, is refused. Nothing runs before the command line is validated.
    """
    options_end = arguments.index("--") if "--" in arguments else len(arguments)
    options = arguments[:options_end]
    if any(arg in ("-h", "--help") for arg in options):
        return "help"
    for arg in options:
        if len(arg) > 1 and arg.startswith("-"):
            raise UsageError(f"unknown option '{arg}'")
    rest = options + arguments[options_end + 1 :]
    if rest:
        raise UsageError(f"unexpected argument '{rest[0]}'")
    return "run"


@dataclass
class IndicatorEvent:
    """One indicator datagram. `capture` is "begin", "end" or None."""

    capture: Optional[str] = None
    agent: str = ""
    tool: str = ""
    x: Optional[int] = None
    y: Optional[int] = None
    space: Optional[tuple[int, int]] = None
    keys: list[str] = field(default_factory=list)
    text: Optional[str] = None


def _int_or_none(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return int(value)


def parse_indicator(data: bytes) -> Optional[IndicatorEvent]:
    """Parse one indicator datagram. None when it is not a valid event (it is then dropped).

    Fields of the wrong type are dropped, the rest is kept, as serde does upstream with
    unknown or mistyped optional fields it cannot read.
    """
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    event = IndicatorEvent()
    capture = raw.get("capture")
    if capture is not None:
        if capture not in ("begin", "end"):
            return None
        event.capture = capture
    agent = raw.get("agent")
    event.agent = agent if isinstance(agent, str) else ""
    tool = raw.get("tool")
    event.tool = tool if isinstance(tool, str) else ""
    event.x = _int_or_none(raw.get("x"))
    event.y = _int_or_none(raw.get("y"))
    space = raw.get("space")
    if isinstance(space, list) and len(space) == 2:
        w, h = _int_or_none(space[0]), _int_or_none(space[1])
        if w is not None and h is not None and w >= 0 and h >= 0:
            event.space = (w, h)
    keys = raw.get("keys")
    if isinstance(keys, list):
        event.keys = [key for key in keys if isinstance(key, str)]
    text = raw.get("text")
    if isinstance(text, str):
        event.text = text
    return event


def agent_color(agent: str) -> tuple[int, int, int]:
    """The accent colour of an agent, by its display name (exact match, lowercase), as upstream."""
    return AGENT_COLORS.get(agent.lower(), DEFAULT_AGENT_COLOR)


@dataclass
class PillMessage:
    kind: str
    state: str = ""
    text: str = ""
    seconds: int = 0
    source: str = "extension"


def parse_pill(data: bytes) -> Optional[PillMessage]:
    """Parse one pill datagram. None when it is not valid (it is then dropped)."""
    if len(data) > MAX_DATAGRAM:
        return None
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    if kind not in PILL_KINDS:
        return None
    state = raw.get("state", "")
    if kind == "status" and state not in PILL_STATES:
        return None
    if kind == "ask" and state not in ASK_STATES:
        return None
    text = raw.get("text", "")
    if not isinstance(text, str):
        text = ""
    source = raw.get("source", "extension")
    if not isinstance(source, str):
        source = "extension"
    seconds = _int_or_none(raw.get("seconds", 0)) or 0
    seconds = min(max(seconds, 0), TAKEOVER_MAX_SECONDS)
    return PillMessage(
        kind=kind,
        state=state if isinstance(state, str) else "",
        text=text[:PILL_TEXT_LIMIT],
        seconds=seconds,
        source=source[:PILL_SOURCE_LIMIT],
    )


def encode_event(name: str) -> bytes:
    """A pill event datagram. Only the names in PILL_EVENTS exist."""
    if name not in PILL_EVENTS:
        raise ValueError(f"unknown pill event {name!r}")
    return json.dumps({"event": name}).encode("utf-8")


def encode_ask(text: str) -> bytes:
    """The ask event: the question typed in the panel (clipped to ASK_TEXT_LIMIT characters)."""
    return json.dumps({"event": "ask", "text": text[:ASK_TEXT_LIMIT]}).encode("utf-8")


def encode_ask_hide() -> bytes:
    """The ask_hide event: the operator closed the panel with Esc."""
    return json.dumps({"event": "ask_hide"}).encode("utf-8")
