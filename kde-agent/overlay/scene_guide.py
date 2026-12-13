"""The guide's state in the overlay: the result cards and the picture-in-picture player. No Qt.

The cards are a horizontal strip under the status pill, numbered 1..N. They hide when a choice is
made (the daemon sends "hide") or after CARDS_HIDE_AFTER_S with no choice. The picture-in-picture
player (PiP) is one video in a corner. It keeps playing until "close". Both take no keyboard and no
clicks (the windows are click-through); the operator uses the voice or the CLI.

Messages (protocol.py): {"kind": "cards", "state": "show" | "hide", "items": [...]} and
{"kind": "pip", "state": "play" | "pause" | "resume" | "close" | "corner", "url", "text", "corner"}.
"""

from __future__ import annotations

from typing import Callable, Optional

from protocol import CORNERS, PillMessage

CARDS_HIDE_AFTER_S = 60.0
CARD_WIDTH = 240
CARD_MIN_WIDTH = 120
CARD_HEIGHT = 230
CARD_GAP = 14
CARDS_GAP = 10
PIP_CORNER = "br"
PIP_MARGIN = 24
PIP_WIDTH = 400
PIP_HEIGHT = 225
SCREEN_MARGIN = 8


class Cards:
    """The strip of result cards: its items, and when it hides by itself."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self.items: list[dict] = []
        self.hide_at: Optional[float] = None

    @property
    def visible(self) -> bool:
        return bool(self.items)

    def apply(self, message: PillMessage, now: float) -> None:
        if message.kind != "cards":
            return
        if message.state == "show" and message.items:
            self.items = [dict(item) for item in message.items]
            self.hide_at = now + CARDS_HIDE_AFTER_S
        elif message.state == "hide":
            self.hide()

    def hide(self) -> None:
        self.items = []
        self.hide_at = None

    def tick(self, now: float) -> None:
        """Hide the strip once its time is up (60 s with no choice)."""
        if self.items and self.hide_at is not None and now >= self.hide_at:
            self.hide()

    def layout(self, available: float) -> tuple[int, int]:
        """(card width, strip width) for the strip to fit `available` pixels when that is possible."""
        count = len(self.items)
        if count == 0:
            return CARD_WIDTH, 0
        gaps = (count - 1) * CARD_GAP
        width = CARD_WIDTH
        if count * width + gaps > available - 2 * SCREEN_MARGIN:
            width = max(CARD_MIN_WIDTH, int((available - 2 * SCREEN_MARGIN - gaps) // count))
        return width, count * width + gaps


class Pip:
    """The picture-in-picture player: which stream, which corner, paused or playing."""

    def __init__(self) -> None:
        self.url = ""
        self.title = ""
        self.corner = PIP_CORNER
        self.paused = False
        self.active = False

    def apply(self, message: PillMessage) -> None:
        if message.kind != "pip":
            return
        state = message.state
        if state == "play":
            self.url = message.url
            self.title = message.text
            self.corner = message.corner if message.corner in CORNERS else PIP_CORNER
            self.paused = False
            self.active = True
        elif state == "pause" and self.active:
            self.paused = True
        elif state == "resume" and self.active:
            self.paused = False
        elif state == "corner" and message.corner in CORNERS:
            self.corner = message.corner
        elif state == "close":
            self.url = ""
            self.title = ""
            self.paused = False
            self.active = False

    def frame(self) -> dict:
        """The properties of the player window (overlay.py sets them, QML reads them)."""
        return {
            "source": self.url if self.active else "",
            "paused": self.paused,
            "corner": self.corner,
            "title": self.title,
        }
