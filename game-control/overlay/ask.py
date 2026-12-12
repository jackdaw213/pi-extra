"""The ask panel's state: the field, the question, the answer. No Qt: the tests step the clock.

The panel sits under the pill. It has two modes:

- open: the field takes the keyboard (Exclusive), so the operator can type. Enter sends the question
  and the keyboard goes back at once. Esc hides it. It also hides after EDIT_IDLE_S with no send,
  so a forgotten field does not hold the keyboard.
- answer: the question and the answer, scrolled to the last line. No keyboard. It stays while the
  agent works, and for ANSWER_HOLD_S after the last message, then hides.

Messages (protocol.py): {"kind": "ask", "state": "open" | "answer" | "close", "text": question},
and the answer text in {"kind": "text"} messages. The daemon sends "clear" before each question.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from protocol import PillMessage

ANSWER_HOLD_S = 60.0
EDIT_IDLE_S = 120.0
ANSWER_CHARS = 4_000
QUESTION_CHARS = 400

CLOSED = "closed"
OPEN = "open"
ANSWER = "answer"


def _tail(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[len(text) - limit :]


@dataclass
class AskFrame:
    """What the panel shows at one instant."""

    mode: str
    question: str
    answer: str
    editing: bool
    busy: bool


class AskPanel:
    def __init__(self, clock) -> None:
        self.clock = clock
        self.mode = CLOSED
        self.question = ""
        self.answer = ""
        self.touched = clock()

    @property
    def visible(self) -> bool:
        return self.mode != CLOSED

    @property
    def editing(self) -> bool:
        return self.mode == OPEN

    def apply(self, message: PillMessage, now: float) -> None:
        """A message from the daemon (pill.sock)."""
        if message.kind == "ask":
            if message.state == "open":
                self.mode = OPEN
                self.touched = now
            elif message.state == "answer":
                self.mode = ANSWER
                if message.text:
                    self.question = _tail(message.text, QUESTION_CHARS)
                self.touched = now
            elif message.state == "close":
                self.mode = CLOSED
        elif message.kind == "clear":
            self.answer = ""
        elif message.kind == "text" and message.text:
            self.answer = _tail(self.answer + message.text, ANSWER_CHARS)
            if self.mode == ANSWER:
                self.touched = now

    def touch(self, now: float) -> None:
        """The operator typed in the field: the idle timer starts again."""
        if self.mode == OPEN:
            self.touched = now

    def submitted(self, question: str, now: float) -> None:
        """The operator pressed Enter: the keyboard goes back, the answer panel stays."""
        self.mode = ANSWER
        self.question = _tail(question, QUESTION_CHARS)
        self.touched = now

    def dismissed(self) -> None:
        """Esc, or the operator closed the field."""
        self.mode = CLOSED

    def tick(self, now: float, busy: bool) -> Optional[str]:
        """Time-based changes. Returns "edit-expired" when an open field closed itself, else None."""
        if self.mode == OPEN and now - self.touched >= EDIT_IDLE_S:
            self.mode = CLOSED
            return "edit-expired"
        if self.mode == ANSWER and not busy and now - self.touched >= ANSWER_HOLD_S:
            self.mode = CLOSED
        return None

    def frame(self, busy: bool) -> AskFrame:
        return AskFrame(
            mode=self.mode,
            question=self.question,
            answer=self.answer,
            editing=self.editing,
            busy=busy,
        )
