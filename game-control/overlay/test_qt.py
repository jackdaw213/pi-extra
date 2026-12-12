"""Tests of the overlay running in this process on the offscreen Qt platform.

This module is the only one that creates a QGuiApplication (Qt allows one per process). The
environment is set before anything imports Qt: offscreen platform, no Wayland, and temporary
runtime and pill directories, so a live overlay on this desktop is never touched.

Run with the rest of the suite from game-control/:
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
os.environ["GAME_CONTROL_OVERLAY_OFFSCREEN"] = "1"
os.environ["XDG_RUNTIME_DIR"] = _RUNTIME
os.environ["GAME_CONTROL_PILL_DIR"] = _PILLS
os.environ.pop("WAYLAND_DISPLAY", None)

import overlay as ov  # noqa: E402
from protocol import CAPTURE_REPLY_EMPTY, CAPTURE_REPLY_SHOWN  # noqa: E402
from scene import PILL_STREAM_LIMIT  # noqa: E402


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
        cls.client.bind("\0gc-overlay-test-client")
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
        """Start from an idle overlay: fresh indicator and pill, no windows, no recent removal."""
        clock = self.overlay.clock
        self.overlay.indicator = ov.Indicator(clock)
        self.overlay.pill = ov.Pill(clock)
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

    def test_the_pill_shows_the_stream_and_clicks_reach_the_extension(self) -> None:
        self.settle()
        if os.path.exists(self.events_path):
            os.unlink(self.events_path)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        listener.bind(self.events_path)
        listener.settimeout(2.0)
        try:
            self.pill({"kind": "status", "state": "thinking", "source": "extension"})
            self.pill({"kind": "thinking", "text": "Looking at the dialog."})
            self.pill({"kind": "step", "text": "desktop_script: click Save"})
            self.assertTrue(wait_for(self.app, lambda: any(key[0] == "pill" for key in self.overlay.surfaces.live)))
            self.assertEqual(self.overlay.pill.stream, "Looking at the dialog.")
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

    def test_a_second_overlay_cannot_take_the_lock(self) -> None:
        self.assertIsNone(ov._take_instance_lock(_RUNTIME))

    def test_pill_text_is_capped_in_the_model(self) -> None:
        self.pill({"kind": "text", "text": "w" * 5000})
        pump(self.app, 0.05)
        self.assertLessEqual(len(self.overlay.pill.stream), PILL_STREAM_LIMIT)

    def pill_window(self):
        for key, window in self.overlay.surfaces.live.items():
            if key[0] == "pill":
                return window
        return None

    def qml_item(self, window, name: str):
        from PySide6.QtCore import QObject

        return window.findChild(QObject, name)

    def start_pill(self, state: str) -> object:
        """A steady pill in `state`, faded in. Returns its body item."""
        self.settle()
        self.pill({"kind": "status", "state": state, "source": "extension"})
        self.pill({"kind": "thinking", "text": "Looking at the dialog."})
        self.pill({"kind": "step", "text": "desktop_script: click Save"})
        self.assertTrue(wait_for(self.app, lambda: self.pill_window() is not None))
        body = self.qml_item(self.pill_window(), "pillBody")
        self.assertIsNotNone(body)
        self.assertTrue(wait_for(self.app, lambda: body.property("opacity") == 1.0, 3.0), "the pill did not fade in")
        return body

    def sample_opacity(self, body, seconds: float) -> list[tuple[float, float]]:
        window = self.pill_window()
        samples = []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            pump(self.app, 0.05)
            samples.append((body.property("opacity"), window.property("presence")))
        return samples

    def test_a_steady_pill_keeps_its_opacity_for_five_seconds(self) -> None:
        # Regression: the pill's opacity used to oscillate (1 -> 0.5 -> 1 ...) while it was shown.
        body = self.start_pill("thinking")
        samples = self.sample_opacity(body, 5.0)
        self.assertGreater(len(samples), 60)
        self.assertEqual({round(opacity, 9) for opacity, _ in samples}, {1.0})
        self.assertEqual({presence for _, presence in samples}, {1.0})

    def test_an_idle_pill_stays_steady_until_it_hides(self) -> None:
        body = self.start_pill("idle")
        samples = self.sample_opacity(body, 5.0)
        self.assertEqual({round(opacity, 9) for opacity, _ in samples}, {1.0})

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

    def test_a_pill_button_lights_up_under_the_pointer(self) -> None:
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtTest import QTest

        self.start_pill("thinking")
        window = self.pill_window()

        def buttons(item, found):
            for child in item.childItems():
                if child.property("label") in ("Pause", "Stop"):
                    found[child.property("label")] = child
                buttons(child, found)
            return found

        found = buttons(window.contentItem(), {})
        self.assertEqual(set(found), {"Pause", "Stop"})
        stop = found["Stop"]
        rest = stop.property("color").alphaF()
        centre = stop.mapToScene(QPointF(stop.width() / 2, stop.height() / 2))
        QTest.mouseMove(window, QPoint(int(centre.x()), int(centre.y())))
        self.assertTrue(wait_for(self.app, lambda: stop.property("color").alphaF() > rest + 0.02, 2.0), "no hover state")
        QTest.mouseMove(window, QPoint(0, 0))
        self.assertTrue(wait_for(self.app, lambda: abs(stop.property("color").alphaF() - rest) < 0.01, 2.0), "the hover state did not clear")

    def test_z_a_compositor_without_layer_shell_ends_the_overlay(self) -> None:
        try:
            ov._message_handler(None, None, "Failed to initialize layer-shell integration, possibly because compositor does not support the layer-shell protocol")
            self.assertIsNotNone(ov._FATAL["reason"])
            self.overlay.render()
            self.assertEqual(self.overlay.surfaces.count(), 0)
        finally:
            ov._FATAL["reason"] = None


if __name__ == "__main__":
    unittest.main()
