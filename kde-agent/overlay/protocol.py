"""Wire formats of the overlay. Pure functions, no Qt: the tests need no display.

Indicator socket ($XDG_RUNTIME_DIR/computer-use-linux-indicator.sock), a drop-in for the
upstream computer-use-linux-indicator (agent-sh/computer-use-linux, src/indicator.rs):

- one JSON datagram per action: {"agent", "tool", "x", "y", "space": [w, h], "keys", "text"}
- {"capture": "begin"} and {"capture": "end"} around every screen capture. The overlay
  answers "begin" on the same socket with b"shown" or b"empty".

Pill (the contract between Pi, the KDE agent and the overlay):

- in, on $KDE_AGENT_PILL_DIR/pill.sock (default /tmp/kde-agent/pill.sock):
  {"kind": "status" | "thinking" | "text" | "step" | "remark" | "takeover" | "clear",
   "state": ..., "text": ..., "seconds": ..., "source": ..., "tool": ...}
  A "step" with "tool": true is a tool call: it counts toward the island's "Step N". Other steps do not.
  A "remark" is the short text the model writes before a tool call (at most 200 characters on the wire).
- out, to $KDE_AGENT_PILL_DIR/pill-events.sock: {"event": "stop" | "pause" | "resume"}
  A missing listener is not an error.

KDE agent (kde-agent/agent): one more kind, "ask", for the ask panel under the pill:
  {"kind": "ask", "state": "open" | "answer" | "close", "text": <question>}
  and the answer text in {"kind": "text"} messages. Out, to pill-events.sock:
  {"event": "ask", "text": <question>} (Enter), {"event": "ask_hide"} (Esc, or the field closed by
  itself: idle, or the pointer left it with nothing in it) and {"event": "ask_open"} (a click on the
  island opened the field: the daemon takes a screenshot of the focused window at that moment).
  Voice input (kde-agent talk) shows its own states: "listening" (the microphone records), "hearing"
  (speech is heard) and "transcribing" (the take is transcribed). They are not run states: no buttons.
  A follow-up take (the daemon listens again after an answer, with no key press) is {"kind": "status",
  "state": "listening", "followup": true}. The answer stays open; the island shows a small line for it.
  Any other status after that ends the follow-up; "idle" ends it quietly (nothing was heard).

Guide (WP3b): the result cards and the picture-in-picture player.
  {"kind": "cards", "state": "show", "items": [{"n", "title", "channel", "duration", "thumb"}, ...]}
  {"kind": "cards", "state": "hide"}
  {"kind": "pip", "state": "play", "url": <stream URL>, "text": <title>, "corner": "tl"|"tr"|"bl"|"br"}
  {"kind": "pip", "state": "pause" | "resume" | "close"}
  {"kind": "pip", "state": "corner", "corner": ...}
  {"kind": "pip", "state": "size", "width": W}   (854..1920; the height is W * 9 / 16)

The player reports to the daemon on pill-events.sock (out, encode_pip_event):
  {"event": "pip", "state": "playing", "url": <stream URL>}   the video plays
  {"event": "pip", "state": "error", "text": <short error>, "url": <stream URL>}   the retries failed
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

This is the kde-agent overlay (kde-agent/overlay/overlay.py). It also draws the Pi status pill.

Options:
  -h, --help  Print this help and exit.
"""

SOCKET_NAME = "computer-use-linux-indicator.sock"
CAPTURE_REPLY_SHOWN = b"shown"
CAPTURE_REPLY_EMPTY = b"empty"
PILL_SOCKET_NAME = "pill.sock"
PILL_EVENTS_SOCKET_NAME = "pill-events.sock"

MAX_DATAGRAM = 16_384
PILL_KINDS = ("status", "thinking", "text", "step", "remark", "takeover", "clear", "ask", "cards", "pip")
PILL_REMARK_CHARS = 200
PILL_STATES = ("idle", "thinking", "acting", "paused", "done", "error", "stopped", "listening", "hearing", "transcribing")
CARDS_STATES = ("show", "hide")
PIP_STATES = ("play", "pause", "resume", "close", "corner", "size")
CORNERS = ("tl", "tr", "bl", "br")
PIP_DEFAULT_CORNER = "br"
# The player's size: 16:9, 854x480 at least, 1920x1080 at most. The overlay also keeps the output's margins.
PIP_MIN_WIDTH = 854
PIP_MAX_WIDTH = 1920
PIP_DEFAULT_WIDTH = PIP_MIN_WIDTH
PIP_EVENT_STATES = ("playing", "error")
PIP_EVENT_TEXT_CHARS = 200
CARDS_MAX = 9
CARD_TITLE_CHARS = 200
CARD_CHANNEL_CHARS = 120
CARD_DURATION_CHARS = 32
CARD_THUMB_CHARS = 600
PIP_URL_CHARS = 4_000
PILL_EVENTS = ("stop", "pause", "resume")
ASK_STATES = ("open", "answer", "close")
ASK_EVENTS = ("ask", "ask_hide", "ask_open")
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
    items: list = field(default_factory=list)
    url: str = ""
    corner: str = ""
    # A status "listening" that starts a follow-up take (the answer stays on the island).
    followup: bool = False
    # A step that is a tool call (it counts toward the island's "Step N").
    tool: bool = False
    # A picture-in-picture "size" message: the width in pixels (the height follows, see pip_height).
    width: int = 0


