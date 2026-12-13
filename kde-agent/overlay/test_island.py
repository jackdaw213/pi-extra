"""The Dynamic Island's state machine (scene.Island) and its geometry. No Qt: the tests step the clock.

The island shows the current action, the last steps on hover, the answer after the agent is done
(up to a cap, then it scrolls), and the idle line with the last result's title. It never shows
thinking, and text is collected silently until the run is done.
"""

import json
import math
import unittest

from protocol import PillMessage, parse_pill
from scene import (
    ANSWER,
    ERROR,
    FADE_IN,
    FADE_OUT,
    HIDDEN,
    IDLE,
    ISLAND_ANSWER_W,
    ISLAND_CAP_DEFAULT,
    ISLAND_LINE_H,
    ISLAND_LINE_W,
    ISLAND_LIST_OPACITY,
    ISLAND_LIST_ROWS,
    ISLAND_FOLLOW_H,
    ISLAND_FOLLOW_WORD,
    ISLAND_HIDE_ENV,
    ISLAND_HIDE_S,
    ISLAND_REMARK_H,
    ISLAND_ROW_H,
    ISLAND_SHAPE_S,
    LINE,
    PILL_STALE,
    Island,
    Shape,
    counter_text,
    elapsed_text,
    estimate_measure,
    hide_seconds,
    rounded_outline,
)


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def message(kind: str, **fields) -> PillMessage:
    raw = {"kind": kind, **fields}
    parsed = parse_pill(json.dumps(raw).encode())
    assert parsed is not None, raw
    return parsed


class IslandTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.island = Island()

    def send(self, kind: str, **fields) -> None:
        self.island.apply(message(kind, **fields), self.clock.now)

    def status(self, state: str, text: str = "") -> None:
        self.send("status", state=state, text=text)

    def step(self, text: str) -> None:
        self.send("step", text=text)

    def run_frames(self, seconds: float, dt: float = 1 / 60) -> None:
        """Advance the clock in frames, as the overlay's frame loop does (tick, then frame)."""
        left = seconds
        while left > 1e-9:
            step = min(dt, left)
            self.clock.advance(step)
            left -= step
            self.island.tick(self.clock.now, step)
            self.island.frame(self.clock.now)

    def frame(self):
        return self.island.frame(self.clock.now)


