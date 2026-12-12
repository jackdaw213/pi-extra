"""The ask field's state (ask.py) and the protocol's ask messages and events. No Qt.

The field only: the question and the answer are the island's (test_island.py).
"""

import json
import unittest

from ask import EDIT_IDLE_S, AskPanel
from protocol import ASK_TEXT_LIMIT, encode_ask, encode_ask_hide, parse_pill


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def message(kind, **fields):
    raw = {"kind": kind, **fields}
    parsed = parse_pill(json.dumps(raw).encode())
    assert parsed is not None, raw
    return parsed


class ProtocolAskTests(unittest.TestCase):
    def test_ask_states_are_parsed(self):
        for state in ("open", "answer", "close"):
            parsed = parse_pill(json.dumps({"kind": "ask", "state": state, "text": "q"}).encode())
            self.assertEqual(parsed.kind, "ask")
            self.assertEqual(parsed.state, state)
            self.assertEqual(parsed.text, "q")

    def test_an_unknown_ask_state_is_dropped(self):
        self.assertIsNone(parse_pill(b'{"kind": "ask", "state": "maybe"}'))
        self.assertIsNone(parse_pill(b'{"kind": "ask"}'))

    def test_ask_event_carries_the_text(self):
        self.assertEqual(json.loads(encode_ask("2+2")), {"event": "ask", "text": "2+2"})

    def test_ask_text_is_clipped(self):
        self.assertEqual(len(json.loads(encode_ask("x" * (ASK_TEXT_LIMIT + 10)))["text"]), ASK_TEXT_LIMIT)

    def test_ask_hide_event(self):
        self.assertEqual(json.loads(encode_ask_hide()), {"event": "ask_hide"})

    def test_the_pill_events_do_not_include_ask(self):
        import protocol

        self.assertNotIn("ask", protocol.PILL_EVENTS, "the terminal bridge must not forward ask without its text")


class AskPanelTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.panel = AskPanel(self.clock)

    def test_open_shows_the_field_and_takes_the_keyboard(self):
        self.panel.apply(message("ask", state="open"), self.clock.now)
        self.assertTrue(self.panel.visible)
        self.assertTrue(self.panel.editing)

    def test_submitting_closes_the_field_and_the_island_shows_the_answer(self):
        self.panel.apply(message("ask", state="open"), self.clock.now)
        self.panel.submitted(self.clock.now)
        self.assertFalse(self.panel.visible)

    def test_an_answer_or_a_close_closes_the_field(self):
        for state in ("answer", "close"):
            self.panel.apply(message("ask", state="open"), self.clock.now)
            self.panel.apply(message("ask", state=state, text="q"), self.clock.now)
            self.assertFalse(self.panel.visible, state)

    def test_esc_closes_the_field(self):
        self.panel.apply(message("ask", state="open"), self.clock.now)
        self.panel.dismissed()
        self.assertFalse(self.panel.visible)

    def test_typing_restarts_the_idle_timer(self):
        self.panel.apply(message("ask", state="open"), self.clock.now)
        self.clock.now += EDIT_IDLE_S - 1
        self.panel.touch(self.clock.now)
        self.clock.now += EDIT_IDLE_S - 1
        self.assertIsNone(self.panel.tick(self.clock.now))
        self.assertTrue(self.panel.visible)

    def test_an_idle_field_closes_itself_and_says_so(self):
        self.panel.apply(message("ask", state="open"), self.clock.now)
        self.clock.now += EDIT_IDLE_S
        self.assertEqual(self.panel.tick(self.clock.now), "edit-expired")
        self.assertFalse(self.panel.visible)
        self.assertIsNone(self.panel.tick(self.clock.now), "reported once")

    def test_the_frame_says_whether_the_field_takes_the_keyboard(self):
        self.assertFalse(self.panel.frame().editing)
        self.panel.apply(message("ask", state="open"), self.clock.now)
        self.assertTrue(self.panel.frame().editing)

    def test_a_non_ask_message_changes_nothing(self):
        self.panel.apply(message("status", state="thinking"), self.clock.now)
        self.assertFalse(self.panel.visible)


if __name__ == "__main__":
    unittest.main()
