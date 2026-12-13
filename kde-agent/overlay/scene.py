"""State and animation of the overlay, as plain Python. No Qt. Time comes from a clock callable,
so the tests step it.

Indicator: the upstream animation of computer-use-linux-indicator (src/bin/computer-use-linux-
indicator/main.rs, struct App and Glide): cursor glide along an arc with a spring ease, click
pulse, keycaps and typing line, fade in and out, idle. The constants keep upstream's names.

Pill: the status pill (our own): state, the stream of thinking and text, the current step, the
takeover countdown, and how present it is (fade in and out).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Callable, Mapping, Optional, Sequence

from protocol import IndicatorEvent, PillMessage, agent_color

Clock = Callable[[], float]

# Indicator timings (upstream main.rs).
IDLE_BEFORE_FADE = 8.0
FADE_IN = 0.2
FADE_OUT = 0.35
PULSE = 0.45
SETTLE = 2.0
KEYS_SHOWN = 2.2
GLIDE = 0.35
EXIT_AFTER_IDLE = 600.0
EDGE = 26
# The top edge strip leaves this much room either side of the island (px), so no glow touches the island.
EDGE_ISLAND_PAD = 12
CURSOR_SIZE = 112.0
BUBBLE_OFFSET = (18.0, 22.0)
BUBBLE_SIZE = (460, 48)
TEXT_LIMIT = 64
TYPED_TAIL = 40

# The island's stale time: a run that sends nothing for this long is no longer shown as working.
PILL_STALE = 600.0


@dataclass(frozen=True)
class Rect:
    """A logical desktop rectangle (one output)."""

    x: float
    y: float
    w: float
    h: float

    def contains(self, point: tuple[float, float]) -> bool:
        px, py = point
        return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h

    def distance(self, point: tuple[float, float]) -> float:
        px, py = point
        dx = max(0.0, self.x - px, px - (self.x + self.w))
        dy = max(0.0, self.y - py, py - (self.y + self.h))
        return math.hypot(dx, dy)


def bounding_box(rects: Sequence[Rect]) -> Optional[Rect]:
    if not rects:
        return None
    left = min(r.x for r in rects)
    top = min(r.y for r in rects)
    right = max(r.x + r.w for r in rects)
    bottom = max(r.y + r.h for r in rects)
    return Rect(left, top, right - left, bottom - top)


def spread(point: tuple[int, int], space: Optional[tuple[int, int]], layout: Optional[Rect]) -> tuple[float, float]:
    """Map a point in screenshot pixels (of a `space`-sized capture) onto the logical layout.

    The capture covers the bounding box of all outputs, as the server's absolute pointer does.
    A point without a capture size is already logical.
    """
    x, y = point
    if space and layout and space[0] > 0 and space[1] > 0:
        return (layout.x + x * layout.w / space[0], layout.y + y * layout.h / space[1])
    return (float(x), float(y))


def output_index(point: tuple[float, float], rects: Sequence[Rect]) -> Optional[int]:
    """The output that holds `point`, else the nearest one. None without outputs."""
    for index, rect in enumerate(rects):
        if rect.contains(point):
            return index
    if not rects:
        return None
    return min(range(len(rects)), key=lambda index: rects[index].distance(point))


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _smoothstep(a: float, b: float, x: float) -> float:
    t = _clamp((x - a) / (b - a), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


class Glide:
    """The cursor's way to a target: a gentle arc, a critically damped ease (upstream Glide)."""

    def __init__(self, start_point: tuple[float, float], to: tuple[float, float], press: bool, start: float) -> None:
        self.start_point = start_point
        self.to = to
        self.press = press
        self.start = start
        dx, dy = to[0] - start_point[0], to[1] - start_point[1]
        dist = math.hypot(dx, dy)
        bend = 0.16 * dist
        nx, ny = (-dy / dist, dx / dist) if dist > 0 else (0.0, 0.0)
        self.ctrl = (
            (start_point[0] + to[0]) / 2.0 + nx * bend,
            (start_point[1] + to[1]) / 2.0 + ny * bend,
        )
        # Never longer than the server waits before the real input.
        self.duration = _clamp(0.16 + dist / 4000.0, 0.2, GLIDE - 0.03)

    def progress(self, now: float) -> float:
        return min((now - self.start) / self.duration, 1.0)

    def position(self, now: float) -> tuple[float, float]:
        def spring(t: float) -> float:
            return 1.0 - (1.0 + 6.0 * t) * math.exp(-6.0 * t)

        e = spring(self.progress(now)) / spring(1.0)
        u = 1.0 - e

        def bezier(a: float, c: float, b: float) -> float:
            return u * u * a + 2.0 * u * e * c + e * e * b

        return (
            bezier(self.start_point[0], self.ctrl[0], self.to[0]),
            bezier(self.start_point[1], self.ctrl[1], self.to[1]),
        )