class StateMachineTests(IslandTestCase):
    def test_nothing_is_shown_before_the_first_question(self) -> None:
        self.run_frames(0.5)
        self.assertEqual(self.island.presence, 0.0)
        self.assertEqual(self.island._mode(), HIDDEN)

    def test_a_run_shows_the_current_action_as_a_bold_line(self) -> None:
        self.status("thinking")
        self.step("Open Dolphin")
        self.step("Create folder")
        self.run_frames(FADE_IN)
        frame = self.frame()
        self.assertEqual(frame.mode, LINE)
        self.assertEqual(frame.headline, "Create folder", "the newest step is the current action")
        self.assertTrue(frame.bold)
        self.assertFalse(frame.expanded)
        self.assertEqual(frame.rows, [], "the step list is for the hover only")
        self.assertEqual((frame.target_w, frame.target_h), (ISLAND_LINE_W, ISLAND_LINE_H))
        self.assertEqual(frame.dot, "accent")

    def test_the_line_says_thinking_before_the_first_step(self) -> None:
        self.status("thinking")
        self.assertEqual(self.frame().headline, "Thinking\u2026")

    def test_thinking_text_is_never_shown_but_the_answer_text_waits_for_done(self) -> None:
        self.status("thinking")
        self.send("thinking", text="Let me consider the dialog carefully")
        self.send("text", text="Four")
        self.run_frames(0.1)
        frame = self.frame()
        self.assertEqual(frame.mode, LINE)
        self.assertNotIn("consider", frame.headline)
        self.assertEqual(frame.answer, "", "the streaming answer is not shown")
        self.status("done")
        self.assertEqual(self.island._mode(), ANSWER)
        self.assertEqual(self.frame().answer, "Four")

    def test_done_opens_the_answer_with_the_question_as_title(self) -> None:
        self.send("status", state="thinking")
        self.send("clear")
        self.send("ask", state="answer", text="What is 2+2?")
        self.status("thinking")
        self.send("text", text="Four.")
        self.status("done")
        frame = self.frame()
        self.assertEqual(frame.mode, ANSWER)
        self.assertEqual(frame.headline, "What is 2+2?")
        self.assertTrue(frame.close)
        self.assertEqual(frame.answer, "Four.")

    def test_without_a_question_the_title_is_the_first_line_of_the_answer(self) -> None:
        self.status("thinking")
        self.send("text", text="\nFound five videos.\nMore lines follow.")
        self.status("done")
        self.assertEqual(self.island.title, "Found five videos.")

    def test_done_with_no_answer_goes_to_the_idle_line(self) -> None:
        self.status("thinking")
        self.status("done")
        self.assertEqual(self.island._mode(), IDLE)
        self.assertEqual(self.island.title, "Done")

    def test_the_answer_closes_into_the_idle_line_after_its_hold(self) -> None:
        self.status("thinking")
        self.send("text", text="Four.")
        self.status("done")
        self.run_frames(8.5)
        self.assertEqual(self.island._mode(), ANSWER, "one line: still open before 9 s")
        self.run_frames(1.0)
        self.assertEqual(self.island._mode(), IDLE)
        self.assertEqual(self.frame().headline, "Four.")

    def test_the_hold_grows_with_the_lines_and_stops_at_thirty_seconds(self) -> None:
        self.status("thinking")
        self.send("text", text="short")
        self.status("done")
        short = self.island.closes_at - self.clock.now
        self.assertGreaterEqual(short, 8.0)
        self.assertLessEqual(short, 9.5)

        long_island = Island()
        long_island.apply(message("status", state="thinking"), self.clock.now)
        long_island.apply(message("text", text="word " * 2000), self.clock.now)
        long_island.apply(message("status", state="done"), self.clock.now)
        self.assertLessEqual(long_island.closes_at - self.clock.now, 30.0 + 1e-9)

    def test_hovering_holds_the_answer_open(self) -> None:
        self.status("thinking")
        self.send("text", text="Four.")
        self.status("done")
        self.island.set_hover(True, self.clock.now)
        self.run_frames(60.0)
        self.assertEqual(self.island._mode(), ANSWER, "a hovered answer does not close")
        self.island.set_hover(False, self.clock.now)
        self.run_frames(7.0)
        self.assertEqual(self.island._mode(), ANSWER, "leaving restarts the hold")
        self.run_frames(2.5)
        self.assertEqual(self.island._mode(), IDLE)

    def test_the_close_mark_ends_the_answer_at_once(self) -> None:
        self.status("thinking")
        self.send("text", text="Four.")
        self.status("done")
        self.island.close_answer()
        self.assertEqual(self.island._mode(), IDLE)

    def test_hover_on_the_idle_line_shows_the_last_answer_again(self) -> None:
        self.status("thinking")
        self.send("text", text="Four.")
        self.status("done")
        self.island.close_answer()
        self.assertEqual(self.frame().mode, IDLE)
        self.island.set_hover(True, self.clock.now)
        frame = self.frame()
        self.assertEqual(frame.mode, ANSWER)
        self.assertEqual(frame.answer, "Four.")
        self.island.set_hover(False, self.clock.now)
        self.assertEqual(self.frame().mode, IDLE)

    def test_a_new_run_replaces_the_idle_line_with_the_line(self) -> None:
        self.status("thinking")
        self.send("text", text="Four.")
        self.status("done")
        self.island.close_answer()
        self.status("thinking")
        self.assertEqual(self.island._mode(), LINE)
        self.assertEqual(self.island.answer, "", "the new run starts with an empty answer")

    def test_clear_hides_the_island_and_forgets_the_last_result(self) -> None:
        self.status("thinking")
        self.send("text", text="Four.")
        self.status("done")
        self.send("clear")
        self.assertEqual(self.island._mode(), HIDDEN)
        self.assertEqual(self.island.title, "")
        self.run_frames(FADE_OUT + 0.01)
        self.assertEqual(self.island.presence, 0.0)

    def test_the_presence_fades_only_on_show_and_hide(self) -> None:
        self.status("thinking")
        self.run_frames(FADE_IN / 2)
        self.assertAlmostEqual(self.island.presence, 0.5, places=2)
        self.run_frames(FADE_IN)
        self.assertEqual(self.island.presence, 1.0)
        # a steady line stays steady for as long as it shows
        samples = []
        for _ in range(300):
            self.run_frames(1 / 60)
            samples.append(self.island.presence)
        self.assertEqual(set(samples), {1.0})

    def test_an_error_is_a_red_line_then_the_idle_line(self) -> None:
        self.status("thinking")
        self.status("error", "the model returned an error: quota")
        frame = self.frame()
        self.assertEqual(frame.mode, ERROR)
        self.assertEqual(frame.dot, "red")
        self.assertIn("quota", frame.headline)
        self.run_frames(15.5)
        self.assertEqual(self.island._mode(), IDLE)
        self.assertIn("quota", self.island.title)

    def test_a_new_run_clears_the_error(self) -> None:
        self.status("error", "boom")
        self.status("thinking")
        self.assertEqual(self.island._mode(), LINE)

    def test_a_takeover_countdown_is_the_amber_paused_line(self) -> None:
        self.status("acting")
        self.send("takeover", seconds=4)
        frame = self.frame()
        self.assertEqual(frame.mode, LINE)
        self.assertEqual(frame.dot, "amber")
        self.assertEqual(frame.headline, "Paused \u2014 resuming in 4 s")
        self.assertTrue(frame.paused)
        self.send("takeover", seconds=0)
        self.status("acting")
        self.assertFalse(self.frame().paused)

    def test_the_operator_pause_is_paused_and_the_toggle_resumes(self) -> None:
        self.status("acting")
        self.assertEqual(self.island.toggle_pause(), "pause")
        self.assertTrue(self.frame().paused)
        self.assertEqual(self.frame().headline, "Paused")
        self.assertEqual(self.island.toggle_pause(), "resume")
        self.assertFalse(self.frame().paused)

    def test_a_stale_run_stops_claiming_work(self) -> None:
        self.status("acting")
        self.step("Open Dolphin")
        self.clock.advance(PILL_STALE + 1)
        self.island.tick(self.clock.now, 0.1)
        self.assertEqual(self.island._mode(), HIDDEN, "no title: nothing left to show")

    def test_steps_keep_the_last_five(self) -> None:
        self.status("acting")
        for index in range(7):
            self.step(f"step {index}")
        self.assertEqual(self.island.steps, [f"step {i}" for i in range(2, 7)])
        self.assertEqual(self.island.step_serial, 7)

    def test_a_step_outside_a_run_is_kept_but_does_not_open_the_island(self) -> None:
        self.step("late")
        self.assertEqual(self.island._mode(), HIDDEN)
        self.assertEqual(self.island.steps, ["late"])
        self.status("thinking")
        self.assertEqual(self.island.steps, [], "a new run starts with no steps from before")
        self.assertEqual(self.frame().headline, "Thinking\u2026")

    def test_empty_steps_are_dropped(self) -> None:
        self.status("acting")
        self.step("   ")
        self.assertEqual(self.island.steps, [])

    def test_the_ask_datagram_sets_the_question_only_when_it_names_one(self) -> None:
        self.send("ask", state="open")
        self.assertEqual(self.island.question, "")
        self.send("ask", state="answer", text="  what is it  ")
        self.assertEqual(self.island.question, "what is it")


