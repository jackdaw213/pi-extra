"""The ask panel in the overlay, on the offscreen Qt platform: its window, its props, the bridge calls.

It runs in this process next to test_qt.py: it reuses the one QGuiApplication (Qt allows one per
process) and its own temporary runtime and pill directories. No live overlay is touched.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import tempfile
import time
import unittest

_RUNTIME = tempfile.mkdtemp(prefix="gc-ask-rt-")
_PILLS = tempfile.mkdtemp(prefix="gc-ask-pills-")
os.chmod(_RUNTIME, 0o700)
os.chmod(_PILLS, 0o700)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["GAME_CONTROL_OVERLAY_OFFSCREEN"] = "1"
os.environ.pop("WAYLAND_DISPLAY", None)

import overlay as ov  # noqa: E402
from scene import PILL_CONTENT, PILL_SHADOW, PILL_TOP  # noqa: E402


def pump(app, seconds: float) -> None:
    from PySide6.QtCore import QEventLoop

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)


class AskPanelQtTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtGui import QGuiApplication

        cls.app = QGuiApplication.instance() or QGuiApplication([ov.BIN])
        cls.overlay = ov.Overlay(cls.app, _RUNTIME, None, _PILLS)
        cls.events_path = os.path.join(_PILLS, "pill-events.sock")
        cls.pill_path = os.path.join(_PILLS, "pill.sock")
        cls.listener = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        cls.listener.bind(cls.events_path)
        cls.listener.settimeout(2.0)
        cls.sender = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.listener.close()
        cls.sender.close()
        cls.overlay.close()
        shutil.rmtree(_RUNTIME, ignore_errors=True)
        shutil.rmtree(_PILLS, ignore_errors=True)

    def setUp(self) -> None:
        self.overlay.ask = ov.AskPanel(self.overlay.clock)
        self.overlay.surfaces.clear()
        pump(self.app, 0.05)
        self.listener.setblocking(False)
        while True:  # drop events from earlier tests
            try:
                self.listener.recv(4096)
            except BlockingIOError:
                break
        self.listener.setblocking(True)
        self.listener.settimeout(2.0)

    def send_pill(self, payload: dict) -> None:
        self.sender.sendto(json.dumps(payload).encode(), self.pill_path)
        pump(self.app, 0.05)
        self.overlay.render()
        pump(self.app, 0.05)

    def ask_window(self):
        return self.overlay.surfaces.live.get(("ask", self.overlay.app.screens()[0].name()))

    def ask_keys(self):
        return [key for key in self.overlay.surfaces.live if key[0] == "ask"]

    def received_event(self) -> dict:
        data, _ = self.listener.recvfrom(4096)
        return json.loads(data)

    def test_the_panel_appears_under_the_pill_with_the_field_open(self):
        self.send_pill({"kind": "ask", "state": "open"})
        self.assertEqual(len(self.ask_keys()), 1)
        window = self.ask_window()
        self.assertIsNotNone(window)
        self.assertTrue(window.property("editing"))
        self.assertEqual(window.property("marginTop"), PILL_TOP + PILL_SHADOW + PILL_CONTENT[1])

    def test_enter_sends_the_question_and_releases_the_field(self):
        self.send_pill({"kind": "ask", "state": "open"})
        self.overlay.bridge.qobject.askSubmit("2+2")
        pump(self.app, 0.05)
        self.overlay.render()
        self.assertEqual(self.received_event(), {"event": "ask", "text": "2+2"})
        window = self.ask_window()
        self.assertIsNotNone(window, "the answer stays visible after Enter")
        self.assertFalse(window.property("editing"))

    def test_typing_in_the_field_reaches_the_panel_state(self):
        self.send_pill({"kind": "ask", "state": "open"})
        before = self.overlay.ask.touched
        time.sleep(0.01)
        self.overlay.bridge.qobject.askTouch()
        self.assertGreater(self.overlay.ask.touched, before)
        self.assertTrue(self.overlay.ask.editing)

    def test_esc_hides_the_panel_and_tells_the_agent(self):
        self.send_pill({"kind": "ask", "state": "open"})
        self.overlay.bridge.qobject.askHide()
        pump(self.app, 0.05)
        self.overlay.render()
        self.assertEqual(self.received_event(), {"event": "ask_hide"})
        self.assertEqual(self.ask_keys(), [])

    def test_the_answer_and_the_question_reach_the_window(self):
        self.send_pill({"kind": "ask", "state": "answer", "text": "What is 2+2?"})
        self.send_pill({"kind": "text", "text": "Four."})
        window = self.ask_window()
        self.assertIsNotNone(window)
        self.assertEqual(window.property("question"), "What is 2+2?")
        self.assertEqual(window.property("answer"), "Four.")
        self.assertFalse(window.property("editing"))

    def test_the_answer_state_takes_no_keyboard(self):
        self.send_pill({"kind": "ask", "state": "answer", "text": "q"})
        self.assertFalse(self.ask_window().property("editing"))

    def test_the_panel_closes_when_the_daemon_says_so(self):
        self.send_pill({"kind": "ask", "state": "answer", "text": "q"})
        self.send_pill({"kind": "ask", "state": "close"})
        self.assertEqual(self.ask_keys(), [])


if __name__ == "__main__":
    unittest.main()
