"""The ask panel's state (ask.py) and the protocol's ask messages and events. No Qt."""

import json
import unittest

import ask as askmod
from ask import ANSWER_HOLD_S, ANSWER_CHARS, EDIT_IDLE_S, AskPanel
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

    def test_starts_closed(self):
        self.assertFalse(self.panel.visible)
        self.assertFalse(self.panel.editing)

    def test_open_takes_the_keyboard(self):
        self.panel.apply(message("ask", state="open"), self.clock())
        self.assertTrue(self.panel.visible)
        self.assertTrue(self.panel.editing)

    def test_enter_gives_the_keyboard_back_and_keeps_the_answer_panel(self):
        self.panel.apply(message("ask", state="open"), self.clock())
        self.panel.submitted("what is 2+2", self.clock())
        self.assertTrue(self.panel.visible)
        self.assertFalse(self.panel.editing)
        self.assertEqual(self.panel.question, "what is 2+2")

    def test_esc_hides_everything(self):
        self.panel.apply(message("ask", state="open"), self.clock())
        self.panel.dismissed()
        self.assertFalse(self.panel.visible)

    def test_answer_text_accumulates_and_clear_resets_it(self):
        self.panel.apply(message("ask", state="answer", text="q"), self.clock())
        self.panel.apply(message("text", text="Four"), self.clock())
        self.panel.apply(message("text", text=" is it."), self.clock())
        self.assertEqual(self.panel.answer, "Four is it.")
        self.panel.apply(message("clear"), self.clock())
        self.assertEqual(self.panel.answer, "")

    def test_the_answer_keeps_only_the_last_characters(self):
        self.panel.apply(message("text", text="a" * ANSWER_CHARS), self.clock())
        self.panel.apply(message("text", text="END"), self.clock())
        self.assertEqual(len(self.panel.answer), ANSWER_CHARS)
        self.assertTrue(self.panel.answer.endswith("END"))

    def test_the_answer_panel_stays_while_the_agent_works(self):
        self.panel.apply(message("ask", state="answer", text="q"), self.clock())
        self.clock.now += ANSWER_HOLD_S * 5
        self.assertIsNone(self.panel.tick(self.clock(), busy=True))
        self.assertTrue(self.panel.visible)

    def test_the_answer_panel_hides_after_the_hold(self):
        self.panel.apply(message("ask", state="answer", text="q"), self.clock())
        self.clock.now += ANSWER_HOLD_S - 1
        self.panel.tick(self.clock(), busy=False)
        self.assertTrue(self.panel.visible)
        self.clock.now += 2
        self.panel.tick(self.clock(), busy=False)
        self.assertFalse(self.panel.visible)

    def test_a_forgotten_field_closes_and_says_so(self):
        self.panel.apply(message("ask", state="open"), self.clock())
        self.clock.now += EDIT_IDLE_S + 1
        self.assertEqual(self.panel.tick(self.clock(), busy=False), "edit-expired")
        self.assertFalse(self.panel.visible)

    def test_typing_keeps_an_open_field_open(self):
        self.panel.apply(message("ask", state="open"), self.clock())
        self.clock.now += EDIT_IDLE_S - 10
        self.panel.touch(self.clock())
        self.clock.now += EDIT_IDLE_S - 10
        self.assertIsNone(self.panel.tick(self.clock(), busy=False))
        self.assertTrue(self.panel.visible)

    def test_touch_does_nothing_when_the_field_is_not_open(self):
        self.panel.touch(self.clock())
        self.assertFalse(self.panel.visible)

    def test_close_from_the_daemon(self):
        self.panel.apply(message("ask", state="open"), self.clock())
        self.panel.apply(message("ask", state="close"), self.clock())
        self.assertFalse(self.panel.visible)

    def test_the_frame_carries_what_the_window_shows(self):
        self.panel.apply(message("ask", state="answer", text="why"), self.clock())
        self.panel.apply(message("text", text="Because."), self.clock())
        frame = self.panel.frame(busy=True)
        self.assertEqual((frame.question, frame.answer, frame.editing, frame.busy), ("why", "Because.", False, True))


if __name__ == "__main__":
    unittest.main()