class ExpandedTests(IslandTestCase):
    def test_hover_on_a_line_expands_to_show_the_last_four_steps(self) -> None:
        self.status("acting")
        for name in ("one", "two", "three", "four", "five"):
            self.step(name)
        self.island.set_hover(True, self.clock.now)
        self.run_frames(ISLAND_SHAPE_S + 0.05)
        frame = self.frame()
        self.assertTrue(frame.expanded)
        self.assertEqual(frame.rows, ["two", "three", "four", "five"], "the newest is the bottom row")
        self.assertTrue(frame.active, "the buttons show while the agent works")
        self.assertFalse(frame.bold, "the header is the state word, the bottom row is bold")
        self.assertEqual(frame.headline, "Working\u2026")
        expanded_h = ISLAND_LINE_H + ISLAND_LIST_ROWS * ISLAND_ROW_H + 10
        self.assertEqual(frame.target_h, expanded_h)

    def test_the_opacity_table_is_100_60_35_15_from_the_newest(self) -> None:
        self.assertEqual(ISLAND_LIST_OPACITY, (0.15, 0.35, 0.60, 1.00))

    def test_leaving_the_line_collapses_it_again(self) -> None:
        self.status("acting")
        self.island.set_hover(True, self.clock.now)
        self.run_frames(0.3)
        self.island.set_hover(False, self.clock.now)
        self.run_frames(0.3)
        self.assertFalse(self.frame().expanded)
        self.assertAlmostEqual(self.frame().shape_h, ISLAND_LINE_H, places=3)

    def test_the_buttons_are_not_active_when_the_agent_is_done(self) -> None:
        self.status("thinking")
        self.status("error", "boom")
        self.island.set_hover(True, self.clock.now)
        self.assertFalse(self.frame().active)


class VoiceStateTests(IslandTestCase):
    """kde-agent talk's states: Listening, Hearing you, Munching. They are not run states: no buttons."""

    def test_listening_shows_listening_at_once_and_is_busy(self) -> None:
        self.status("listening")
        self.run_frames(FADE_IN)
        frame = self.frame()
        self.assertEqual(frame.mode, LINE)
        self.assertEqual(frame.headline, "Listening\u2026")
        self.assertTrue(frame.bold)
        self.assertTrue(self.island.working)
        self.assertFalse(frame.active, "a take has no stop or pause button")

    def test_hearing_and_munching_replace_the_listening_word(self) -> None:
        self.status("listening")
        self.status("hearing")
        self.assertEqual(self.frame().headline, "Hearing you\u2026")
        self.status("transcribing")
        self.assertEqual(self.frame().headline, "Munching\u2026")
        self.assertTrue(self.island.working)

    def test_a_take_ignores_the_steps_of_the_line(self) -> None:
        self.status("listening")
        self.step("Open Dolphin")
        self.status("transcribing")
        self.assertEqual(self.frame().headline, "Munching\u2026", "the state word is the headline while a take is on")

    def test_a_take_after_an_answer_starts_clean(self) -> None:
        self.status("thinking")
        self.step("Open Dolphin")
        self.send("text", text="Four.")
        self.status("done")
        self.assertEqual(self.island._mode(), ANSWER)
        self.status("listening")
        self.assertEqual(self.island.phase, LINE)
        self.assertEqual(self.island.answer, "", "the last answer is gone with the new take")
        self.assertEqual(self.island.steps, [])

    def test_a_take_that_stops_claiming_work_goes_idle(self) -> None:
        self.status("listening")
        self.clock.advance(PILL_STALE + 1)
        self.run_frames(0.1)
        self.assertFalse(self.island.working)

    def test_the_wire_accepts_the_voice_states(self) -> None:
        for state in ("listening", "hearing", "transcribing"):
            self.assertEqual(parse_pill(json.dumps({"kind": "status", "state": state}).encode()).state, state)


