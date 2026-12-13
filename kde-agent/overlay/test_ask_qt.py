"""The ask field in the overlay, on the offscreen Qt platform: its window, its props, the bridge calls.

It runs in this process next to test_qt.py: it reuses the one QGuiApplication (Qt allows one per
process) and its own temporary runtime and pill directories. No live overlay is touched. The field
is the only ask window: the answer is shown by the island.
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
os.environ["KDE_AGENT_OVERLAY_OFFSCREEN"] = "1"
# The island sits under the top panel of the real session. The tests use flush top (0 px); test_panel.py covers the panel.
os.environ["KDE_AGENT_ISLAND_TOP"] = "0"
os.environ.pop("WAYLAND_DISPLAY", None)

import overlay as ov  # noqa: E402
from ask import HOVER_LEAVE_S, ISLAND  # noqa: E402
from scene import ISLAND_GAP  # noqa: E402

QML_ASK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qml", "AskPanel.qml")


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
        self.overlay.island = ov.Island(measure=ov.make_measure())
        self.overlay.surfaces.clear()
        self.overlay.island_hover(False)  # the pointer is not on the island (the offscreen pointer may rest there)
        self.overlay.island.set_hover(False, self.overlay.clock())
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

    def test_the_field_appears_under_the_island_with_the_keyboard(self):
        self.send_pill({"kind": "ask", "state": "open"})
        self.assertEqual(len(self.ask_keys()), 1)
        window = self.ask_window()
        self.assertIsNotNone(window)
        self.assertTrue(window.property("editing"))
        # No island yet: the field sits just under the screen's top edge.
        self.assertEqual(window.property("marginTop"), round(ISLAND_GAP))

    def test_the_field_is_under_the_island_when_the_island_shows(self):
        self.send_pill({"kind": "status", "state": "thinking"})
        self.send_pill({"kind": "step", "text": "Open Dolphin"})
        # The offscreen pointer may rest over the island: the hover handler then reports it. Not this test's concern.
        self.overlay.island_hover(False)
        self.send_pill({"kind": "ask", "state": "open"})
        island = self.overlay.surfaces.live[("island", self.overlay.app.screens()[0].name())]
        self.assertEqual(island.property("headline"), "Open Dolphin")
        for _ in range(100):  # the island shrinks back from the hover: wait until its shape settles
            self.overlay.render()
            pump(self.app, 0.02)
            if not self.overlay.island.busy(self.overlay.clock()):
                break
        self.assertEqual(
            self.ask_window().property("marginTop"),
            round(self.overlay.island.frame(self.overlay.clock()).shape_h + ISLAND_GAP),
        )

    def test_enter_sends_the_question_and_releases_the_field(self):
        self.send_pill({"kind": "ask", "state": "open"})
        self.overlay.bridge.qobject.askSubmit("2+2")
        pump(self.app, 0.05)
        self.overlay.render()
        self.assertEqual(self.received_event(), {"event": "ask", "text": "2+2"})
        self.assertEqual(self.ask_keys(), [], "the field closes; the island shows the answer")

    def test_typing_in_the_field_restarts_the_idle_timer(self):
        self.send_pill({"kind": "ask", "state": "open"})
        before = self.overlay.ask.touched
        time.sleep(0.01)
        self.overlay.bridge.qobject.askTouch()
        self.assertGreater(self.overlay.ask.touched, before)
        self.assertTrue(self.overlay.ask.editing)

    def test_esc_hides_the_field_and_tells_the_agent(self):
        self.send_pill({"kind": "ask", "state": "open"})
        self.overlay.bridge.qobject.askHide()
        pump(self.app, 0.05)
        self.overlay.render()
        self.assertEqual(self.received_event(), {"event": "ask_hide"})
        self.assertEqual(self.ask_keys(), [])

    def test_the_field_takes_no_answer_text(self):
        self.send_pill({"kind": "ask", "state": "answer", "text": "What is 2+2?"})
        self.assertEqual(self.ask_keys(), [], "an answer closes the field, it is never shown here")
        self.send_pill({"kind": "text", "text": "Four."})
        self.assertEqual(self.ask_keys(), [])

    def test_the_answer_state_takes_no_keyboard(self):
        self.send_pill({"kind": "ask", "state": "open"})
        self.send_pill({"kind": "ask", "state": "answer", "text": "q"})
        self.assertEqual(self.ask_keys(), [])

    def test_the_panel_closes_when_the_daemon_says_so(self):
        self.send_pill({"kind": "ask", "state": "open"})
        self.send_pill({"kind": "ask", "state": "close"})
        self.assertEqual(self.ask_keys(), [])

    # -- the pointer: a hover shows the steps only, a click on the island opens the field -------

    def show_island(self) -> None:
        """An island that is not working (the answer is done)."""
        self.send_pill({"kind": "status", "state": "done"})
        self.assertIsNotNone(self.overlay.surfaces.live.get(("island", self.overlay.app.screens()[0].name())))

    def hover_island(self) -> None:
        self.overlay.island_hover(True)
        pump(self.app, 0.05)
        self.overlay.render()
        pump(self.app, 0.05)

    def click_island(self) -> None:
        self.overlay.bridge.qobject.islandClick()
        pump(self.app, 0.05)
        self.overlay.render()
        pump(self.app, 0.05)

    def wait_past_grace(self) -> None:
        pump(self.app, HOVER_LEAVE_S + 0.1)
        self.overlay.render()
        pump(self.app, 0.05)

    def test_hovering_the_island_does_not_open_the_field(self):
        self.show_island()
        self.hover_island()
        self.assertEqual(self.ask_keys(), [], "a hover only shows what the agent did")
        self.assertTrue(self.overlay.island.hovered)

    def test_a_click_on_the_island_opens_the_field_with_the_keyboard(self):
        self.show_island()
        self.hover_island()
        self.click_island()
        window = self.ask_window()
        self.assertIsNotNone(window, "a click on the island opens the field")
        self.assertTrue(window.property("editing"), "Enter and Esc work at once")

    def test_a_click_tells_the_daemon_the_field_opened(self):
        self.show_island()
        self.hover_island()
        self.click_island()
        self.assertEqual(self.received_event(), {"event": "ask_open"}, "the daemon takes the screenshot at the click")
        self.hover_island()
        self.click_island()
        self.overlay.render()
        pump(self.app, 0.05)
        self.listener.setblocking(False)
        with self.assertRaises(BlockingIOError):
            self.listener.recv(4096)  # a click on the open field sends nothing new
        self.listener.setblocking(True)
        self.listener.settimeout(2.0)

    def test_a_click_opens_the_field_while_the_agent_works(self):
        self.send_pill({"kind": "status", "state": "thinking"})
        self.hover_island()
        self.click_island()
        self.assertEqual(len(self.ask_keys()), 1)

    def test_the_island_stays_open_over_a_field_it_opened(self):
        self.show_island()
        self.hover_island()
        self.click_island()
        self.overlay.island_hover(False)
        self.overlay.ask_hover(True)
        self.wait_past_grace()
        self.assertEqual(len(self.ask_keys()), 1)
        self.assertTrue(self.overlay.island.hovered, "the island does not collapse under the field")

    def test_a_destroyed_island_window_does_not_keep_the_pointer_on_it(self):
        # The island's window goes (a capture, a relayout) with the pointer on it: no leave event will come,
        # so the next frame forgets the pointer. The event loop is not run here: the offscreen pointer
        # may rest over the new window, and its hover would be reported then.
        self.show_island()
        self.hover_island()
        self.assertTrue(self.overlay._island_pointer)
        self.overlay.surfaces.clear()
        self.overlay.render()
        self.assertFalse(self.overlay._island_pointer)
        self.assertFalse(self.overlay.ask.hovered[ISLAND])

    def test_the_field_stays_after_the_pointer_leaves_both(self):
        self.show_island()
        self.hover_island()
        self.click_island()
        self.overlay.island_hover(False)
        self.overlay.ask_hover(False)
        self.wait_past_grace()
        self.assertEqual(len(self.ask_keys()), 1, "a field with the keyboard waits for Enter, Esc or the idle time")

    def test_enter_sends_the_question(self):
        self.show_island()
        self.click_island()
        self.assertEqual(self.received_event(), {"event": "ask_open"})
        self.overlay.bridge.qobject.askSubmit("2+2")
        pump(self.app, 0.05)
        self.overlay.render()
        self.assertEqual(self.received_event(), {"event": "ask", "text": "2+2"})
        self.assertEqual(self.ask_keys(), [])

    def test_esc_hides_the_field_and_releases_the_island(self):
        self.show_island()
        self.click_island()
        self.assertEqual(self.received_event(), {"event": "ask_open"})
        self.overlay.bridge.qobject.askHide()
        pump(self.app, 0.05)
        self.overlay.render()
        self.assertEqual(self.received_event(), {"event": "ask_hide"})
        self.assertEqual(self.ask_keys(), [])
        self.assertFalse(self.overlay.ask.from_island, "the field no longer holds the island open")

    def test_the_keyboard_is_taken_only_while_editing(self):
        """A game keeps the keyboard: the field asks for it only when it is open with the keyboard (editing).
        The QML maps every other state to OnDemand, never to Exclusive."""
        with open(QML_ASK, encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn(
            "LayerShell.Window.keyboardInteractivity: win.editing\n"
            "        ? LayerShell.Window.KeyboardInteractivityExclusive\n"
            "        : LayerShell.Window.KeyboardInteractivityOnDemand",
            source,
        )
        self.assertNotIn("KeyboardInteractivityNone", source)

    def test_the_field_has_the_panel_size_and_its_outline_is_the_region(self):
        self.send_pill({"kind": "ask", "state": "open"})
        window = self.ask_window()
        self.assertEqual(window.property("width"), ov.ASK_PANEL_W)
        self.assertEqual(window.property("height"), ov.ASK_PANEL_H)
        key = ("ask", self.overlay.app.screens()[0].name())
        self.assertIn(key, self.overlay._masks)
        xs = [x for x, _y in self.overlay._masks[key]]
        self.assertEqual((min(xs), max(xs)), (0, ov.ASK_PANEL_W))


if __name__ == "__main__":
    unittest.main()
