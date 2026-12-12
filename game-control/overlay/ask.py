"""The ask field's state: open or closed, and the idle timeout. No Qt: the tests step the clock.

The field sits under the island and takes the keyboard while it is open (Exclusive), so the operator
can type. Enter sends the question and the keyboard goes back at once (the field closes; the island
shows the agent's steps and then the answer). Esc hides it. It also closes after EDIT_IDLE_S with no
typing, so a forgotten field does not hold the keyboard.

The question and the answer are the island's (scene.Island), not the field's.

Messages (protocol.py): {"kind": "ask", "state": "open" | "answer" | "close"}. "answer" means a
question is being answered (from the field or from `kde-agent ask`), so the field closes.
"""

from __future__ import annotations

from dataclasses import dataclass

from protocol import PillMessage

EDIT_IDLE_S = 120.0

CLOSED = "closed"
OPEN = "open"


@dataclass
class AskFrame:
    """What the field shows at one instant."""

    editing: bool


class AskPanel:
    def __init__(self, clock) -> None:
        self.clock = clock
        self.mode = CLOSED
        self.touched = clock()

    @property
    def visible(self) -> bool:
        return self.mode == OPEN

    @property
    def editing(self) -> bool:
        return self.mode == OPEN

    def apply(self, message: PillMessage, now: float) -> None:
        """A message from the daemon (pill.sock)."""
        if message.kind != "ask":
            return
        if message.state == "open":
            self.mode = OPEN
            self.touched = now
        elif message.state in ("answer", "close"):
            self.mode = CLOSED

    def touch(self, now: float) -> None:
        """The operator typed in the field: the idle timer starts again."""
        if self.mode == OPEN:
            self.touched = now

    def submitted(self, now: float) -> None:
        """Enter: the question goes to the agent, the keyboard goes back."""
        self.mode = CLOSED

    def dismissed(self) -> None:
        """Esc, or the operator closed the field."""
        self.mode = CLOSED

    def tick(self, now: float) -> "str | None":
        """Returns "edit-expired" when an open field closed itself, else None."""
        if self.mode == OPEN and now - self.touched >= EDIT_IDLE_S:
            self.mode = CLOSED
            return "edit-expired"
        return None

    def frame(self) -> AskFrame:
        return AskFrame(editing=self.editing)