class FollowUpTests(IslandTestCase):
    """A follow-up take (status listening with followup=true) after an answer: the answer stays, a small line
    says the take listens, and the answer's hold waits. Any other status ends it; idle ends it quietly."""

    def answered(self, text: str = "Four.") -> None:
        self.status("thinking")
        self.send("text", text=text)
        self.status("done")

    def follow_up(self) -> None:
        self.send("status", state="listening", followup=True)

    def test_a_follow_up_keeps_the_answer_open_and_its_hold_waits(self) -> None:
        self.answered()
        self.follow_up()
        self.run_frames(30.0)
        frame = self.frame()
        self.assertEqual(frame.mode, ANSWER, "the answer is still on the island")
        self.assertEqual(frame.answer, "Four.")
        self.assertTrue(frame.followup, "the small line for the take is shown")
        self.assertTrue(self.island.working, "a take is work: the field does not open over it on hover")

    def test_the_small_line_adds_its_height_under_the_answer(self) -> None:
        self.answered()
        plain = self.frame().target_h
        self.follow_up()
        self.assertAlmostEqual(self.frame().target_h, plain + ISLAND_FOLLOW_H)
        self.assertFalse(self.frame().expanded)

    def test_the_big_listening_line_does_not_replace_the_answer(self) -> None:
        self.answered()
        self.follow_up()
        self.assertEqual(self.island.phase, ANSWER)
        self.assertEqual(self.island.answer, "Four.")
        self.assertNotEqual(self.frame().headline, "Listening\u2026")

    def test_a_quiet_end_after_the_hold_goes_to_the_idle_line(self) -> None:
        self.answered()
        self.follow_up()
        self.run_frames(30.0)
        self.status("idle")
        frame = self.frame()
        self.assertEqual(frame.mode, IDLE)
        self.assertFalse(frame.followup)
        self.assertEqual(frame.headline, "Four.", "the idle line keeps the title")
        self.assertFalse(self.island.working)

    def test_a_quick_quiet_end_keeps_the_answer_for_the_rest_of_its_hold(self) -> None:
        self.answered()
        self.follow_up()
        self.run_frames(2.0)
        self.status("idle")
        frame = self.frame()
        self.assertEqual(frame.mode, ANSWER, "the answer stays until its hold ends")
        self.assertFalse(frame.followup)
        self.run_frames(30.0)
        self.assertEqual(self.frame().mode, IDLE)

    def test_speech_in_a_follow_up_takes_over_the_line(self) -> None:
        self.answered()
        self.follow_up()
        self.status("hearing")
        self.assertEqual(self.island.phase, LINE)
        self.assertEqual(self.frame().headline, "Hearing you\u2026")
        self.assertEqual(self.island.answer, "", "the normal flow: the old answer goes with the take")
        self.assertFalse(self.frame().followup)

    def test_a_follow_up_with_no_answer_on_the_island_shows_its_word_in_the_line(self) -> None:
        self.assertEqual(self.island.phase, HIDDEN)
        self.follow_up()
        self.run_frames(FADE_IN)
        frame = self.frame()
        self.assertEqual(frame.mode, IDLE)
        self.assertEqual(frame.headline, ISLAND_FOLLOW_WORD)
        self.assertEqual(ISLAND_FOLLOW_WORD, "Listening for a follow-up\u2026")

    def test_the_hover_does_not_start_the_hold_while_the_take_listens(self) -> None:
        self.answered()
        self.follow_up()
        self.island.set_hover(True, self.clock.now)
        self.island.set_hover(False, self.clock.now)
        self.run_frames(30.0)
        self.assertEqual(self.island._mode(), ANSWER)
        self.assertIsNone(self.island.closes_at)

    def test_the_close_mark_during_a_take_leaves_the_take_word_in_the_line(self) -> None:
        self.answered()
        self.follow_up()
        self.island.close_answer()
        self.assertEqual(self.frame().headline, ISLAND_FOLLOW_WORD)

    def test_a_clear_or_a_new_run_ends_the_follow_up(self) -> None:
        self.answered()
        self.follow_up()
        self.send("clear")
        self.assertFalse(self.island.follow)
        self.answered("Two.")
        self.follow_up()
        self.status("thinking")
        self.assertFalse(self.island.follow)
        self.assertEqual(self.island.answer, "", "a new run starts with an empty answer")

    def test_a_follow_up_message_without_the_flag_is_a_plain_listening_state(self) -> None:
        self.answered()
        self.status("listening")
        self.assertEqual(self.island.phase, LINE)
        self.assertEqual(self.frame().headline, "Listening\u2026")

    def test_the_wire_carries_the_followup_flag(self) -> None:
        raw = {"kind": "status", "state": "listening", "followup": True}
        self.assertIs(parse_pill(json.dumps(raw).encode()).followup, True)
        self.assertIs(parse_pill(json.dumps({"kind": "status", "state": "listening"}).encode()).followup, False)
        self.assertIs(parse_pill(json.dumps({"kind": "status", "state": "listening", "followup": "yes"}).encode()).followup, False)