def clamp_pip_width(value: int) -> int:
    """A player width in pixels, kept between PIP_MIN_WIDTH and PIP_MAX_WIDTH."""
    return min(max(int(value), PIP_MIN_WIDTH), PIP_MAX_WIDTH)


def pip_height(width: int) -> int:
    """The player's height for a width: 16:9, rounded to the pixel."""
    return int(width * 9 / 16 + 0.5)


def _web_url(value: Any, limit: int) -> Optional[str]:
    """An http(s) URL no longer than `limit`, else None."""
    if not isinstance(value, str) or len(value) > limit:
        return None
    return value if value.startswith(("http://", "https://")) and not any(c.isspace() for c in value) else None


def parse_cards(raw: Any) -> list[dict]:
    """The card items of a cards message: at most CARDS_MAX dicts with n 1..9. Bad items are dropped."""
    if not isinstance(raw, list):
        return []
    items: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict) or len(items) >= CARDS_MAX:
            continue
        number = _int_or_none(entry.get("n"))
        if number is None or not 1 <= number <= CARDS_MAX:
            continue
        items.append({
            "n": number,
            "title": _text(entry.get("title"), CARD_TITLE_CHARS),
            "channel": _text(entry.get("channel"), CARD_CHANNEL_CHARS),
            "duration": _text(entry.get("duration"), CARD_DURATION_CHARS),
            "thumb": _web_url(entry.get("thumb"), CARD_THUMB_CHARS) or "",
        })
    return items


def _text(value: Any, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ""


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
    if kind == "cards" and state not in CARDS_STATES:
        return None
    if kind == "pip" and state not in PIP_STATES:
        return None
    text = raw.get("text", "")
    if not isinstance(text, str):
        text = ""
    if kind == "remark":
        text = text[:PILL_REMARK_CHARS]
    source = raw.get("source", "extension")
    if not isinstance(source, str):
        source = "extension"
    seconds = _int_or_none(raw.get("seconds", 0)) or 0
    seconds = min(max(seconds, 0), TAKEOVER_MAX_SECONDS)
    items: list[dict] = []
    url = ""
    corner = ""
    width = 0
    if kind == "cards":
        items = parse_cards(raw.get("items")) if state == "show" else []
        if state == "show" and not items:
            return None
    if kind == "pip":
        if state == "play":
            # The stream URL is what the player opens: a bad one is refused, not played.
            url = _web_url(raw.get("url"), PIP_URL_CHARS)
            if url is None:
                return None
        corner_raw = raw.get("corner", "")
        if state in ("play", "corner"):
            corner = corner_raw if corner_raw in CORNERS else PIP_DEFAULT_CORNER
            if state == "corner" and corner_raw not in CORNERS:
                return None
        text = text[:CARD_TITLE_CHARS]
    if kind == "pip" and state == "size":
        number = _int_or_none(raw.get("width"))
        if number is None:
            return None
        width = clamp_pip_width(number)
    return PillMessage(
        kind=kind,
        state=state if isinstance(state, str) else "",
        text=text[:PILL_TEXT_LIMIT],
        seconds=seconds,
        source=source[:PILL_SOURCE_LIMIT],
        items=items,
        url=url,
        corner=corner,
        followup=raw.get("followup") is True,
        width=width,
        tool=kind == "step" and raw.get("tool") is True,
    )


def encode_event(name: str) -> bytes:
    """A pill event datagram. Only the names in PILL_EVENTS exist."""
    if name not in PILL_EVENTS:
        raise ValueError(f"unknown pill event {name!r}")
    return json.dumps({"event": name}).encode("utf-8")


def encode_pip_event(state: str, text: str = "", url: str = "") -> bytes:
    """The player's report: "playing" or "error" (with a short text), and the stream URL it is about.

    The daemon ignores a report whose URL is not the video it plays now, so a late report of an older
    video does not change the state of a new one.
    """
    if state not in PIP_EVENT_STATES:
        raise ValueError(f"unknown picture-in-picture state {state!r}")
    record: dict[str, Any] = {"event": "pip", "state": state}
    if text:
        record["text"] = text[:PIP_EVENT_TEXT_CHARS]
    if url:
        record["url"] = url[:PIP_URL_CHARS]
    return json.dumps(record).encode("utf-8")


def encode_ask(text: str) -> bytes:
    """The ask event: the question typed in the panel (clipped to ASK_TEXT_LIMIT characters)."""
    return json.dumps({"event": "ask", "text": text[:ASK_TEXT_LIMIT]}).encode("utf-8")


def encode_ask_hide() -> bytes:
    """The ask_hide event: the operator closed the panel with Esc."""
    return json.dumps({"event": "ask_hide"}).encode("utf-8")


def encode_ask_open() -> bytes:
    """The ask_open event: a click on the island opened the field (the daemon starts a screenshot)."""
    return json.dumps({"event": "ask_open"}).encode("utf-8")