@dataclass
class IndicatorFrame:
    """What the indicator shows at one instant. Coordinates are logical."""

    active: bool
    alpha: float
    color: tuple[int, int, int]
    cursor: Optional[tuple[float, float]]
    angle: float
    scale: float
    pulse: Optional[tuple[float, float, float]]
    keys: list[str] = field(default_factory=list)
    text: Optional[str] = None
    keys_alpha: float = 0.0
    blink: bool = False


class Indicator:
    """The cursor, the keycaps and the typing line, and the fade (upstream App)."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        now = clock()
        self.agent = ""
        self.tool = ""
        self.cursor: Optional[tuple[float, float]] = None
        self.glide: Optional[Glide] = None
        self.pulse: Optional[tuple[float, tuple[float, float]]] = None
        # (time, ("keys", [...]) or ("text", "..."))
        self.keyboard: Optional[tuple[float, tuple[str, object]]] = None
        self.last_action = now
        self.shown_at = now
        self.fading: Optional[float] = None
        self.active = False

    def cursor_position(self, now: float) -> Optional[tuple[float, float]]:
        if self.glide is not None:
            return self.glide.position(now)
        return self.cursor

    def settling(self, now: float) -> bool:
        return now - self.last_action < SETTLE + GLIDE

    def busy(self, now: float) -> bool:
        return (
            self.glide is not None
            or self.pulse is not None
            or self.fading is not None
            or self.settling(now)
            or now - self.shown_at < FADE_IN
            or self.keyboard is not None
        )

    def opacity(self, now: float) -> float:
        fade_in = min((now - self.shown_at) / FADE_IN, 1.0)
        fade_out = 1.0 if self.fading is None else 1.0 - min((now - self.fading) / FADE_OUT, 1.0)
        return fade_in * fade_out

    def on_event(self, event: IndicatorEvent, layout: Optional[Rect]) -> None:
        now = self.clock()
        self.agent = event.agent
        self.tool = event.tool
        self.last_action = now
        self.fading = None
        if event.keys:
            self.keyboard = (now, ("keys", list(event.keys)))
        elif event.text is not None:
            self.keyboard = (now, ("text", event.text))
        else:
            self.keyboard = None
        if event.x is not None and event.y is not None:
            to = spread((event.x, event.y), event.space, layout)
            start = self.cursor_position(now)
            if start is None:
                # First appearance glides in from a short distance away.
                start = (to[0] + 90.0, to[1] + 120.0)
            press = self.tool in ("click", "drag")
            self.glide = Glide(start, to, press, now)
        if not self.active:
            self.active = True
            self.shown_at = now

    def tick(self, now: float) -> None:
        if self.glide is not None and self.glide.progress(now) >= 1.0:
            if self.glide.press:
                self.pulse = (now, self.glide.to)
            self.cursor = self.glide.to
            self.glide = None
        if self.pulse is not None and now - self.pulse[0] > PULSE:
            self.pulse = None
        if self.keyboard is not None and now - self.keyboard[0] > KEYS_SHOWN:
            self.keyboard = None
        if self.fading is not None and now - self.fading > FADE_OUT:
            self.hide(now)
        elif self.fading is None and self.active and now - self.last_action > IDLE_BEFORE_FADE:
            self.fading = now

    def hide(self, now: float) -> None:
        # A hidden cursor reappears where it was, like a resting hand.
        if self.glide is not None:
            self.cursor = self.glide.to
            self.glide = None
        self.pulse = None
        self.keyboard = None
        self.fading = None
        self.active = False

    def frame(self, now: float) -> IndicatorFrame:
        since = now - self.last_action
        gliding = self.glide is not None
        angle = 4.0 * math.sin(since * 5.0) * math.exp(-since / 0.7) if (not gliding and self.settling(now)) else 0.0
        pressed = self.pulse is not None and now - self.pulse[0] < 0.12
        pulse = None
        if self.pulse is not None:
            t = min((now - self.pulse[0]) / PULSE, 1.0)
            pulse = (t, self.pulse[1][0], self.pulse[1][1])
        text = None
        keys: list[str] = []
        keys_alpha = 0.0
        blink = False
        if self.keyboard is not None:
            at, (kind, payload) = self.keyboard
            age = now - at
            keys_alpha = min(age / 0.12, 1.0) * _clamp((KEYS_SHOWN - age) / 0.3, 0.0, 1.0)
            blink = int(age * 2.5) % 2 == 0
            if kind == "keys":
                keys = list(payload)  # type: ignore[arg-type]
            else:
                text = _typed_tail(str(payload))
        return IndicatorFrame(
            active=self.active,
            alpha=self.opacity(now),
            color=agent_color(self.agent),
            cursor=self.cursor_position(now),
            angle=angle,
            scale=0.88 if pressed else 1.0,
            pulse=pulse,
            keys=keys,
            text=text,
            keys_alpha=keys_alpha,
            blink=blink,
        )


def _typed_tail(text: str) -> str:
    """The typing line: the last 40 characters, with a leading ellipsis when cut."""
    if len(text) <= TYPED_TAIL:
        return text
    return "…" + text[-TYPED_TAIL:]

# ---------------------------------------------------------------------------------------------
# The Dynamic Island. One surface at the top centre. Its shape follows
# what it shows: the current action (Line), the last steps (Line, on hover), the answer (after the
# agent is done: up to a cap, then it scrolls), and the idle line with the last result's title
# (after the answer closes; hover shows the answer again, or the last steps when there is no answer). Thinking is never shown, and text is
# collected silently: it appears when the agent is done. While a run works, the line also shows a counter
# ("Step 3 · 12 s") and the model's last remark (one dim line under the headline).

HIDDEN = "hidden"
LINE = "line"
ANSWER = "answer"
IDLE = "idle"
ERROR = "error"

ISLAND_LINE_W = 640.0
ISLAND_LINE_H = 36.0
# The remark: one dim line under the headline (LINE mode only). The line grows by this much while there is one.
ISLAND_REMARK_H = 24.0
ISLAND_ANSWER_W = 900.0
ISLAND_SIDE = 16.0  # transparent window margin on each side of the widest shape
ISLAND_SHADOW = 16.0  # transparent window margin under the island (its shadow)
ISLAND_WINDOW_W = ISLAND_ANSWER_W + 2 * ISLAND_SIDE
ISLAND_GAP = 8.0  # between the island and what sits under it (cards, the field, the keycap line)
ISLAND_CAP_FRACTION = 0.35
ISLAND_CAP_DEFAULT = 504.0
ISLAND_TEXT_PAD = 20.0
ISLAND_BODY_TOP = 8.0
ISLAND_BODY_BOTTOM = 12.0
ISLAND_RADIUS = 16.0
ISLAND_LIST_ROWS = 4
ISLAND_ROW_H = 24.0
ISLAND_LIST_PAD = 10.0
ISLAND_STEP_KEEP = 5
ISLAND_STEP_CHARS = 200
ISLAND_TEXT_CHARS = 20_000
ISLAND_TITLE_CHARS = 120
ISLAND_ERROR_CHARS = 160
ISLAND_SHAPE_S = 0.2
ISLAND_ERROR_HOLD = 15.0
ISLAND_HOLD_BASE = 8.0
ISLAND_HOLD_PER_LINE = 1.0
ISLAND_HOLD_MAX = 30.0
ISLAND_LINE_PX = 22.0
ISLAND_CHAR_PX = 9.0
ISLAND_ACTIVE = ("thinking", "acting", "paused")
# The voice states of kde-agent talk: the take is listening, hearing speech, or transcribing.
ISLAND_TALK = ("listening", "hearing", "transcribing")
ISLAND_TALK_WORDS = {"listening": "Listening\u2026", "hearing": "Hearing you\u2026", "transcribing": "Munching\u2026"}
# A follow-up take listens under the answer (a small line, 24 px) or, with no answer, in the idle line.
ISLAND_FOLLOW_WORD = "Listening for a follow-up\u2026"
ISLAND_FOLLOW_H = 24.0
ISLAND_LIST_OPACITY = (0.15, 0.35, 0.60, 1.00)
# The island hides after this many seconds with no activity (KDE_AGENT_ISLAND_HIDE_S; 0 = never hide).
ISLAND_HIDE_S = 60.0
ISLAND_HIDE_ENV = "KDE_AGENT_ISLAND_HIDE_S"

Measure = Callable[[str, float], tuple[float, float]]


def elapsed_text(seconds: float) -> str:
    """A run's time: "12 s", and from one minute on "1 m 05 s". Whole seconds, counted down from the start."""
    total = max(0, int(seconds))
    if total < 60:
        return f"{total} s"
    minutes, rest = divmod(total, 60)
    return f"{minutes} m {rest:02d} s"