class ShapeTests(IslandTestCase):
    def test_a_shape_change_animates_in_about_200_ms_with_ease_out(self) -> None:
        shape = Shape(640.0, 36.0)
        shape.aim(900.0, 300.0, 10.0)
        self.assertEqual(shape.value(10.0), (640.0, 36.0))
        half = shape.value(10.0 + ISLAND_SHAPE_S / 2)
        self.assertGreater(half[0], 640.0 + 0.5 * 260.0, "ease-out covers more than half at mid time")
        self.assertLess(half[0], 900.0)
        self.assertEqual(shape.value(10.0 + ISLAND_SHAPE_S), (900.0, 300.0))
        self.assertTrue(shape.settled(10.0 + ISLAND_SHAPE_S))
        self.assertFalse(shape.settled(10.0 + ISLAND_SHAPE_S / 2))

    def test_a_retarget_starts_from_where_the_shape_is(self) -> None:
        shape = Shape(640.0, 36.0)
        shape.aim(900.0, 300.0, 0.0)
        mid = shape.value(ISLAND_SHAPE_S / 2)
        shape.aim(640.0, 36.0, ISLAND_SHAPE_S / 2)
        self.assertEqual(shape.value(ISLAND_SHAPE_S / 2), mid)
        self.assertEqual(shape.value(ISLAND_SHAPE_S / 2 + ISLAND_SHAPE_S), (640.0, 36.0))

    def test_the_answer_is_as_wide_as_its_text_up_to_900(self) -> None:
        self.status("thinking")
        self.send("text", text="Four.")
        self.status("done")
        self.run_frames(ISLAND_SHAPE_S + 0.05)
        short = self.frame()
        self.assertEqual(short.target_w, ISLAND_LINE_W, "a short answer is the line's width")
        self.assertLess(short.target_h, 120)

        self.island.close_answer()
        self.run_frames(ISLAND_SHAPE_S)
        self.status("thinking")
        self.send("text", text="word " * 400)
        self.status("done")
        long = self.frame()
        self.assertEqual(long.target_w, ISLAND_ANSWER_W)

    def test_the_answer_grows_to_the_cap_and_no_further(self) -> None:
        self.island.set_cap(300.0)
        self.status("thinking")
        self.send("text", text="a long answer line " * 400)
        self.status("done")
        self.assertEqual(self.frame().target_h, 300.0)

    def test_the_default_cap_is_about_a_third_of_a_1440_screen(self) -> None:
        self.assertAlmostEqual(ISLAND_CAP_DEFAULT, 1440 * 0.35, delta=1)

    def test_a_short_answer_is_not_taller_than_its_text(self) -> None:
        self.island.set_cap(900.0)
        self.status("thinking")
        self.send("text", text="Four.")
        self.status("done")
        _, text_h, height = self.island._answer_size()
        self.assertLess(height, ISLAND_LINE_H + 8 + text_h + 12 + 1)
        self.assertGreater(height, ISLAND_LINE_H)

    def test_busy_only_while_the_shape_or_the_fade_moves(self) -> None:
        self.status("thinking")
        self.assertTrue(self.island.busy(self.clock.now), "a fade in is running")
        self.run_frames(FADE_IN + ISLAND_SHAPE_S + 0.05)
        self.assertFalse(self.island.busy(self.clock.now))
        self.send("text", text="Four.")
        self.status("done")
        self.frame()
        self.assertTrue(self.island.busy(self.clock.now), "a shape change from a message (the answer) animates")

    def test_a_hover_animates_the_shape(self) -> None:
        self.status("acting")
        self.send("step", text="one")
        self.run_frames(FADE_IN + ISLAND_SHAPE_S + 0.05)
        self.island.set_hover(True, self.clock.now)
        frame = self.frame()
        self.assertLess(frame.shape_h, frame.target_h, "the expand animates")
        self.assertTrue(self.island.busy(self.clock.now))

    def test_hover_on_the_idle_line_with_no_answer_shows_the_last_steps(self) -> None:
        self.status("acting")
        self.send("step", text="one")
        self.send("step", text="two")
        self.status("done")
        self.island.set_hover(True, self.clock.now)
        frame = self.frame()
        self.assertTrue(frame.expanded)
        self.assertEqual(frame.rows, ["one", "two"])
        self.assertEqual(frame.dot, "idle")
        self.assertFalse(frame.active, "no play/pause or stop after the run")


class OutlineTests(unittest.TestCase):
    def test_a_square_rectangle_has_four_corners(self) -> None:
        points = rounded_outline(0, 0, 100, 40, 0, 0)
        self.assertEqual(sorted(points), sorted([(0, 0), (100, 0), (100, 40), (0, 40)]))

    def test_bottom_corners_are_rounded_and_top_ones_square(self) -> None:
        points = rounded_outline(0, 0, 640, 36, 0, 16)
        self.assertIn((0, 0), points, "the top-left corner stays square")
        self.assertIn((640, 0), points, "the top-right corner stays square")
        self.assertFalse(any(x < 1 and y > 34 for x, y in points), "the bottom-left corner is rounded")
        for x, y in points:
            self.assertTrue(0 - 1e-9 <= x <= 640 + 1e-9 and 0 - 1e-9 <= y <= 36 + 1e-9, (x, y))

    def test_the_arc_points_sit_on_the_radius(self) -> None:
        points = rounded_outline(0, 0, 100, 100, 0, 20, arc=8)
        cx, cy = 20.0, 80.0
        arc = [(x, y) for x, y in points if x < 20 and y > 80 - 1e-6 or (x < 20 and y > 60)]
        for x, y in arc:
            if x < 20 and y > 80:
                self.assertAlmostEqual(math.hypot(x - cx, y - cy), 20.0, places=6)

    def test_the_radius_is_capped_by_the_size(self) -> None:
        points = rounded_outline(0, 0, 20, 10, 0, 50)
        for x, y in points:
            self.assertTrue(-1e-9 <= x <= 20 + 1e-9 and -1e-9 <= y <= 10 + 1e-9)


