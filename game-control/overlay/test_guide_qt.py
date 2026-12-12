"""The guide's windows in the overlay, on the offscreen Qt platform: the cards strip, the ask panel under
it, the picture-in-picture window, and a decode check of QtMultimedia (no audio output, no sound).

It reuses the one QGuiApplication of the process (Qt allows one) and its own temporary directories.
No live overlay is touched, nothing is played aloud: the player window keeps an empty source, and the
decode check has no audio output.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

_RUNTIME = tempfile.mkdtemp(prefix="gc-guide-rt-")
_PILLS = tempfile.mkdtemp(prefix="gc-guide-pills-")
os.chmod(_RUNTIME, 0o700)
os.chmod(_PILLS, 0o700)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["GAME_CONTROL_OVERLAY_OFFSCREEN"] = "1"
os.environ["XDG_RUNTIME_DIR"] = _RUNTIME
os.environ["GAME_CONTROL_PILL_DIR"] = _PILLS
# The island sits under the top panel of the real session. The tests use flush top (0 px); test_panel.py covers the panel.
os.environ["GAME_CONTROL_ISLAND_TOP"] = "0"
os.environ.pop("WAYLAND_DISPLAY", None)

import overlay as ov  # noqa: E402
from scene_guide import CARD_HEIGHT, CARDS_GAP  # noqa: E402


def pump(app, seconds: float) -> None:
    from PySide6.QtCore import QEventLoop

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)


def silent_video(path: str) -> bool:
    """A 2-second test video with no audio track (ffmpeg). False when ffmpeg is missing."""
    try:
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10",
             "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", path],
            check=True, timeout=60,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


class GuideWindowsQtTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtGui import QGuiApplication

        cls.app = QGuiApplication.instance() or QGuiApplication([ov.BIN])
        cls.overlay = ov.Overlay(cls.app, _RUNTIME, None, _PILLS)
        cls.pill_path = os.path.join(_PILLS, "pill.sock")
        cls.sender = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.sender.close()
        cls.overlay.close()
        shutil.rmtree(_RUNTIME, ignore_errors=True)
        shutil.rmtree(_PILLS, ignore_errors=True)

    def setUp(self) -> None:
        self.overlay.cards = ov.Cards(self.overlay.clock)
        self.overlay.pip = ov.Pip()
        self.overlay.ask = ov.AskPanel(self.overlay.clock)
        self.overlay.island = ov.Island(measure=ov.make_measure())
        self.overlay.surfaces.clear()
        if self.overlay.pip_window is not None:  # each test starts with no player window
            self.overlay.pip_window.setVisible(False)
            self.overlay.pip_window.deleteLater()
            self.overlay.pip_window = None
        pump(self.app, 0.02)

    # A player source that cannot be reached: port 9 on this machine has no listener. No DNS, no network,
    # nothing decoded, nothing played.
    missing = "http://127.0.0.1:9/gc-guide-test.mp4"

    def send(self, payload: dict) -> None:
        self.sender.sendto(json.dumps(payload).encode(), self.pill_path)
        pump(self.app, 0.05)
        self.overlay.render()
        pump(self.app, 0.05)

    def cards_window(self):
        return self.overlay.surfaces.live.get(("cards", self.overlay.app.screens()[0].name()))

    def ask_window(self):
        return self.overlay.surfaces.live.get(("ask", self.overlay.app.screens()[0].name()))

    def items(self, n):
        return [{"n": i, "title": f"Video {i}", "channel": "chan", "duration": "1:00", "thumb": ""} for i in range(1, n + 1)]

    def test_the_cards_strip_appears_under_the_island_and_takes_no_input(self):
        self.send({"kind": "status", "state": "thinking"})
        self.send({"kind": "cards", "state": "show", "items": self.items(5)})
        window = self.cards_window()
        self.assertIsNotNone(window)
        # Under the island's bottom edge (the line is 36 px high) with the cards' gap.
        self.assertGreaterEqual(self.overlay._island_bottom, 36 - 1)
        self.assertEqual(window.property("marginTop"), round(self.overlay._island_bottom + CARDS_GAP))
        self.assertEqual(len(window.property("items")), 5)
        self.assertEqual(window.property("cardHeight"), CARD_HEIGHT)
        from PySide6.QtCore import Qt

        self.assertTrue(bool(window.flags() & Qt.WindowType.WindowTransparentForInput), "the strip is click-through")

    def test_the_strip_is_centred_under_the_pill_not_in_the_middle_of_the_screen(self):
        self.send({"kind": "cards", "state": "show", "items": self.items(3)})
        window = self.cards_window()
        screen_w = self.overlay.app.screens()[0].geometry().width()
        self.assertLess(window.property("marginTop"), self.overlay.app.screens()[0].geometry().height() // 3)
        self.assertGreater(window.property("marginLeft"), 0)
        self.assertLess(window.property("marginLeft") + window.property("width"), screen_w)

    def test_hiding_removes_the_strip(self):
        self.send({"kind": "cards", "state": "show", "items": self.items(2)})
        self.assertIsNotNone(self.cards_window())
        self.send({"kind": "cards", "state": "hide"})
        self.assertIsNone(self.cards_window())

    def test_the_ask_panel_moves_under_the_strip_when_both_are_up(self):
        self.send({"kind": "ask", "state": "open"})
        plain = self.ask_window().property("marginTop")
        self.send({"kind": "cards", "state": "show", "items": self.items(2)})
        under = self.ask_window().property("marginTop")
        self.assertEqual(under, round(self.overlay._island_bottom + CARDS_GAP) + CARD_HEIGHT + CARDS_GAP, "the field goes under the strip and its gap")
        self.assertGreater(under, plain)

    def test_the_picture_in_picture_window_is_made_on_play_and_takes_no_input(self):
        self.assertIsNone(self.overlay.pip_window)
        self.send({"kind": "pip", "state": "play", "url": self.missing, "text": "Title", "corner": "tl"})
        window = self.overlay.pip_window
        self.assertIsNotNone(window)
        self.assertEqual(window.property("corner"), "tl")
        self.assertEqual(window.property("source"), self.missing)
        from PySide6.QtCore import Qt

        self.assertTrue(bool(window.flags() & Qt.WindowType.WindowTransparentForInput))

    def test_a_capture_hides_the_picture_and_the_window_comes_back_after(self):
        from PySide6.QtCore import Qt  # noqa: F401

        self.send({"kind": "pip", "state": "play", "url": self.missing, "text": "T", "corner": "br"})
        window = self.overlay.pip_window
        self.overlay.sync_pip(self.overlay.outputs(), hidden=True)
        self.assertTrue(window.property("hidden"))
        self.overlay.sync_pip(self.overlay.outputs(), hidden=False)
        self.assertFalse(window.property("hidden"))
        self.assertIs(window, self.overlay.pip_window, "the same window: the video is not started again")

    def test_close_empties_the_source_and_the_window_stays_hidden(self):
        self.send({"kind": "pip", "state": "play", "url": self.missing, "text": "T", "corner": "br"})
        self.send({"kind": "pip", "state": "close"})
        self.assertEqual(self.overlay.pip_window.property("source"), "")
        self.assertFalse(self.overlay.pip.active)

    def test_a_corner_change_reaches_the_window(self):
        self.send({"kind": "pip", "state": "play", "url": self.missing, "text": "T", "corner": "br"})
        self.send({"kind": "pip", "state": "corner", "corner": "bl"})
        self.assertEqual(self.overlay.pip_window.property("corner"), "bl")

    def test_the_overlay_stays_while_the_picture_plays(self):
        self.send({"kind": "pip", "state": "play", "url": self.missing, "text": "T", "corner": "br"})
        self.overlay.check_exit()
        self.assertTrue(self.overlay.pip.active)


class MediaDecodeTest(unittest.TestCase):
    """QtMultimedia decodes a local video with its FFmpeg backend. No audio output is attached."""

    def test_a_silent_video_plays_its_frames(self):
        from PySide6.QtCore import QCoreApplication, QUrl
        from PySide6.QtMultimedia import QMediaPlayer, QVideoSink

        media = tempfile.mkdtemp(prefix="gc-guide-media-")
        self.addCleanup(shutil.rmtree, media, True)
        path = os.path.join(media, "silent.mp4")
        if not silent_video(path):
            self.skipTest("ffmpeg is not installed")
        app = QCoreApplication.instance() or QCoreApplication([])
        player = QMediaPlayer()
        sink = QVideoSink()
        player.setVideoSink(sink)
        frames = {"n": 0}
        sink.videoFrameChanged.connect(lambda _frame: frames.__setitem__("n", frames["n"] + 1))
        player.setSource(QUrl.fromLocalFile(path))
        player.play()
        end = time.monotonic() + 15
        while time.monotonic() < end and frames["n"] < 3:
            app.processEvents()
            time.sleep(0.02)
        player.stop()
        self.assertGreaterEqual(frames["n"], 3, "QtMultimedia decoded no frames")


if __name__ == "__main__":
    unittest.main()