def counter_text(tool_steps: int, seconds: float) -> str:
    """The line's counter: "Step 3 \u00b7 12 s". Before the first tool step, only the time: "12 s"."""
    time = elapsed_text(seconds)
    return f"Step {tool_steps} \u00b7 {time}" if tool_steps > 0 else time


def collapse(text: str) -> str:
    """Whitespace runs become one space, and the ends are cut."""
    return " ".join(text.split())


def hide_seconds(env: Mapping[str, str]) -> float:
    """The idle time before the island hides. Unset, empty, not a number, or negative: the default (60 s)."""
    raw = env.get(ISLAND_HIDE_ENV, "").strip()
    if not raw:
        return ISLAND_HIDE_S
    try:
        value = float(raw)
    except ValueError:
        return ISLAND_HIDE_S
    if not math.isfinite(value) or value < 0:
        return ISLAND_HIDE_S
    return value


def estimate_measure(text: str, width: float) -> tuple[float, float]:
    """A text size without Qt (tests and the default): about 9 px a character, 22 px a line."""
    per_line = max(1.0, width / ISLAND_CHAR_PX)
    lines = sum(max(1, math.ceil(len(part) / per_line)) for part in text.split("\n"))
    return min(width, len(text) * ISLAND_CHAR_PX), lines * ISLAND_LINE_PX