class HideTimerTests(IslandTestCase):
    """The island hides after KDE_AGENT_ISLAND_HIDE_S (60) seconds with no activity. The timer waits while
    activity lasts, and starts again when it ends. The next message shows the island again."""

    def answered(self, text: str = "Four.") -> None:
        self.status("thinking")
        self.send("text", text=text)
        self.status("done")

    def test_the_default_is_sixty_seconds(self) -> None:
        self.assertEqual(ISLAND_HIDE_S, 60.0)
        self.assertEqual(Island().hide_after, 60.0)

    def test_an_answered_island_hides_after_sixty_idle_seconds(self) -> None:
        self.answered()
        self.run_frames(59.0)
        self.assertNotEqual(self.island.phase, HIDDEN, "59 s: still shown (the answer has closed into the idle line)")
        self.assertEqual(self.island._mode(), IDLE)
        self.run_frames(1.5)
        self.assertEqual(self.island.phase, HIDDEN)
        self.assertTrue(self.island.hidden)
        self.run_frames(FADE_OUT + 0.01)
        self.assertEqual(self.island.presence, 0.0, "the island fades out as it hides")

    def test_the_timer_counts_from_the_done_message_not_from_the_answer_close(self) -> None:
        self.answered()
        self.run_frames(9.5)
        self.assertEqual(self.island._mode(), IDLE, "the answer has closed")
        self.run_frames(49.0)
        self.assertNotEqual(self.island.phase, HIDDEN, "58.5 s after the done message")
        self.run_frames(1.6)
        self.assertTrue(self.island.hidden, "60 s after the done message, not 60 s after the close")

    def test_zero_never_hides_the_island(self) -> None:
        island = Island(hide_after=0)
        island.apply(message("status", state="thinking"), self.clock.now)
        island.apply(message("text", text="Four."), self.clock.now)
        island.apply(message("status", state="done"), self.clock.now)
        for _ in range(60 * 15):
            self.clock.advance(1.0)
            island.tick(self.clock.now, 1.0)
        self.assertEqual(island.phase, IDLE, "the answer closed into the idle line, and stayed")
        self.assertFalse(island.hidden)

    def test_a_hover_holds_the_timer_and_leaving_restarts_it(self) -> None:
        self.answered()
        self.run_frames(50.0)
        self.island.set_hover(True, self.clock.now)
        self.run_frames(100.0)
        self.assertFalse(self.island.hidden, "a hovered island stays")
        self.island.set_hover(False, self.clock.now)
        self.run_frames(59.0)
        self.assertFalse(self.island.hidden, "leaving restarts the 60 s")
        self.run_frames(1.5)
        self.assertTrue(self.island.hidden)

    def test_a_running_answer_or_take_holds_the_timer(self) -> None:
        self.status("thinking")
        self.step("Open Dolphin")
        self.run_frames(200.0)
        self.assertFalse(self.island.hidden, "a run that is on keeps the island")
        self.send("text", text="Four.")
        self.status("done")
        self.run_frames(59.0)
        self.assertFalse(self.island.hidden)
        self.run_frames(1.5)
        self.assertTrue(self.island.hidden)
        self.status("listening")
        self.run_frames(200.0)
        self.assertFalse(self.island.hidden, "a take that listens keeps the island")

    def test_a_follow_up_take_holds_the_timer_too(self) -> None:
        self.answered()
        self.send("status", state="listening", followup=True)
        self.run_frames(120.0)
        self.assertFalse(self.island.hidden)
        self.send("status", state="idle")
        self.run_frames(59.0)
        self.assertFalse(self.island.hidden)
        self.run_frames(1.5)
        self.assertTrue(self.island.hidden)

    def test_cards_a_picture_in_picture_or_the_ask_field_on_screen_hold_the_timer(self) -> None:
        self.answered()
        self.island.set_external(True, self.clock.now)
        self.run_frames(150.0)
        self.assertFalse(self.island.hidden, "an open field, a card strip or a picture-in-picture is activity")
        self.island.set_external(False, self.clock.now)
        self.run_frames(59.0)
        self.assertFalse(self.island.hidden)
        self.run_frames(1.5)
        self.assertTrue(self.island.hidden)

    def test_a_takeover_countdown_holds_the_timer(self) -> None:
        self.answered()
        self.send("takeover", seconds=30)
        self.run_frames(120.0)
        self.assertFalse(self.island.hidden)

    def test_a_message_restarts_the_timer(self) -> None:
        self.answered()
        self.run_frames(50.0)
        self.step("late step")
        self.run_frames(50.0)
        self.assertFalse(self.island.hidden)
        self.run_frames(11.0)
        self.assertTrue(self.island.hidden)

    def test_the_next_message_shows_a_hidden_island_again(self) -> None:
        self.answered()
        self.run_frames(61.0)
        self.assertTrue(self.island.hidden)
        self.status("thinking")
        self.assertFalse(self.island.hidden)
        self.assertEqual(self.island._mode(), LINE)
        self.run_frames(FADE_IN)
        self.assertEqual(self.island.presence, 1.0)

    def test_a_takeover_or_a_follow_up_shows_a_hidden_island_again(self) -> None:
        self.answered()
        self.run_frames(61.0)
        self.send("takeover", seconds=5)
        self.assertFalse(self.island.hidden, "a takeover shows the island")
        self.run_frames(61.0)
        self.assertFalse(self.island.hidden, "a countdown that runs is activity")
        self.send("takeover", seconds=0)
        self.run_frames(61.0)
        self.assertTrue(self.island.hidden)
        self.send("status", state="listening", followup=True)
        self.assertFalse(self.island.hidden, "a follow-up take shows the island")

    def test_the_ask_field_opened_after_a_hide_brings_back_the_idle_line(self) -> None:
        self.answered()
        self.run_frames(61.0)
        self.assertTrue(self.island.hidden)
        self.send("ask", state="open")
        self.assertFalse(self.island.hidden)
        self.assertEqual(self.island._mode(), IDLE)
        self.assertEqual(self.frame().headline, "Four.")

    def test_the_ask_field_before_any_question_does_not_show_an_empty_island(self) -> None:
        self.send("ask", state="open")
        self.assertTrue(self.island.hidden, "no title yet: the island stays hidden, as before the first question")

    def test_a_hidden_island_does_not_come_back_from_a_hover_alone(self) -> None:
        self.answered()
        self.run_frames(61.0)
        self.island.set_hover(True, self.clock.now)
        self.assertEqual(self.island._mode(), HIDDEN, "the pointer alone does not show it")
        self.assertTrue(self.island.hidden)

    def test_the_hide_timer_is_the_same_for_the_first_question_and_the_answers(self) -> None:
        # Before any question the island is hidden already (no timer needed); clear hides it at once.
        self.assertTrue(self.island.hidden)
        self.answered()
        self.send("clear")
        self.assertTrue(self.island.hidden)


