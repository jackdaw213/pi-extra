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
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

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
CURSOR_SIZE = 112.0
BUBBLE_OFFSET = (18.0, 22.0)
BUBBLE_SIZE = (460, 48)
TEXT_LIMIT = 64
TYPED_TAIL = 40

# Pill timings and geometry (ours).
PILL_IDLE_HIDE = 8.0
PILL_TERMINAL_HIDE = 15.0
PILL_STALE = 600.0
PILL_STREAM_LIMIT = 1_200
PILL_STEP_LIMIT = 200
PILL_CONTENT = (760.0, 160.0)
PILL_SHADOW = 14.0
PILL_TOP = 28.0
PILL_BUBBLE_GAP = 8.0
PILL_ACTIVE = ("thinking", "acting", "paused")
PILL_TERMINAL = ("done", "error", "stopped")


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


@dataclass
class PillFrame:
    presence: float
    state: str
    paused: bool
    stream: str
    step: str
    note: str
    takeover: int
    busy: bool


class Pill:
    """The status pill: what Pi reports, and when the pill is on screen."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.state = ""
        self.state_at: Optional[float] = None
        self.stream = ""
        self.step = ""
        self.note = ""
        self.takeover = 0
        self.last_message_at: Optional[float] = None
        self.presence = 0.0
        self.source = ""

    def apply(self, message: PillMessage, now: float) -> None:
        self.last_message_at = now
        self.source = message.source
        if message.kind == "status":
            if message.state != self.state:
                self.state = message.state
                self.state_at = now
            self.note = message.text[:PILL_STEP_LIMIT]
            # A new state ends a takeover countdown (the watcher sends "acting" on resume).
            if message.state != "paused":
                self.takeover = 0
        elif message.kind in ("thinking", "text"):
            self.stream = (self.stream + message.text)[-PILL_STREAM_LIMIT:]
        elif message.kind == "step":
            self.step = message.text.strip()[:PILL_STEP_LIMIT]
        elif message.kind == "takeover":
            self.takeover = message.seconds
        elif message.kind == "clear":
            self.stream = ""
            self.step = ""
            self.note = ""
            self.takeover = 0

    def effective_state(self, now: float) -> str:
        """The state, or idle when nothing came for a long time (a Pi that died mid-turn)."""
        if self.last_message_at is not None and now - self.last_message_at > PILL_STALE:
            return "idle"
        if self.takeover > 0:
            return "paused"  # the operator has the input; the countdown runs
        return self.state

    def wants_visible(self, now: float) -> bool:
        if self.takeover > 0:
            return True
        if self.state_at is None:
            return False
        state = self.effective_state(now)
        since = now - self.state_at
        if state in PILL_ACTIVE:
            return True
        if state in PILL_TERMINAL:
            return since < PILL_TERMINAL_HIDE
        if state == "idle":
            return since < PILL_IDLE_HIDE
        return False

    def tick(self, now: float, dt: float) -> None:
        """Fade towards the wanted presence. Once there, presence stays put: a steady pill is steady."""
        if self.wants_visible(now):
            self.presence = min(1.0, self.presence + dt / FADE_IN)
        else:
            self.presence = max(0.0, self.presence - dt / FADE_OUT)

    def busy(self, now: float) -> bool:
        """Only a fade needs fast frames. Content changes arrive as datagrams and kick the loop."""
        return self.presence not in (0.0, 1.0)

    def frame(self, now: float) -> PillFrame:
        state = self.effective_state(now)
        return PillFrame(
            presence=self.presence,
            state=state or "idle",
            paused=self.state == "paused",  # the Pause button state, not the takeover
            stream=self.stream,
            step=self.step,
            note=self.note,
            takeover=self.takeover,
            busy=self.busy(now),
        )
