"""Tests of the overlay running in this process on the offscreen Qt platform.

This module is the only one that creates a QGuiApplication (Qt allows one per process). The
environment is set before anything imports Qt: offscreen platform, no Wayland, and temporary
runtime and pill directories, so a live overlay on this desktop is never touched.

Run with the rest of the suite from kde-agent/:
    python3 -m unittest discover -s overlay -v
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import tempfile
import time
import unittest

_RUNTIME = tempfile.mkdtemp(prefix="gc-overlay-rt-")
_PILLS = tempfile.mkdtemp(prefix="gc-overlay-pills-")
os.chmod(_RUNTIME, 0o700)
os.chmod(_PILLS, 0o700)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["KDE_AGENT_OVERLAY_OFFSCREEN"] = "1"
os.environ["XDG_RUNTIME_DIR"] = _RUNTIME
os.environ["KDE_AGENT_PILL_DIR"] = _PILLS
# The island sits under the top panel of the real session. The tests use flush top (0 px); test_panel.py covers the panel.
os.environ["KDE_AGENT_ISLAND_TOP"] = "0"
os.environ.pop("WAYLAND_DISPLAY", None)

import overlay as ov  # noqa: E402
from panel import APPLETS_FILE, MOVE_S, VIEWS_FILE, ConfigWatch, TopOffset, top_panel_thickness  # noqa: E402
from protocol import CAPTURE_REPLY_EMPTY, CAPTURE_REPLY_SHOWN  # noqa: E402


def pump(app, seconds: float) -> None:
    from PySide6.QtCore import QEventLoop

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)


def wait_for(app, predicate, seconds: float = 3.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        pump(app, 0.02)
    return predicate()


class _FakeLibrary:
    def __getattr__(self, name):
        return lambda *args: None


class OverlayQtTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtGui import QGuiApplication

        cls.app = QGuiApplication.instance() or QGuiApplication([ov.BIN])
        cls.lock = ov._take_instance_lock(_RUNTIME)
        assert cls.lock is not None, "the test runtime dir is already locked"
        cls.overlay = ov.Overlay(cls.app, _RUNTIME, cls.lock, _PILLS)
        cls.indicator_path = os.path.join(_RUNTIME, "computer-use-linux-indicator.sock")
        cls.pill_path = os.path.join(_PILLS, "pill.sock")
        cls.events_path = os.path.join(_PILLS, "pill-events.sock")
        cls.client = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        cls.client.bind(f"\0gc-overlay-test-client-{os.getpid()}")  # per process: concurrent runs must not clash
        cls.client.settimeout(3.0)
        cls.pill_client = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()
        cls.pill_client.close()
        cls.overlay.close()
        cls.lock = None
        shutil.rmtree(_RUNTIME, ignore_errors=True)
        shutil.rmtree(_PILLS, ignore_errors=True)

    def indicator(self, payload: dict) -> None:
        self.client.sendto(json.dumps(payload).encode(), self.indicator_path)

    def pill(self, payload: dict) -> None:
        self.pill_client.sendto(json.dumps(payload).encode(), self.pill_path)

    def capture_reply(self) -> bytes:
        """Send `begin` and wait for the answer. The overlay runs in this process, so pump its loop meanwhile."""
        self.client.setblocking(False)
        try:
            while True:  # drop answers to earlier requests
                self.client.recvfrom(64)
        except BlockingIOError:
            pass
        self.client.sendto(b'{"capture":"begin"}', self.indicator_path)
        end = time.monotonic() + 3.0
        try:
            while time.monotonic() < end:
                pump(self.app, 0.01)
                try:
                    reply, _sender = self.client.recvfrom(64)
                    return reply
                except BlockingIOError:
                    continue
        finally:
            self.client.settimeout(3.0)
        raise TimeoutError("no capture reply")

    def settle(self) -> None:
        """Start from an idle overlay: fresh indicator and island, no windows, no recent removal."""
        clock = self.overlay.clock
        self.overlay.indicator = ov.Indicator(clock)
        self.overlay.island = ov.Island(measure=ov.make_measure())
        self.overlay.ask = ov.AskPanel(clock)  # a field opened by hover in an earlier test must not show here
        self.overlay.surfaces.clear()
        self.overlay.gate.suspended = False
        pump(self.app, 0.3)
        self.assertEqual(self.overlay.surfaces.count(), 0)

    def test_a_click_puts_the_halo_and_the_cursor_on_screen(self) -> None:
        self.settle()
        self.indicator({"agent": "Claude", "tool": "click", "x": 400, "y": 300, "space": [800, 600]})
        pump(self.app, 0.05)
        self.overlay.render()
        pump(self.app, 0.05)
        kinds = sorted(key[0] for key in self.overlay.surfaces.live)
        self.assertEqual(kinds.count("edge"), 4 * len(self.app.screens()))
        self.assertIn("cursor", kinds)
        self.assertTrue(self.overlay.indicator.active)

    def test_a_capture_is_answered_shown_and_hides_everything(self) -> None:
        self.settle()
        self.indicator({"agent": "Claude", "tool": "click", "x": 400, "y": 300, "space": [800, 600]})
        self.assertTrue(wait_for(self.app, lambda: self.overlay.surfaces.count() > 0))
        self.assertEqual(self.capture_reply(), CAPTURE_REPLY_SHOWN)
        self.assertTrue(self.overlay.gate.suspended)
        self.assertEqual(self.overlay.surfaces.count(), 0)
        self.client.sendto(b'{"capture":"end"}', self.indicator_path)
        self.assertTrue(wait_for(self.app, lambda: not self.overlay.gate.suspended))
        self.assertTrue(wait_for(self.app, lambda: self.overlay.surfaces.count() > 0))

    def test_a_capture_over_an_empty_overlay_is_answered_empty(self) -> None:
        self.settle()
        self.assertEqual(self.capture_reply(), CAPTURE_REPLY_EMPTY)
        self.client.sendto(b'{"capture":"end"}', self.indicator_path)
        pump(self.app, 0.05)

    def test_a_held_capture_lock_keeps_the_overlay_blank(self) -> None:
        import fcntl

        self.settle()
        self.indicator({"agent": "Claude", "tool": "click", "x": 100, "y": 100, "space": [800, 600]})
        self.assertTrue(wait_for(self.app, lambda: self.overlay.surfaces.count() > 0))
        other = os.open(os.path.join(_RUNTIME, "computer-use-linux-indicator.capture"), os.O_RDWR)
        try:
            fcntl.flock(other, fcntl.LOCK_SH)
            self.assertEqual(self.capture_reply(), CAPTURE_REPLY_SHOWN)
            pump(self.app, 0.3)
            self.assertEqual(self.overlay.surfaces.count(), 0, "drawn during a capture")
            self.assertTrue(self.overlay.gate.suspended)
        finally:
            os.close(other)
        self.assertTrue(wait_for(self.app, lambda: not self.overlay.gate.suspended, 2.0))

    def test_the_island_shows_the_step_and_the_pill_events_reach_the_extension(self) -> None:
        self.settle()
        if os.path.exists(self.events_path):
            os.unlink(self.events_path)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        listener.bind(self.events_path)
        listener.settimeout(2.0)
        try:
            self.pill({"kind": "status", "state": "thinking", "source": "extension"})
            self.pill({"kind": "thinking", "text": "Looking at the dialog."})
            self.pill({"kind": "step", "text": "Open Dolphin"})
            self.assertTrue(wait_for(self.app, lambda: self.island_window() is not None))
            self.settle_hover()
            self.assertEqual(self.island_window().property("headline"), "Open Dolphin")
            self.assertEqual(self.island_window().property("answer"), "", "thinking is not shown")
            for name in ("pause", "resume", "stop"):
                self.overlay.bridge.qobject.pillEvent(name)
                data, _ = listener.recvfrom(256)
                self.assertEqual(json.loads(data), {"event": name})
        finally:
            listener.close()
            os.unlink(self.events_path)

    def test_a_pill_without_a_listener_is_not_an_error(self) -> None:
        if os.path.exists(self.events_path):
            os.unlink(self.events_path)
        self.overlay.bridge.qobject.pillEvent("stop")  # must not raise
        self.overlay.bridge.qobject.islandStop()  # the island's stop: no listener is not an error either
        self.overlay.bridge.qobject.islandToggle()

    def test_a_second_overlay_cannot_take_the_lock(self) -> None:
        self.assertIsNone(ov._take_instance_lock(_RUNTIME))

    def test_the_island_answer_is_capped_in_the_model(self) -> None:
        self.settle()
        self.pill({"kind": "status", "state": "thinking"})
        self.pill({"kind": "text", "text": "w" * 30000})
        self.pill({"kind": "status", "state": "done"})
        pump(self.app, 0.05)
        self.overlay.render()
        self.assertLessEqual(len(self.overlay.island.answer), 20_000)

    def use_top(self, value: int) -> None:
        """The island's top offset for this test (a fixed value); the overlay's own offset comes back after it."""
        previous = self.overlay.top
        self.overlay.top = ov.TopOffset(lambda: value)
        self.addCleanup(setattr, self.overlay, "top", previous)

    def top_edge(self):
        screen = self.app.screens()[0]
        return self.overlay.surfaces.live.get(("edge", screen.name(), "top"))

    def test_the_island_sits_below_the_top_panel_with_rounded_top_corners(self) -> None:
        self.use_top(32)
        window = self.start_island({"kind": "status", "state": "thinking"}, {"kind": "step", "text": "Open Dolphin"})
        self.assertEqual(window.property("marginTop"), 32, "the window starts under the panel")
        self.assertTrue(window.property("flushTop"), "no bleed: the body starts at the window's top")
        key = next(k for k in self.overlay.surfaces.live if k[0] == "island")
        points = self.overlay._masks[key]
        x0 = (round(ov.ISLAND_WINDOW_W) - self.overlay.island.frame(self.overlay.clock()).shape_w) / 2
        self.assertEqual(min(y for _x, y in points), 0, "the outline starts at the window's top")
        self.assertFalse(any(abs(x - x0) < 1 and y < 1 for x, y in points), "the top-left corner is rounded")
        self.assertEqual(round(self.overlay._island_bottom), round(32 + self.overlay.island.frame(self.overlay.clock()).shape_h))

    def test_the_island_keeps_its_offset_while_the_cursor_shows(self) -> None:
        # Regression: the cursor's own top margin reused the name of the island's offset, and the island
        # moved to the cursor's height.
        self.use_top(32)
        self.settle()
        self.pill({"kind": "status", "state": "acting"})
        self.pill({"kind": "step", "text": "Open Dolphin"})
        self.indicator({"agent": "Claude", "tool": "click", "x": 400, "y": 300, "space": [800, 600]})
        self.assertTrue(wait_for(self.app, lambda: self.island_window() is not None and self.top_edge() is not None))
        self.overlay.render()
        self.assertEqual(self.island_window().property("marginTop"), 32)
        self.assertTrue(self.island_window().property("flushTop"))

    def test_with_no_island_what_sits_under_it_starts_below_the_panel(self) -> None:
        self.use_top(32)
        self.settle()
        self.overlay.render()
        self.assertEqual(self.overlay._island_bottom, 32.0)
        self.assertEqual(self.overlay.cards_top(), round(32 + ov.CARDS_GAP))

    def test_without_a_panel_the_island_is_flush_and_keeps_its_bleed(self) -> None:
        self.use_top(0)
        window = self.start_island({"kind": "status", "state": "thinking"}, {"kind": "step", "text": "Open Dolphin"})
        self.assertEqual(window.property("marginTop"), 0)
        self.assertFalse(window.property("flushTop"))

    def test_the_top_strip_has_a_gap_under_the_island_when_the_island_reaches_it(self) -> None:
        self.use_top(0)
        self.settle()
        self.pill({"kind": "status", "state": "acting"})
        self.pill({"kind": "step", "text": "Open Dolphin"})
        self.indicator({"agent": "Claude", "tool": "click", "x": 400, "y": 300, "space": [800, 600]})
        self.assertTrue(wait_for(self.app, lambda: self.island_window() is not None and self.top_edge() is not None))
        self.settle_hover()
        window = self.island_window()
        edge = self.top_edge()
        shape_w = window.property("shapeW")
        width = self.app.screens()[0].geometry().width()
        gap_start, gap_end = edge.property("gapStart"), edge.property("gapEnd")
        self.assertAlmostEqual(gap_start, (width - shape_w) / 2 - 12, delta=1.5, msg="12 px before the island")
        self.assertAlmostEqual(gap_end, (width + shape_w) / 2 + 12, delta=1.5, msg="12 px after the island")
        self.assertTrue(edge.property("gapped"))

    def test_the_top_strip_is_whole_when_the_panel_is_above_it(self) -> None:
        self.use_top(32)
        self.settle()
        self.pill({"kind": "status", "state": "acting"})
        self.pill({"kind": "step", "text": "Open Dolphin"})
        self.indicator({"agent": "Claude", "tool": "click", "x": 400, "y": 300, "space": [800, 600]})
        self.assertTrue(wait_for(self.app, lambda: self.island_window() is not None and self.top_edge() is not None))
        self.assertEqual(self.top_edge().property("gapStart"), -1.0, "the island is under the strip (32 px > 26 px)")
        self.assertFalse(self.top_edge().property("gapped"))

    def test_a_full_screen_report_moves_the_island_to_the_top_edge_and_back(self) -> None:
        self.addCleanup(self.overlay.fullscreen.report, "", False)
        self.use_top(32)
        window = self.start_island({"kind": "status", "state": "thinking"}, {"kind": "step", "text": "Open Dolphin"})
        self.assertEqual(window.property("marginTop"), 32)
        self.indicator({"agent": "Claude", "tool": "click", "x": 400, "y": 300, "space": [800, 600]})  # the halo, so the strip exists
        self.assertTrue(wait_for(self.app, lambda: self.top_edge() is not None))
        self.settle_hover()
        window = self.island_window()  # made again after the strip (the island stays on top of it)
        name = self.app.screens()[0].name()
        self.overlay.fullscreen.report(name, True)
        self.assertTrue(wait_for(self.app, lambda: window.property("marginTop") == 0), "the island did not move to the top edge")
        self.assertFalse(window.property("flushTop"), "no panel above: the body bleeds over the top edge again")
        self.assertTrue(self.top_edge().property("gapped"), "the glow strip has a gap under the island at the top edge")
        self.overlay.fullscreen.report(name, False)
        self.assertTrue(wait_for(self.app, lambda: window.property("marginTop") == 32), "the island did not move back under the panel")
        self.assertTrue(window.property("flushTop"))
        self.assertFalse(self.top_edge().property("gapped"), "the strip is whole again under the panel")

    def test_a_margin_change_alone_renders_a_frame(self) -> None:
        # Regression: a layer-shell margin applies on the next surface commit, and Qt commits only when it renders.
        # A margin change with no other change rendered nothing, so the island stopped a few px into its move.
        self.use_top(32)
        window = self.start_island({"kind": "status", "state": "thinking"}, {"kind": "step", "text": "Open Dolphin"})
        pump(self.app, 0.3)
        frames = []
        window.frameSwapped.connect(lambda: frames.append(1))
        pump(self.app, 0.3)
        frames.clear()
        window.setProperty("marginTop", 7)
        self.assertTrue(wait_for(self.app, lambda: bool(frames), 1.0), "no frame after a margin change")
        frames.clear()
        window.setProperty("marginLeft", window.property("marginLeft") + 1)
        self.assertTrue(wait_for(self.app, lambda: bool(frames), 1.0), "no frame after a margin change")

    def test_the_move_to_the_top_edge_is_eased(self) -> None:
        self.addCleanup(self.overlay.fullscreen.report, "", False)
        self.use_top(32)
        window = self.start_island({"kind": "status", "state": "thinking"}, {"kind": "step", "text": "Open Dolphin"})
        self.overlay.fullscreen.report(self.app.screens()[0].name(), True)
        seen = []
        end = time.monotonic() + 3.0
        while time.monotonic() < end and window.property("marginTop") != 0:
            pump(self.app, 0.01)
            seen.append(window.property("marginTop"))
        self.assertEqual(seen[-1], 0)
        self.assertTrue(any(0 < value < 32 for value in seen), f"the island jumped: {seen}")

    def test_a_fixed_offset_stays_put_for_a_full_screen_window(self) -> None:
        self.addCleanup(self.overlay.fullscreen.report, "", False)
        previous = self.overlay.top
        self.overlay.top = ov.TopOffset(lambda: 48, moves=False)
        self.addCleanup(setattr, self.overlay, "top", previous)
        window = self.start_island({"kind": "status", "state": "thinking"}, {"kind": "step", "text": "Open Dolphin"})
        self.overlay.fullscreen.report(self.app.screens()[0].name(), True)
        pump(self.app, 0.3)
        self.overlay.render()
        self.assertEqual(window.property("marginTop"), 48, "KDE_AGENT_ISLAND_TOP is fixed: it wins")

    def test_a_new_edge_strip_is_made_before_the_island_so_the_island_stays_on_top(self) -> None:
        self.use_top(0)
        window = self.start_island({"kind": "status", "state": "thinking"}, {"kind": "step", "text": "Open Dolphin"})
        self.assertIsNone(self.top_edge(), "no halo before the pointer acts")
        self.indicator({"agent": "Claude", "tool": "click", "x": 400, "y": 300, "space": [800, 600]})
        self.assertTrue(wait_for(self.app, lambda: self.top_edge() is not None))
        self.overlay.render()
        self.assertIsNot(self.island_window(), window, "the island is made again after the strips")
        again = self.island_window()
        self.overlay.render()
        self.assertIs(self.island_window(), again, "a frame with no new strip keeps the island")

    def island_window(self):
        for key, window in self.overlay.surfaces.live.items():
            if key[0] == "island":
                return window
        return None

    def qml_item(self, window, name: str):
        from PySide6.QtCore import QObject

        return window.findChild(QObject, name)

    def start_island(self, *messages) -> object:
        """An island with `messages` applied, shown. Returns its window; the hover is reset (the offscreen pointer)."""
        self.settle()
        for message in messages:
            self.pill(message)
        self.assertTrue(wait_for(self.app, lambda: self.island_window() is not None))
        window = self.island_window()
        self.assertTrue(wait_for(self.app, lambda: self.overlay.island.presence >= 1.0, 3.0), "the island did not fade in")
        self.settle_hover()
        return window

    def settle_hover(self) -> None:
        """Reset the hover (the offscreen pointer may rest over the island) and wait until the shape has settled.

        The hover opens the ask field (test_ask_qt.py covers it), so the field is closed here as well.
        """
        self.overlay.island_hover(False)
        self.overlay.ask = ov.AskPanel(self.overlay.clock)
        for _ in range(200):
            self.overlay.render()
            pump(self.app, 0.02)
            if not self.overlay.island.busy(self.overlay.clock()):
                break

    def sample_opacity(self, body, seconds: float) -> list[tuple[float, float]]:
        window = self.island_window()
        samples = []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.overlay.render()
            pump(self.app, 0.05)
            samples.append((body.property("opacity"), window.property("presence")))
        return samples

    def island_body(self, window):
        return self.qml_item(window, "islandBody")

    def test_a_steady_island_keeps_its_opacity_for_five_seconds(self) -> None:
        # Regression: the opacity used to oscillate (1 -> 0.5 -> 1 ...) while the pill was shown.
        window = self.start_island(
            {"kind": "status", "state": "thinking", "source": "extension"},
            {"kind": "step", "text": "Open Dolphin"},
        )
        body = self.island_body(window)
        samples = self.sample_opacity(body, 5.0)
        self.assertGreater(len(samples), 60)
        self.assertEqual({round(opacity, 9) for opacity, _ in samples}, {1.0})
        self.assertEqual({presence for _, presence in samples}, {1.0})

    def test_the_island_is_hidden_before_any_question_and_after_clear(self) -> None:
        self.settle()
        self.overlay.render()
        self.assertIsNone(self.island_window(), "nothing is shown before the first question")
        self.pill({"kind": "status", "state": "thinking"})
        self.assertTrue(wait_for(self.app, lambda: self.island_window() is not None))
        self.pill({"kind": "clear"})
        self.assertTrue(wait_for(self.app, lambda: self.overlay.island.presence <= 0.001, 3.0), "clear fades the island out")
        self.overlay.render()
        self.assertIsNone(self.island_window())

    def test_the_island_is_flush_with_the_top_and_its_input_region_is_its_outline(self) -> None:
        window = self.start_island({"kind": "status", "state": "thinking"}, {"kind": "step", "text": "Open Dolphin"})
        self.assertEqual(window.property("marginTop"), 0)
        key = next(k for k in self.overlay.surfaces.live if k[0] == "island")
        xs = [x for x, _y in self.overlay._masks[key]]
        ys = [y for _x, y in self.overlay._masks[key]]
        self.assertEqual(min(ys), 0, "the top edge is the screen's top edge")
        self.assertAlmostEqual(max(xs) - min(xs), 640, delta=1, msg="the line is 640 px wide")
        self.assertAlmostEqual(max(ys), 36, delta=1, msg="the line is 36 px high")

    def test_the_answer_shows_in_the_island_and_its_close_mark_ends_it(self) -> None:
        window = self.start_island(
            {"kind": "status", "state": "thinking"},
            {"kind": "ask", "state": "answer", "text": "What is 2+2?"},
            {"kind": "text", "text": "Four."},
        )
        self.assertEqual(window.property("mode"), "line", "thinking text and the streaming answer are not shown")
        self.pill({"kind": "status", "state": "done"})
        self.assertTrue(wait_for(self.app, lambda: window.property("mode") == "answer", 2.0))
        self.assertEqual(window.property("answer"), "Four.")
        self.assertEqual(window.property("headline"), "What is 2+2?")
        self.assertTrue(window.property("closable"))
        self.overlay.bridge.qobject.islandClose()
        self.overlay.render()
        self.assertTrue(wait_for(self.app, lambda: window.property("mode") == "idle", 2.0))
        self.assertEqual(window.property("headline"), "What is 2+2?", "the idle line keeps the title")

    def test_the_counter_and_the_remark_reach_the_island_window(self) -> None:
        window = self.start_island(
            {"kind": "status", "state": "acting"},
            {"kind": "step", "text": "Open Dolphin", "tool": True},
            {"kind": "remark", "text": "The stream failed, I try again."},
        )
        self.assertEqual(window.property("remark"), "The stream failed, I try again.")
        self.assertTrue(wait_for(self.app, lambda: window.property("counter").startswith("Step 1 \u00b7 "), 2.0))
        counter = self.qml_item(window, "islandCounter")
        headline = self.qml_item(window, "islandHeadline")
        remark = self.qml_item(window, "islandRemark")
        self.assertTrue(counter.property("visible"))
        self.assertTrue(remark.property("visible"))
        self.assertLessEqual(headline.property("x") + headline.property("width"), counter.property("x"), "the label is cut before the counter")
        self.assertLessEqual(counter.property("x") + counter.property("width"), 640 - 16 + 0.5, "the counter sits inside the line, at its right")
        self.assertTrue(wait_for(self.app, lambda: abs(window.property("shapeH") - 60) < 1, 2.0), "the line grows by one line for the remark")

    def test_the_counter_reaches_the_window_once_a_second(self) -> None:
        window = self.start_island({"kind": "status", "state": "thinking"})
        self.assertTrue(wait_for(self.app, lambda: window.property("counter") == "1 s", 3.0), "the frame loop shows each new second")

    def test_the_remark_is_not_shown_in_the_answer(self) -> None:
        window = self.start_island(
            {"kind": "status", "state": "thinking"},
            {"kind": "remark", "text": "Trying again."},
            {"kind": "text", "text": "Four."},
            {"kind": "status", "state": "done"},
        )
        self.assertTrue(wait_for(self.app, lambda: window.property("mode") == "answer", 2.0))
        self.assertEqual(window.property("remark"), "")
        self.assertFalse(self.qml_item(window, "islandCounter").property("visible"), "the answer has no counter")

    def test_hover_shows_the_remark_above_the_last_steps(self) -> None:
        window = self.start_island(
            {"kind": "status", "state": "acting"},
            {"kind": "step", "text": "one", "tool": True},
            {"kind": "remark", "text": "Trying again."},
        )
        steps = self.qml_item(window, "islandSteps")
        self.assertEqual(steps.property("y"), 36 + 24, "the steps start under the remark line, which shows before any hover")
        self.overlay.bridge.qobject.islandHover(True)
        self.overlay.render()
        self.assertTrue(wait_for(self.app, lambda: window.property("expanded") is True, 2.0))
        self.assertTrue(wait_for(self.app, lambda: abs(window.property("shapeH") - (36 + 24 + 4 * 24 + 10)) < 1, 2.0))
        self.assertEqual(steps.property("y"), 36 + 24, "the steps start under the remark")
        self.assertEqual(self.qml_item(window, "islandRemark").property("visible"), True)

    def test_a_follow_up_shows_its_line_under_the_answer_until_the_take_ends(self) -> None:
        window = self.start_island(
            {"kind": "status", "state": "thinking"},
            {"kind": "text", "text": "Four."},
            {"kind": "status", "state": "done"},
        )
        self.assertTrue(wait_for(self.app, lambda: window.property("mode") == "answer", 2.0))
        self.assertIs(window.property("followup"), False)
        self.pill({"kind": "status", "state": "listening", "followup": True})
        self.assertTrue(wait_for(self.app, lambda: window.property("followup") is True, 2.0))
        line = self.qml_item(window, "islandFollowLine")
        self.assertIsNotNone(line)
        self.assertTrue(wait_for(self.app, lambda: line.property("visible") is True, 2.0))
        self.assertEqual(window.property("mode"), "answer", "the answer stays; the big listening line does not come")
        self.assertEqual(window.property("answer"), "Four.")
        self.pill({"kind": "status", "state": "idle"})
        self.assertTrue(wait_for(self.app, lambda: line.property("visible") is False, 2.0), "a quiet end: the line goes")
        self.assertEqual(window.property("mode"), "answer", "the answer keeps the rest of its hold")

    def test_the_island_hides_after_a_quiet_time_and_an_open_field_holds_it(self) -> None:
        self.start_island(
            {"kind": "status", "state": "thinking"},
            {"kind": "text", "text": "Four."},
            {"kind": "status", "state": "done"},
        )
        self.overlay.island.hide_after = 0.6  # the real setting is 60 s; the timer is the same
        self.pill({"kind": "ask", "state": "open"})
        self.assertTrue(wait_for(self.app, lambda: self.overlay.ask.visible, 2.0))
        pump(self.app, 1.5)
        self.assertFalse(self.overlay.island.hidden, "an open ask field keeps the island")
        self.assertIsNotNone(self.island_window())
        self.pill({"kind": "ask", "state": "close"})
        self.assertTrue(wait_for(self.app, lambda: self.overlay.island.hidden, 3.0), "the island hides after the quiet time")
        self.assertTrue(wait_for(self.app, lambda: self.island_window() is None, 3.0), "its window goes with the fade")

    def test_a_hidden_island_does_not_open_the_ask_field_on_hover(self) -> None:
        self.start_island(
            {"kind": "status", "state": "thinking"},
            {"kind": "text", "text": "Four."},
            {"kind": "status", "state": "done"},
        )
        self.pill({"kind": "clear"})
        self.assertTrue(wait_for(self.app, lambda: self.overlay.island.presence <= 0.001, 3.0))
        self.overlay.island_hover(True)
        self.overlay.render()
        self.assertFalse(self.overlay.ask.visible, "the pointer alone does not open the field on a hidden island")
        self.overlay.island_hover(False)

    def test_hover_on_the_idle_line_shows_the_last_answer_again(self) -> None:
        window = self.start_island(
            {"kind": "status", "state": "thinking"},
            {"kind": "text", "text": "Four."},
            {"kind": "status", "state": "done"},
        )
        self.overlay.bridge.qobject.islandClose()
        self.overlay.render()
        self.assertTrue(wait_for(self.app, lambda: window.property("mode") == "idle", 2.0))
        self.overlay.bridge.qobject.islandHover(True)
        self.overlay.render()
        self.assertTrue(wait_for(self.app, lambda: window.property("mode") == "answer", 2.0))
        self.assertEqual(window.property("answer"), "Four.")

    def test_hover_expands_the_line_and_shows_the_buttons_while_the_agent_works(self) -> None:
        window = self.start_island(
            {"kind": "status", "state": "acting"},
            {"kind": "step", "text": "one"},
            {"kind": "step", "text": "two"},
        )
        self.overlay.bridge.qobject.islandHover(True)
        self.overlay.render()
        self.assertTrue(wait_for(self.app, lambda: window.property("expanded") is True, 2.0))
        self.assertEqual(list(window.property("rows")), ["one", "two"])
        toggle = self.qml_item(window, "islandToggle")
        self.assertIsNotNone(toggle)
        self.assertTrue(wait_for(self.app, lambda: toggle.parent().property("visible") is True, 2.0))
        self.assertTrue(wait_for(self.app, lambda: abs(window.property("shapeH") - (36 + 4 * 24 + 10)) < 1, 2.0), "the list grows")

    def test_the_play_pause_and_stop_buttons_send_their_events(self) -> None:
        from PySide6.QtCore import QObject

        window = self.start_island({"kind": "status", "state": "acting"}, {"kind": "step", "text": "one"})
        self.settle_listener = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        if os.path.exists(self.events_path):
            os.unlink(self.events_path)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        listener.bind(self.events_path)
        listener.settimeout(2.0)
        try:
            self.overlay.bridge.qobject.islandHover(True)
            self.overlay.render()
            pump(self.app, 0.3)
            self.overlay.bridge.qobject.islandToggle()
            data, _ = listener.recvfrom(256)
            self.assertEqual(json.loads(data), {"event": "pause"})
            self.overlay.render()
            self.assertTrue(wait_for(self.app, lambda: window.property("paused") is True, 2.0), "the icon shows play")
            self.overlay.bridge.qobject.islandToggle()
            data, _ = listener.recvfrom(256)
            self.assertEqual(json.loads(data), {"event": "resume"})
            self.overlay.bridge.qobject.islandStop()
            data, _ = listener.recvfrom(256)
            self.assertEqual(json.loads(data), {"event": "stop"})
        finally:
            self.settle_listener.close()
            listener.close()
            os.unlink(self.events_path)

    def test_the_blur_is_set_with_the_outline_and_again_when_the_shape_changes(self) -> None:
        from blur import BlurBehind

        calls = []

        class Recording(BlurBehind):
            def apply(self, window, region):
                calls.append((window, region))
                return True

        original = self.overlay.blur
        self.settle()
        self.overlay.blur = Recording(lambda message: None, session_ok=lambda: True, load=lambda path: _FakeLibrary())
        self.overlay.blur.available = True
        self.overlay.blur.checked = True
        self.overlay._regions.clear()
        try:
            window = self.start_island({"kind": "status", "state": "acting"}, {"kind": "step", "text": "one"})
            self.assertGreaterEqual(len(calls), 1, "blur set when the island appears")
            before = len(calls)
            self.overlay.bridge.qobject.islandHover(True)
            self.overlay.render()
            self.assertTrue(wait_for(self.app, lambda: self.overlay.island.busy(self.overlay.clock()) is False, 2.0))
            self.overlay.render()
            self.assertGreater(len(calls), before, "re-applied on the shape change")
            self.assertTrue(window.property("blurred"))
        finally:
            self.overlay.blur = original
            self.overlay._regions.clear()

    def test_without_blur_the_island_uses_the_solid_fill(self) -> None:
        window = self.start_island({"kind": "status", "state": "acting"}, {"kind": "step", "text": "one"})
        self.assertFalse(window.property("blurred"), "offscreen is not a KWin session: the solid fill")

    def test_the_pill_button_states_are_not_used_any_more(self) -> None:
        # The island's buttons are plain areas (no hover colour loop): the window has no Pill and no PillButton.
        self.settle()
        self.assertNotIn("Pill.qml", [c for c in self.overlay.components])

    def test_the_cursor_arrow_is_loaded_from_the_sprite_provider(self) -> None:
        self.settle()
        self.indicator({"agent": "Claude", "tool": "click", "x": 300, "y": 200, "space": [800, 600]})
        self.assertTrue(wait_for(self.app, lambda: any(key[0] == "cursor" for key in self.overlay.surfaces.live)))
        window = next(w for key, w in self.overlay.surfaces.live.items() if key[0] == "cursor")
        arrow = self.qml_item(window, "arrow")
        self.assertIsNotNone(arrow)
        self.assertTrue(wait_for(self.app, lambda: arrow.property("progress") == 1.0, 3.0), "the sprite did not load")
        self.assertEqual(arrow.property("source").toString(), "image://sprite/e08a67")
        self.assertEqual(int(arrow.property("width")), 112)

    def test_z_a_compositor_without_layer_shell_ends_the_overlay(self) -> None:
        try:
            ov._message_handler(None, None, "Failed to initialize layer-shell integration, possibly because compositor does not support the layer-shell protocol")
            self.assertIsNotNone(ov._FATAL["reason"])
            self.overlay.render()
            self.assertEqual(self.overlay.surfaces.count(), 0)
        finally:
            ov._FATAL["reason"] = None


class ConfigWatchTests(unittest.TestCase):
    """The Plasma files are watched. KConfig writes a file by replacing it, so the watch must be taken again."""

    APPLETS = "[Containments][69]\nlocation=3\nplugin=org.kde.panel\n"
    VIEWS = "[PlasmaViews][Panel 69][Defaults]\nthickness={}\n"

    def setUp(self) -> None:
        from PySide6.QtGui import QGuiApplication

        self.app = QGuiApplication.instance() or QGuiApplication([ov.BIN])
        self.config = tempfile.mkdtemp(prefix="gc-config-")
        self.addCleanup(shutil.rmtree, self.config, True)

    def replace(self, name: str, text: str) -> None:
        """Write the way KConfig does: a new file, renamed over the old one."""
        path = os.path.join(self.config, name)
        with open(path + ".tmp", "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(path + ".tmp", path)

    def test_a_replaced_thickness_file_is_seen_at_once_and_the_watch_is_taken_again(self) -> None:
        self.replace(APPLETS_FILE, self.APPLETS)
        self.replace(VIEWS_FILE, self.VIEWS.format(32))
        top = TopOffset(lambda: top_panel_thickness(self.config))
        self.assertEqual(top.refresh(0.0), 32)
        changes = []

        def changed() -> None:
            changes.append(1)
            top.invalidate()

        watch = ConfigWatch(self.config, changed)
        self.addCleanup(setattr, watch, "watcher", None)
        self.replace(VIEWS_FILE, self.VIEWS.format(40))
        self.assertTrue(wait_for(self.app, lambda: changes, 3.0), "the replaced file was not seen")
        self.assertEqual(top.refresh(1.0), 32, "read at once: the move starts")
        self.assertEqual(top.refresh(1.0 + MOVE_S + 0.01), 40)

        self.replace(VIEWS_FILE, self.VIEWS.format(48))
        self.assertTrue(wait_for(self.app, lambda: len(changes) == 2, 3.0), "the second replacement was not seen")
        self.assertEqual(top.refresh(10.0), 40)
        self.assertEqual(top.refresh(10.0 + MOVE_S + 0.01), 48)

    def test_a_missing_folder_of_config_is_not_an_error(self) -> None:
        empty = tempfile.mkdtemp(prefix="gc-config-empty-")
        self.addCleanup(shutil.rmtree, empty, True)
        watch = ConfigWatch(empty, lambda: None)
        self.addCleanup(setattr, watch, "watcher", None)
        self.assertEqual(watch.watcher.files(), [])


if __name__ == "__main__":
    unittest.main()