class HideEnvironmentTests(unittest.TestCase):
    def test_the_variable_sets_the_hide_time(self) -> None:
        self.assertEqual(hide_seconds({"KDE_AGENT_ISLAND_HIDE_S": "120"}), 120.0)
        self.assertEqual(hide_seconds({"KDE_AGENT_ISLAND_HIDE_S": " 2.5 "}), 2.5)
        self.assertEqual(ISLAND_HIDE_ENV, "KDE_AGENT_ISLAND_HIDE_S")

    def test_zero_means_never(self) -> None:
        self.assertEqual(hide_seconds({"KDE_AGENT_ISLAND_HIDE_S": "0"}), 0.0)
        self.assertEqual(Island(hide_after=hide_seconds({"KDE_AGENT_ISLAND_HIDE_S": "0"})).hide_after, 0.0)

    def test_unset_empty_or_bad_values_give_the_default(self) -> None:
        for env in ({}, {"KDE_AGENT_ISLAND_HIDE_S": ""}, {"KDE_AGENT_ISLAND_HIDE_S": "soon"},
                    {"KDE_AGENT_ISLAND_HIDE_S": "-5"}, {"KDE_AGENT_ISLAND_HIDE_S": "inf"},
                    {"KDE_AGENT_ISLAND_HIDE_S": "nan"}):
            self.assertEqual(hide_seconds(env), 60.0, env)


class MeasureTests(unittest.TestCase):
    def test_the_default_estimate_wraps_at_the_width(self) -> None:
        width, height = estimate_measure("x" * 200, 180.0)
        self.assertEqual(width, 180.0)
        self.assertGreater(height, 22.0 * 2 - 1e-9)

    def test_a_short_text_is_its_own_width(self) -> None:
        width, height = estimate_measure("Four.", 860.0)
        self.assertAlmostEqual(width, 5 * 9.0)
        self.assertAlmostEqual(height, 22.0)



class CounterTextTests(unittest.TestCase):
    """The counter's text: the time in whole seconds, minutes from one minute on, the step part from the first tool step."""

    def test_the_time_is_whole_seconds_then_minutes_and_seconds(self) -> None:
        self.assertEqual(elapsed_text(0), "0 s")
        self.assertEqual(elapsed_text(0.9), "0 s")
        self.assertEqual(elapsed_text(12.4), "12 s")
        self.assertEqual(elapsed_text(59.9), "59 s")
        self.assertEqual(elapsed_text(60), "1 m 00 s")
        self.assertEqual(elapsed_text(65.2), "1 m 05 s")
        self.assertEqual(elapsed_text(125.7), "2 m 05 s")
        self.assertEqual(elapsed_text(-3), "0 s", "a clock that runs backwards shows zero")

    def test_the_step_part_comes_from_the_first_tool_step(self) -> None:
        self.assertEqual(counter_text(0, 12), "12 s", "before the first tool step: the time only")
        self.assertEqual(counter_text(3, 12), "Step 3 \u00b7 12 s")
        self.assertEqual(counter_text(12, 65), "Step 12 \u00b7 1 m 05 s")


class CounterTests(IslandTestCase):
    """The line's counter while a run works: "Step N · time", counted from the run's start."""

    def counter(self) -> str:
        return self.frame().counter

    def test_a_run_shows_the_time_then_the_steps_it_has_taken(self) -> None:
        self.status("thinking")
        self.run_frames(0.5)
        self.assertEqual(self.counter(), "0 s", "before the first tool step only the time")
        self.run_frames(0.6)
        self.status("acting")
        self.send("step", text="Open Dolphin", tool=True)
        self.run_frames(0.4)
        self.assertEqual(self.counter(), "Step 1 · 1 s")

    def test_only_tool_steps_are_counted(self) -> None:
        self.status("acting")
        self.send("step", text="Open Dolphin", tool=True)
        self.send("step", text="Reading a file failed")  # a failed tool's step, or a note: not a tool call
        self.send("step", text="Still working. Click Stop to cancel.")
        self.send("step", text="Open Dolphin", tool=True)
        self.assertEqual(self.counter(), "Step 2 · 0 s")

    def test_the_counter_moves_once_a_second(self) -> None:
        self.status("thinking")
        self.run_frames(1.05)
        self.assertEqual(self.counter(), "1 s")
        self.run_frames(1.0)
        self.assertEqual(self.counter(), "2 s")
        self.run_frames(58.0)
        self.assertEqual(self.counter(), "1 m 00 s")

    def test_the_counter_is_there_while_thinking_acting_and_paused(self) -> None:
        for state in ("thinking", "acting", "paused"):
            self.status(state)
            self.assertNotEqual(self.counter(), "", state)
        self.status("acting")
        self.send("takeover", seconds=4)
        self.assertIn("Paused", self.frame().headline)
        self.assertNotEqual(self.counter(), "", "a takeover countdown is a paused run")

    def test_it_is_not_there_for_a_take_an_idle_line_or_an_answer(self) -> None:
        for state in ("listening", "hearing", "transcribing"):
            self.status(state)
            self.assertEqual(self.counter(), "", state)
        self.status("thinking")
        self.send("text", text="Four.")
        self.status("done")
        self.assertEqual(self.island._mode(), ANSWER)
        self.assertEqual(self.frame().counter, "", "the answer has no counter")
        self.island.close_answer()
        self.assertEqual(self.island._mode(), IDLE)
        self.assertEqual(self.frame().counter, "")

    def test_the_hover_view_has_the_counter_too(self) -> None:
        self.status("acting")
        self.send("step", text="one", tool=True)
        self.island.set_hover(True, self.clock.now)
        self.run_frames(ISLAND_SHAPE_S + 0.05)
        frame = self.frame()
        self.assertTrue(frame.expanded)
        self.assertEqual(frame.counter, "Step 1 \u00b7 0 s")

    def test_a_new_run_starts_the_count_and_the_clock_again(self) -> None:
        self.status("thinking")
        self.send("step", text="one", tool=True)
        self.send("step", text="two", tool=True)
        self.run_frames(7.5)
        self.assertEqual(self.counter(), "Step 2 \u00b7 7 s")
        self.send("clear")
        self.status("thinking")
        self.assertEqual(self.counter(), "0 s")
        self.send("step", text="three", tool=True)
        self.assertEqual(self.counter(), "Step 1 \u00b7 0 s")

    def test_a_new_run_after_an_answer_starts_at_zero_even_without_a_clear(self) -> None:
        self.status("thinking")
        self.send("step", text="one", tool=True)
        self.run_frames(3.0)
        self.status("done")
        self.run_frames(1.0)
        self.status("thinking")
        self.run_frames(0.2)
        self.assertEqual(self.counter(), "0 s")

    def test_a_stale_run_shows_no_counter(self) -> None:
        self.status("acting")
        self.run_frames(PILL_STALE + 1.0)
        self.assertEqual(self.island.status, "idle")
        self.assertEqual(self.island._counter(self.clock.now), "", "a Pi that died mid-turn does not count on")

    def test_the_counter_of_a_run_is_kept_while_the_island_is_hovered(self) -> None:
        self.status("thinking")
        self.island.set_hover(True, self.clock.now)
        self.run_frames(3.05)
        frame = self.frame()
        self.assertTrue(frame.expanded)
        self.assertEqual(frame.counter, "3 s")