def rounded_outline(
    x: float, y: float, w: float, h: float, top: float, bottom: float, arc: int = 6
) -> list[tuple[float, float]]:
    """Points around a rectangle with rounded corners (radius `top` above, `bottom` below; 0 = square).

    Clockwise from the top-left corner. Used for the input region and the blur region of a surface.
    """
    tl = min(top, w / 2, h / 2)
    tr = tl
    bl = min(bottom, w / 2, h / 2)
    br = bl

    def fan(cx: float, cy: float, r: float, a0: float, a1: float) -> list[tuple[float, float]]:
        return [
            (cx + r * math.cos(a0 + (a1 - a0) * i / arc), cy + r * math.sin(a0 + (a1 - a0) * i / arc))
            for i in range(arc + 1)
        ]

    points: list[tuple[float, float]] = []
    if tl > 0:
        points += fan(x + tl, y + tl, tl, math.pi, 1.5 * math.pi)
    else:
        points.append((x, y))
    if tr > 0:
        points += fan(x + w - tr, y + tr, tr, 1.5 * math.pi, 2 * math.pi)
    else:
        points.append((x + w, y))
    if br > 0:
        points += fan(x + w - br, y + h - br, br, 0.0, 0.5 * math.pi)
    else:
        points.append((x + w, y + h))
    if bl > 0:
        points += fan(x + bl, y + h - bl, bl, 0.5 * math.pi, math.pi)
    else:
        points.append((x, y + h))
    return points


class Shape:
    """A width and height that move to a target over ISLAND_SHAPE_S with an ease-out (cubic)."""

    def __init__(self, width: float, height: float) -> None:
        self.from_w, self.from_h = width, height
        self.to_w, self.to_h = width, height
        self.start: Optional[float] = None

    def value(self, now: float) -> tuple[float, float]:
        if self.start is None or now - self.start >= ISLAND_SHAPE_S - 1e-6:
            return self.to_w, self.to_h
        t = _clamp((now - self.start) / ISLAND_SHAPE_S, 0.0, 1.0)
        eased = 1.0 - (1.0 - t) ** 3
        return (
            self.from_w + (self.to_w - self.from_w) * eased,
            self.from_h + (self.to_h - self.from_h) * eased,
        )

    def aim(self, width: float, height: float, now: float) -> None:
        if (width, height) == (self.to_w, self.to_h):
            return
        self.from_w, self.from_h = self.value(now)
        self.to_w, self.to_h = width, height
        self.start = now

    def settled(self, now: float) -> bool:
        return self.start is None or now - self.start >= ISLAND_SHAPE_S - 1e-6


