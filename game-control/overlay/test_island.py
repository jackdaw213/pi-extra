"""The Dynamic Island's state machine (scene.Island) and its geometry. No Qt: the tests step the clock.

The island shows the current action, the last steps on hover, the answer after the agent is done
(up to a cap, then it scrolls), and the idle line with the last result's title. It never shows
thinking, and text is collected silently until the run is done (DESIGN-dynamic-island.md).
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
    ISLAND_ROW_H,
    ISLAND_SHAPE_S,
    LINE,
    PILL_STALE,
    Island,
    Shape,
    estimate_measure,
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
        self.island.set_hover(True, self.clock.now)
        self.frame()
        self.assertTrue(self.island.busy(self.clock.now), "the expand is running")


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


class MeasureTests(unittest.TestCase):
    def test_the_default_estimate_wraps_at_the_width(self) -> None:
        width, height = estimate_measure("x" * 200, 180.0)
        self.assertEqual(width, 180.0)
        self.assertGreater(height, 22.0 * 2 - 1e-9)

    def test_a_short_text_is_its_own_width(self) -> None:
        width, height = estimate_measure("Four.", 860.0)
        self.assertAlmostEqual(width, 5 * 9.0)
        self.assertAlmostEqual(height, 22.0)


if __name__ == "__main__":
    unittest.main()
