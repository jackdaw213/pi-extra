"""The ask field's state (ask.py) and the protocol's ask messages and events. No Qt.

The field only: the question and the answer are the island's (test_island.py).
"""

import json
import unittest

from ask import EDIT_IDLE_S, FIELD, HOVER_LEAVE_S, ISLAND, AskPanel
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


class HoverTests(unittest.TestCase):
    """The field opened by the pointer: it shows, it takes no keyboard, and it closes when nothing holds it."""

    def setUp(self):
        self.clock = Clock()
        self.panel = AskPanel(self.clock)

    def enter_island(self):
        self.panel.hover(ISLAND, True, self.clock.now, may_open=True)

    def leave(self, where=ISLAND):
        self.panel.hover(where, False, self.clock.now)

    def test_the_pointer_on_the_island_opens_the_field_without_the_keyboard(self):
        self.enter_island()
        self.assertTrue(self.panel.visible)
        self.assertFalse(self.panel.editing, "a hover never takes the keyboard")
        self.assertTrue(self.panel.opened_by_hover)

    def test_a_working_agent_does_not_open_the_field_on_hover(self):
        self.panel.hover(ISLAND, True, self.clock.now, may_open=False)
        self.assertFalse(self.panel.visible)

    def test_leaving_the_island_closes_an_idle_field_after_the_grace(self):
        self.enter_island()
        self.leave()
        self.clock.now += HOVER_LEAVE_S / 2
        self.assertIsNone(self.panel.tick(self.clock.now), "the pointer may still cross the gap")
        self.clock.now += HOVER_LEAVE_S
        self.assertEqual(self.panel.tick(self.clock.now), "left")
        self.assertFalse(self.panel.visible)
        self.assertIsNone(self.panel.tick(self.clock.now), "reported once")

    def test_the_pointer_crossing_into_the_field_keeps_it_open(self):
        self.enter_island()
        self.leave(ISLAND)
        self.panel.hover(FIELD, True, self.clock.now)
        self.clock.now += HOVER_LEAVE_S * 3
        self.assertIsNone(self.panel.tick(self.clock.now))
        self.assertTrue(self.panel.visible)
        self.leave(FIELD)
        self.clock.now += HOVER_LEAVE_S
        self.assertEqual(self.panel.tick(self.clock.now), "left")

    def test_a_field_with_text_stays_after_the_pointer_leaves(self):
        self.enter_island()
        self.panel.set_text(True, self.clock.now)
        self.leave()
        self.clock.now += HOVER_LEAVE_S * 10
        self.assertIsNone(self.panel.tick(self.clock.now))
        self.assertTrue(self.panel.visible)

    def test_clearing_the_text_lets_it_close_again(self):
        self.enter_island()
        self.panel.set_text(True, self.clock.now)
        self.leave()
        self.panel.set_text(False, self.clock.now)
        self.clock.now += HOVER_LEAVE_S
        self.assertEqual(self.panel.tick(self.clock.now), "left")

    def test_a_click_gives_the_keyboard_and_it_stays_open(self):
        self.enter_island()
        self.panel.focus(self.clock.now)
        self.assertTrue(self.panel.editing)
        self.leave()
        self.clock.now += HOVER_LEAVE_S * 10
        self.assertIsNone(self.panel.tick(self.clock.now), "a field with the keyboard stays until Enter, Esc or the idle time")
        self.assertTrue(self.panel.visible)

    def test_a_click_on_a_closed_field_does_nothing(self):
        self.panel.focus(self.clock.now)
        self.assertFalse(self.panel.editing)
        self.assertFalse(self.panel.visible)

    def test_a_field_with_the_keyboard_closes_after_the_idle_time(self):
        self.enter_island()
        self.panel.focus(self.clock.now)
        self.clock.now += EDIT_IDLE_S
        self.assertEqual(self.panel.tick(self.clock.now), "edit-expired")
        self.assertFalse(self.panel.visible)

    def test_the_island_pointer_held_open_does_not_close_the_field(self):
        self.enter_island()
        self.clock.now += HOVER_LEAVE_S * 10
        self.assertIsNone(self.panel.tick(self.clock.now))
        self.assertTrue(self.panel.visible)

    def test_a_field_nothing_holds_closes_even_without_a_leave_event(self):
        # The pointer's leave event never came (the window was destroyed under it): the grace starts in tick.
        self.panel.hover(ISLAND, True, self.clock.now, may_open=True)
        self.panel.hovered[ISLAND] = False
        self.assertIsNone(self.panel.tick(self.clock.now))
        self.clock.now += HOVER_LEAVE_S
        self.assertEqual(self.panel.tick(self.clock.now), "left")

    def test_enter_and_esc_release_the_field_and_its_hold(self):
        self.enter_island()
        self.panel.focus(self.clock.now)
        self.panel.submitted(self.clock.now)
        self.assertFalse(self.panel.visible)
        self.assertFalse(self.panel.editing)
        self.enter_island()
        self.panel.dismissed()
        self.assertFalse(self.panel.visible)
        self.assertFalse(self.panel.hovered[FIELD])

    def test_an_explicit_open_is_not_a_hover_open(self):
        self.enter_island()
        self.panel.apply(message("ask", state="open"), self.clock.now)
        self.assertTrue(self.panel.editing)
        self.assertFalse(self.panel.opened_by_hover)

    def test_the_daemon_closes_a_hover_field_too(self):
        self.enter_island()
        self.panel.apply(message("ask", state="close"), self.clock.now)
        self.assertFalse(self.panel.visible)


if __name__ == "__main__":
    unittest.main()