class RemarkTests(IslandTestCase):
    """The model's short text before a tool call: one dim line under the headline, LINE mode only."""

    TEXT = "The stream failed, I try again."

    def test_a_remark_is_a_second_line_that_grows_the_line_by_one_line(self) -> None:
        self.status("acting")
        self.send("step", text="Open Dolphin", tool=True)
        self.send("remark", text=self.TEXT)
        self.run_frames(FADE_IN + ISLAND_SHAPE_S + 0.05)
        frame = self.frame()
        self.assertEqual(frame.mode, LINE)
        self.assertEqual(frame.remark, self.TEXT)
        self.assertEqual(frame.headline, "Open Dolphin", "the headline is still the current action")
        self.assertAlmostEqual(frame.target_h, ISLAND_LINE_H + ISLAND_REMARK_H)
        self.assertEqual(frame.target_w, ISLAND_LINE_W)

    def test_the_latest_remark_replaces_the_one_before(self) -> None:
        self.status("acting")
        self.send("remark", text="First try.")
        self.send("remark", text="Second try.")
        self.assertEqual(self.frame().remark, "Second try.")

    def test_a_remark_is_cleaned_and_an_empty_one_changes_nothing(self) -> None:
        self.status("acting")
        self.send("remark", text="  The log\n\n  says   it failed. ")
        self.assertEqual(self.frame().remark, "The log says it failed.")
        self.send("remark", text="   ")
        self.assertEqual(self.frame().remark, "The log says it failed.", "an empty remark keeps the last one")

    def test_the_remark_is_not_shown_in_the_answer_or_the_idle_line(self) -> None:
        self.status("thinking")
        self.send("remark", text=self.TEXT)
        self.send("text", text="Four.")
        self.status("done")
        self.assertEqual(self.island._mode(), ANSWER)
        self.assertEqual(self.frame().remark, "")
        self.island.close_answer()
        self.assertEqual(self.island._mode(), IDLE)
        self.assertEqual(self.frame().remark, "")

    def test_a_clear_removes_the_remark(self) -> None:
        self.status("acting")
        self.send("remark", text=self.TEXT)
        self.send("clear")
        self.assertEqual(self.island.remark, "")
        self.status("thinking")
        self.assertEqual(self.frame().remark, "")

    def test_a_new_run_removes_the_remark_of_the_last_one(self) -> None:
        self.status("thinking")
        self.send("remark", text=self.TEXT)
        self.send("text", text="Four.")
        self.status("done")
        self.run_frames(0.1)
        self.status("thinking")  # a new run without a clear
        self.run_frames(0.1)
        self.assertEqual(self.frame().remark, "")
        self.assertEqual(self.frame().target_h, ISLAND_LINE_H)

    def test_the_expanded_line_shows_the_remark_above_the_last_steps(self) -> None:
        self.status("acting")
        for name in ("one", "two", "three", "four", "five"):
            self.send("step", text=name, tool=True)
        self.send("remark", text=self.TEXT)
        self.island.set_hover(True, self.clock.now)
        self.run_frames(ISLAND_SHAPE_S + 0.05)
        frame = self.frame()
        self.assertTrue(frame.expanded)
        self.assertEqual(frame.remark, self.TEXT)
        self.assertEqual(frame.rows, ["two", "three", "four", "five"])
        expanded_h = ISLAND_LINE_H + ISLAND_REMARK_H + ISLAND_LIST_ROWS * ISLAND_ROW_H + 10
        self.assertAlmostEqual(frame.target_h, expanded_h)

    def test_a_remark_is_activity_so_the_idle_timer_waits(self) -> None:
        self.status("done")  # no answer: the idle line
        self.run_frames(0.1)
        self.clock.advance(59.0)
        self.send("remark", text=self.TEXT)
        self.run_frames(2.0)
        self.assertFalse(self.island.hidden, "a remark is a message: the island stays")

    def test_the_wire_accepts_a_remark_and_the_tool_flag(self) -> None:
        self.assertEqual(parse_pill(json.dumps({"kind": "remark", "text": "Again."}).encode()).text, "Again.")
        self.assertIs(parse_pill(json.dumps({"kind": "step", "text": "x", "tool": True}).encode()).tool, True)
        self.assertIs(parse_pill(json.dumps({"kind": "step", "text": "x"}).encode()).tool, False)


if __name__ == "__main__":
    unittest.main()