@dataclass
class IslandFrame:
    """What the island shows at one instant. The shape is the animated size; target_* is where it goes."""

    presence: float = 0.0
    mode: str = LINE
    expanded: bool = False
    headline: str = ""
    dot: str = "accent"
    bold: bool = True
    rows: list[str] = field(default_factory=list)
    answer: str = ""
    close: bool = False
    paused: bool = False
    active: bool = False
    step_serial: int = 0
    target_w: float = ISLAND_LINE_W
    target_h: float = ISLAND_LINE_H
    shape_w: float = ISLAND_LINE_W
    shape_h: float = ISLAND_LINE_H
    busy: bool = False
    followup: bool = False
    # The line's counter ("Step 3 \u00b7 12 s", dim, at the right) and the remark under the headline ("" = none).
    counter: str = ""
    remark: str = ""


class Island:
    """What the island shows, how big it is and whether it is on screen. Pure: no Qt.

    `measure(text, width)` gives a text's (width, height) when wrapped at `width`. The overlay passes
    the real font's metrics; the default estimates them.
    """

    def __init__(self, measure: Optional[Measure] = None, hide_after: float = ISLAND_HIDE_S) -> None:
        self.measure = measure or estimate_measure
        # The island hides after this much time with no activity. 0 never hides it.
        self.hide_after = max(0.0, float(hide_after))
        # When the island was last active (a message, a hover, a take, the field or a card on screen).
        self.idle_since: Optional[float] = None
        # Cards, a picture-in-picture or the ask field is on screen (the overlay says so, see set_external).
        self.external = False
        self.phase = HIDDEN
        self.status = ""
        self.takeover = 0
        self.error = ""
        self.error_until: Optional[float] = None
        self.steps: list[str] = []
        self.step_serial = 0
        # The run's clock and its tool steps: the counter. None and 0 until a run starts.
        self.run_started: Optional[float] = None
        self.tool_steps = 0
        # The model's short text before a tool call (the latest one of the run). "" = none.
        self.remark = ""
        self.question = ""
        self.answer = ""
        self.title = ""
        self.hovered = False
        self.closes_at: Optional[float] = None
        # A follow-up take listens: the answer stays open (no hold) and a small line shows the take.
        self.follow = False
        self.follow_since: Optional[float] = None
        self.cap_h = ISLAND_CAP_DEFAULT
        self.last_message_at: Optional[float] = None
        self.presence = 0.0
        self.shape = Shape(ISLAND_LINE_W, ISLAND_LINE_H)
        self._shown: Optional[IslandFrame] = None
        self._sizes: dict[tuple[str, int], tuple[float, float]] = {}

    # -- inputs -------------------------------------------------------------

    def apply(self, message: PillMessage, now: float) -> None:
        """One pill message. Kinds the island does not show (thinking, cards, pip) are ignored."""
        self.last_message_at = now
        if message.kind in ("status", "step", "remark", "text", "takeover", "clear", "ask"):
            self.touch(now)
        if message.kind == "clear":
            self.reset()
        elif message.kind == "status":
            self._status(message.state, message.text, now, message.followup)
        elif message.kind == "step":
            self._step(message.text, message.tool)
        elif message.kind == "remark":
            self._remark(message.text)
        elif message.kind == "text":
            self.answer = (self.answer + message.text)[-ISLAND_TEXT_CHARS:]
        elif message.kind == "takeover":
            self._takeover(message.seconds)
        elif message.kind == "ask" and message.state == "open" and self.phase == HIDDEN and self.title:
            # `kde-agent toggle` after the island hid: the idle line (the last title) comes back with the field.
            self.phase = IDLE
        elif message.kind == "ask" and message.state == "answer" and message.text.strip():
            self.question = message.text.strip()[:ISLAND_TITLE_CHARS]

    def reset(self) -> None:
        """A new session (kde-agent new) or a new turn: nothing is left to show."""
        self.phase = HIDDEN
        self.status = ""
        self.takeover = 0
        self.error = ""
        self.error_until = None
        self.steps = []
        self.run_started = None
        self.tool_steps = 0
        self.remark = ""
        self.question = ""
        self.answer = ""
        self.title = ""
        self.closes_at = None
        self.follow = False

    def touch(self, now: float) -> None:
        """Activity now: the idle timer starts again from here."""
        self.idle_since = now

    def set_external(self, busy: bool, now: float) -> None:
        """Cards, a picture-in-picture or the ask field is on screen. A change restarts the idle timer."""
        if busy != self.external:
            self.external = busy
            self.touch(now)

    def set_hover(self, hovered: bool, now: float) -> None:
        if hovered == self.hovered:
            return
        self.hovered = hovered
        self.touch(now)
        # A follow-up take keeps the answer open: its hold starts again only when the take ends.
        if not hovered and self.phase == ANSWER and not self.follow:
            self.closes_at = now + self._hold()

    def close_answer(self) -> None:
        """The close mark: the answer closes into the idle line."""
        if self.phase == ANSWER:
            self.phase = IDLE
            self.closes_at = None
        self.hovered = False

    def toggle_pause(self) -> str:
        """The play/pause button: returns the event to send ("pause" or "resume") and shows it at once."""
        if self._paused_view():
            self.status = "thinking"
            self.takeover = 0
            return "resume"
        self.status = "paused"
        return "pause"

    @property
    def working(self) -> bool:
        """A run or a take is on: the island shows work (the field does not open over it)."""
        return self.status in ISLAND_ACTIVE or self.status in ISLAND_TALK

    @property
    def hidden(self) -> bool:
        """The island is hidden: the ask field does not open from a hover (until a message shows the island)."""
        return self.phase == HIDDEN

    @property
    def active(self) -> bool:
        """Activity that keeps the island on screen: a run or a take, a hover, a takeover, cards, a picture-in-picture
        or the ask field. While it lasts, the idle timer does not run."""
        return self.working or self.hovered or self.takeover > 0 or self.external

    def set_cap(self, height: float) -> None:
        """The answer cap: 35 % of the screen height of the output the island is on."""
        self.cap_h = max(ISLAND_LINE_H * 3, float(height))

    def _status(self, state: str, text: str, now: float, followup: bool = False) -> None:
        if state == "listening" and followup:
            self._follow_listen(now)
            return
        was_follow = self.follow
        self.follow = False  # any other status ends a follow-up take
        if state in ISLAND_ACTIVE or state in ISLAND_TALK:
            if state != "paused":
                self.takeover = 0  # a new state ends a takeover countdown
            self.status = state
            self.error_until = None
            if self.phase != LINE:
                # A new run (or take): its steps, text, remark and counter start empty, and its clock starts now.
                self.phase = LINE
                self.closes_at = None
                self.steps = []
                self.answer = ""
                self.remark = ""
                self.tool_steps = 0
                self.run_started = now
            elif self.run_started is None:
                self.run_started = now
        elif state in ("done", "stopped"):
            self.status = state
            self.takeover = 0
            self.closes_at = None
            self.title = self._result_title("Stopped" if state == "stopped" else "Done")
            if self.answer.strip():
                self.phase = ANSWER
                self.closes_at = now + self._hold()
            else:
                self.phase = IDLE
        elif state == "error":
            self.status = state
            self.takeover = 0
            self.error = (text or "Failed").strip()[:ISLAND_ERROR_CHARS] or "Failed"
            self.title = f"Failed: {self.error}"[:ISLAND_TITLE_CHARS]
            self.phase = ERROR
            self.error_until = now + ISLAND_ERROR_HOLD
        elif state == "idle":
            self.status = "idle"
            self.takeover = 0
            if self.phase in (LINE, ERROR):
                self.phase = IDLE if self.title else HIDDEN
            elif was_follow and self.phase == ANSWER:
                # A follow-up take heard nothing: the answer keeps the rest of its hold (counted from the
                # start of the take), then closes into the idle line. A hover keeps it open as before.
                rest = (self.follow_since if self.follow_since is not None else now) + self._hold()
                if rest <= now:
                    self.phase = IDLE
                    self.closes_at = None
                elif not self.hovered:
                    self.closes_at = rest

    def _follow_listen(self, now: float) -> None:
        """A follow-up take listens after an answer. The answer stays (its hold is paused) and a small line
        says so. With no answer on the island, the idle line says so instead."""
        self.follow = True
        self.follow_since = now
        self.status = "listening"
        self.takeover = 0
        self.error_until = None
        self.closes_at = None
        if self.phase in (HIDDEN, LINE, ERROR):
            self.phase = IDLE

    def _step(self, text: str, tool: bool = False) -> None:
        if tool:
            self.tool_steps += 1
        label = text.strip()[:ISLAND_STEP_CHARS]
        if not label:
            return
        self.steps = (self.steps + [label])[-ISLAND_STEP_KEEP:]
        self.step_serial += 1

    def _remark(self, text: str) -> None:
        """The model's short text before a tool call. The latest one replaces the last; an empty one changes nothing."""
        clean = collapse(text)
        if clean:
            self.remark = clean

    def _takeover(self, seconds: int) -> None:
        self.takeover = max(0, int(seconds))
        if self.takeover > 0 and self.phase in (HIDDEN, IDLE, ERROR):
            self.phase = LINE

    def _result_title(self, fallback: str) -> str:
        """The last result's title: the question, else the first line of the answer."""
        if self.question:
            return self.question
        first = next((line.strip() for line in self.answer.splitlines() if line.strip()), "")
        return (first or fallback)[:ISLAND_TITLE_CHARS]

    # -- time ---------------------------------------------------------------

    def tick(self, now: float, dt: float) -> None:
        """Timers (stale runs, the answer's hold, the error's hold, the idle hide) and the fade in and out."""
        if self.working and self.last_message_at is not None and now - self.last_message_at > PILL_STALE:
            # A Pi that died mid-turn: the line stops claiming work.
            self.status = "idle"
            self.takeover = 0
            if self.phase == LINE:
                self.phase = IDLE if self.title else HIDDEN
        if self.phase == ANSWER and not self.hovered and self.closes_at is not None and now >= self.closes_at:
            self.phase = IDLE
            self.closes_at = None
        if self.phase == ERROR and self.error_until is not None and now >= self.error_until:
            self.phase = IDLE if self.title else HIDDEN
            self.error_until = None
        self._quiet(now)
        if self._mode() != HIDDEN:
            self.presence = min(1.0, self.presence + dt / FADE_IN)
        else:
            self.presence = max(0.0, self.presence - dt / FADE_OUT)

    def _quiet(self, now: float) -> None:
        """Hide the island after hide_after seconds with no activity. The timer restarts when activity ends."""
        if self.idle_since is None:
            self.idle_since = now
        if self.active:
            self.idle_since = now
            return
        if self.hide_after > 0 and self.phase != HIDDEN and now - self.idle_since >= self.hide_after:
            self.phase = HIDDEN
            self.closes_at = None
            self.error_until = None

    def busy(self, now: float) -> bool:
        """Only a fade or a shape change needs fast frames."""
        target = 1.0 if self._mode() != HIDDEN else 0.0
        return self.presence != target or not self.shape.settled(now)

    def frame(self, now: float) -> IslandFrame:
        """The island for this frame. Aims the shape at its target (the animation runs in here)."""
        mode = self._mode()
        if mode != HIDDEN or self._shown is None:
            self._shown = self._content(mode, now)
        content = self._shown
        self.shape.aim(content.target_w, content.target_h, now)
        width, height = self.shape.value(now)
        return replace(
            content,
            presence=self.presence,
            shape_w=width,
            shape_h=height,
            busy=self.busy(now),
        )

    # -- what is shown ------------------------------------------------------

    def _mode(self) -> str:
        if self.phase == IDLE:
            # Hover on the idle line shows the last answer again.
            return ANSWER if self.hovered and self.answer.strip() else IDLE
        return self.phase

    def _paused_view(self) -> bool:
        return self.takeover > 0 or self.status == "paused"

    def _content(self, mode: str, now: float) -> IslandFrame:
        if mode == LINE:
            return self._line_content(now)
        if mode == ANSWER:
            width, _text_h, height = self._answer_size()
            return IslandFrame(
                mode=ANSWER,
                headline=self.title,
                dot="accent",
                bold=True,
                answer=self.answer,
                close=True,
                target_w=width,
                target_h=height,
                shape_w=width,
                shape_h=height,
                followup=self.follow,
            )
        if mode == ERROR:
            return self._plain(ERROR, self.error, dot="red", bold=True)
        if mode == IDLE:
            if self.follow:
                return self._plain(IDLE, ISLAND_FOLLOW_WORD, dot="accent", bold=True)
            if self.hovered and self.steps:
                return self._idle_steps_content()
            return self._plain(IDLE, self.title, dot="idle", bold=False)
        return IslandFrame(presence=0.0, mode=HIDDEN, target_w=ISLAND_LINE_W, target_h=ISLAND_LINE_H)

    def _plain(self, mode: str, headline: str, dot: str, bold: bool) -> IslandFrame:
        return IslandFrame(
            mode=mode,
            headline=headline,
            dot=dot,
            bold=bold,
            target_w=ISLAND_LINE_W,
            target_h=ISLAND_LINE_H,
            shape_w=ISLAND_LINE_W,
            shape_h=ISLAND_LINE_H,
        )

    def _idle_steps_content(self) -> IslandFrame:
        """Hover on the idle line with no answer: the title and the last run's steps (no buttons)."""
        height = ISLAND_LINE_H + ISLAND_LIST_ROWS * ISLAND_ROW_H + ISLAND_LIST_PAD
        return IslandFrame(
            mode=LINE,
            expanded=True,
            headline=self.title,
            dot="idle",
            bold=False,
            rows=self.steps[-ISLAND_LIST_ROWS:],
            step_serial=self.step_serial,
            target_w=ISLAND_LINE_W,
            target_h=height,
            shape_w=ISLAND_LINE_W,
            shape_h=height,
        )

    def _counter(self, now: float) -> str:
        """The counter while a run works (thinking, acting, paused). Empty for a take, and when no run has started."""
        if self.status not in ISLAND_ACTIVE or self.run_started is None:
            return ""
        return counter_text(self.tool_steps, now - self.run_started)

    def _line_content(self, now: float) -> IslandFrame:
        paused = self._paused_view()
        expanded = self.hovered
        remark = self.remark
        talk = self.status in ISLAND_TALK
        if self.takeover > 0:
            state_word = f"Paused \u2014 resuming in {self.takeover} s"
        elif paused:
            state_word = "Paused"
        elif talk:
            state_word = ISLAND_TALK_WORDS[self.status]
        elif self.status == "acting":
            state_word = "Working\u2026"
        else:
            state_word = "Thinking\u2026"
        if expanded:
            headline, bold = state_word, False
        elif paused or talk or not self.steps:
            headline, bold = state_word, True
        else:
            headline, bold = self.steps[-1], True
        height = ISLAND_LINE_H
        if remark:
            height += ISLAND_REMARK_H
        if expanded:
            height += ISLAND_LIST_ROWS * ISLAND_ROW_H + ISLAND_LIST_PAD
        return IslandFrame(
            mode=LINE,
            expanded=expanded,
            headline=headline,
            dot="amber" if paused else "accent",
            bold=bold,
            rows=self.steps[-ISLAND_LIST_ROWS:] if expanded else [],
            paused=paused,
            active=self.status in ISLAND_ACTIVE,
            step_serial=self.step_serial,
            target_w=ISLAND_LINE_W,
            target_h=height,
            shape_w=ISLAND_LINE_W,
            shape_h=height,
            counter=self._counter(now),
            remark=remark,
        )

    def _answer_size(self) -> tuple[float, float, float]:
        """(width, text height, island height) of the answer: the width fits the text up to the answer width."""
        wrap = ISLAND_ANSWER_W - 2 * ISLAND_TEXT_PAD
        natural, _ = self._size(self.answer, wrap)
        width = min(ISLAND_ANSWER_W, max(ISLAND_LINE_W, math.ceil(natural) + 2 * ISLAND_TEXT_PAD + 4))
        _, text_h = self._size(self.answer, width - 2 * ISLAND_TEXT_PAD)
        foot = ISLAND_FOLLOW_H if self.follow else 0.0
        height = min(self.cap_h, ISLAND_LINE_H + ISLAND_BODY_TOP + text_h + ISLAND_BODY_BOTTOM + foot)
        return width, text_h, height

    def _size(self, text: str, width: float) -> tuple[float, float]:
        key = (text, int(round(width)))
        size = self._sizes.get(key)
        if size is None:
            if len(self._sizes) > 32:
                self._sizes.clear()
            size = self.measure(text, width)
            self._sizes[key] = size
        return size

    def _hold(self) -> float:
        """How long an answer stays open: 8 s plus 1 s per line, at most 30 s."""
        _, text_h, _ = self._answer_size()
        lines = max(1, math.ceil(text_h / ISLAND_LINE_PX))
        return min(ISLAND_HOLD_MAX, ISLAND_HOLD_BASE + ISLAND_HOLD_PER_LINE * lines)
