"""The ask field's state: open or closed, how it was opened, and when it closes. No Qt: the tests step the clock.

The field sits under the island. It opens in two ways:

- Explicitly (`kde-agent toggle`, or {"kind": "ask", "state": "open"}). It takes the keyboard at once
  (editing: the window asks for Exclusive keyboard input).
- By a click on the island (open_from_island). It takes the keyboard at once, the same as an explicit open.
  The island stays open (its last steps show) while this field is up, so the field does not move.

A hover does not open the field: the hover on the island only shows what the agent did and does.

It closes:

- After Enter (submitted), Esc (dismissed), the daemon's close or answer message (apply).
- After the pointer has left both the island and the field, when the field has no text and no
  keyboard focus (not the case for the opens above; kept as a guard). HOVER_LEAVE_S of grace.
- After EDIT_IDLE_S with no typing, when it has the keyboard, so a forgotten field gives the keyboard back.

The question and the answer are the island's (scene.Island), not the field's.

Messages (protocol.py): {"kind": "ask", "state": "open" | "answer" | "close"}. "answer" means a
question is being answered (from the field or from `kde-agent ask`), so the field closes.
"""

from __future__ import annotations

from dataclasses import dataclass

from protocol import PillMessage

EDIT_IDLE_S = 120.0
# The pointer may cross the gap between the island and the field: the field waits this long before it closes.
HOVER_LEAVE_S = 0.35

CLOSED = "closed"
OPEN = "open"
ISLAND = "island"
FIELD = "field"


@dataclass
class AskFrame:
    """What the field shows at one instant."""

    editing: bool


class AskPanel:
    def __init__(self, clock) -> None:
        self.clock = clock
        self.mode = CLOSED
        self.touched = clock()
        # True while the field takes the keyboard (Exclusive): opened explicitly, or clicked.
        self.editing = False
        # True when a click on the island opened the field (it then holds the island open, so the field does not move).
        self.from_island = False
        self.text = False
        self.hovered = {ISLAND: False, FIELD: False}
        self.leave_at: "float | None" = None

    @property
    def visible(self) -> bool:
        return self.mode == OPEN

    def apply(self, message: PillMessage, now: float) -> None:
        """A message from the daemon (pill.sock)."""
        if message.kind != "ask":
            return
        if message.state == "open":
            self.mode = OPEN
            self.editing = True
            self.from_island = False
            self.touched = now
            self.leave_at = None
        elif message.state in ("answer", "close"):
            self._close()

    def open_from_island(self, now: float) -> bool:
        """A click on the island: the field opens with the keyboard (Enter sends, Esc hides).

        Returns True when the field was closed and is open now (the overlay then tells the daemon, ask_open).
        """
        if self.mode == OPEN:
            self.focus(now)
            return False
        self.mode = OPEN
        self.editing = True
        self.from_island = True
        self.text = False
        self.touched = now
        self.leave_at = None
        return True

    def hover(self, where: str, inside: bool, now: float) -> None:
        """The pointer entered (inside) or left (not inside) the island or the field. It never opens the field.

        Leaving both, with nothing to keep the field open, starts the grace before it closes.
        """
        self.hovered[where] = inside
        if inside:
            self.leave_at = None
        elif self.mode == OPEN and not self.anchored():
            self.leave_at = now + HOVER_LEAVE_S

    def focus(self, now: float) -> None:
        """The operator clicked the field: it takes the keyboard until Enter, Esc or the idle timeout."""
        if self.mode == OPEN:
            self.editing = True
            self.touched = now
            self.leave_at = None

    def set_text(self, has_text: bool, now: float) -> None:
        """The field's text is empty or not. Text keeps the field open after the pointer leaves; when it is
        cleared and nothing else holds the field, the grace starts."""
        self.text = has_text
        if has_text:
            self.leave_at = None
        elif self.mode == OPEN and not self.anchored():
            self.leave_at = now + HOVER_LEAVE_S

    def touch(self, now: float) -> None:
        """The operator typed in the field: the idle timer starts again."""
        if self.mode == OPEN:
            self.touched = now

    def submitted(self, now: float) -> None:
        """Enter: the question goes to the agent, the keyboard goes back."""
        self._close()

    def dismissed(self) -> None:
        """Esc, or the operator closed the field."""
        self._close()

    def anchored(self) -> bool:
        """Whether something keeps the field open: the keyboard, text, or the pointer on it or the island."""
        return self.editing or self.text or self.hovered[ISLAND] or self.hovered[FIELD]

    def tick(self, now: float) -> "str | None":
        """Returns "edit-expired" when a field with the keyboard closed itself, "left" when nothing holds
        it any more and it closed, else None. Each is reported once.

        A field that nothing holds (no keyboard, no text, no pointer) closes after the grace, even when
        its leave event never came.
        """
        if self.mode != OPEN:
            return None
        if self.editing:
            if now - self.touched >= EDIT_IDLE_S:
                self._close()
                return "edit-expired"
            return None
        if self.anchored():
            self.leave_at = None
            return None
        if self.leave_at is None:
            self.leave_at = now + HOVER_LEAVE_S
        if now >= self.leave_at:
            self._close()
            return "left"
        return None

    def frame(self) -> AskFrame:
        return AskFrame(editing=self.editing)

    def _close(self) -> None:
        self.mode = CLOSED
        self.editing = False
        self.from_island = False
        self.text = False
        self.leave_at = None
        # The field is gone, so no leave event will come for it.
        self.hovered[FIELD] = False
