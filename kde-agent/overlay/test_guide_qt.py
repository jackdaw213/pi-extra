"""The guide's windows in the overlay, on the offscreen Qt platform: the cards strip, the ask panel under
it, the picture-in-picture window, and a decode check of QtMultimedia (no audio output, no sound).

It reuses the one QGuiApplication of the process (Qt allows one) and its own temporary directories.
No live overlay is touched, nothing is played aloud: the player window keeps an empty source, and the
decode check has no audio output.
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest

_RUNTIME = tempfile.mkdtemp(prefix="gc-guide-rt-")
_PILLS = tempfile.mkdtemp(prefix="gc-guide-pills-")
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
from protocol import pip_height  # noqa: E402
from scene_guide import CARD_HEIGHT, CARDS_GAP, fit_pip_width  # noqa: E402


def pump(app, seconds: float) -> None:
    from PySide6.QtCore import QEventLoop

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)


def silent_video(path: str, seconds: int = 2) -> bool:
    """A test video with no audio track (ffmpeg): `seconds` long, a key frame each second. False when ffmpeg is missing."""
    try:
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10",
             "-t", str(seconds), "-g", "10", "-c:v", "libx264", "-pix_fmt", "yuv420p", path],
            check=True, timeout=60,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def serve_ranged(data: bytes) -> http.server.ThreadingHTTPServer:
    """A local HTTP server on 127.0.0.1 with range requests (a player seeks with them). Nothing leaves the machine."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (http.server name)
            size = len(data)
            start, end, status = 0, size - 1, 200
            spec = self.headers.get("Range") or ""
            if spec.startswith("bytes="):
                first, _, last = spec[6:].partition("-")
                start = int(first) if first else max(0, size - int(last))
                end = min(int(last), size - 1) if first and last else size - 1
                status = 206
            body = data[start:end + 1]
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(body)))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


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

    # The daemon's end of pill-events.sock: the player's reports arrive here.
    def listen(self) -> None:
        path = self.overlay.events_path
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.listener.bind(path)
        self.listener.setblocking(False)
        self.reports = []

        def close():
            self.listener.close()
            os.unlink(path)

        self.addCleanup(close)

    def wait_reports(self, count: int, timeout: float = 15.0) -> list:
        end = time.monotonic() + timeout
        while time.monotonic() < end and len(self.reports) < count:
            pump(self.app, 0.02)
            while True:
                try:
                    self.reports.append(json.loads(self.listener.recv(65536)))
                except BlockingIOError:
                    break
        return self.reports

    def screen_width(self) -> int:
        return self.overlay.app.screens()[0].geometry().width()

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

    def test_the_player_is_854_by_480_by_default_and_a_size_message_changes_it(self):
        self.send({"kind": "pip", "state": "play", "url": self.missing, "text": "T", "corner": "br"})
        window = self.overlay.pip_window
        self.assertEqual(window.property("videoWidth"), fit_pip_width(854, self.screen_width()))
        self.send({"kind": "pip", "state": "size", "width": 1280})
        expected = fit_pip_width(1280, self.screen_width())
        self.assertEqual(window.property("videoWidth"), expected)
        self.assertEqual(window.property("videoHeight"), pip_height(expected))
        self.assertEqual((window.width(), window.height()), (expected, pip_height(expected)), "the window takes the size")

    def test_a_size_is_kept_within_the_screen_less_two_margins(self):
        self.send({"kind": "pip", "state": "play", "url": self.missing, "text": "T", "corner": "br"})
        self.send({"kind": "pip", "state": "size", "width": 1920})
        window = self.overlay.pip_window
        self.assertEqual(window.property("videoWidth"), fit_pip_width(1920, self.screen_width()))
        self.assertLessEqual(window.width(), self.screen_width() - 2 * ov.PIP_MARGIN)

    def test_a_failed_stream_is_tried_four_times_more_and_then_reported_once(self):
        self.listen()
        self.send({"kind": "pip", "state": "play", "url": self.missing, "text": "T", "corner": "br"})
        window = self.overlay.pip_window
        window.setProperty("retryDelay", 20)
        reports = self.wait_reports(1)
        self.assertEqual(len(reports), 1, reports)
        self.assertEqual(reports[0]["event"], "pip")
        self.assertEqual(reports[0]["state"], "error")
        self.assertEqual(reports[0]["url"], self.missing, "the report names the stream")
        self.assertTrue(reports[0]["text"], "the report says why")
        self.assertEqual(window.property("retries"), 4)
        pump(self.app, 0.3)
        self.wait_reports(2, timeout=0.3)
        self.assertEqual(len(self.reports), 1, "no report after the last retry")

    def test_the_same_stream_played_again_is_tried_again_with_a_new_count(self):
        self.listen()
        self.send({"kind": "pip", "state": "play", "url": self.missing, "text": "T", "corner": "br"})
        window = self.overlay.pip_window
        window.setProperty("retryDelay", 20)
        self.assertEqual(len(self.wait_reports(1)), 1)
        self.send({"kind": "pip", "state": "play", "url": self.missing, "text": "T", "corner": "br"})
        self.assertEqual(window.property("playId"), 2, "a play message starts the stream again")
        self.assertEqual(len(self.wait_reports(2)), 2, "the second play fails and is reported too")
        self.assertEqual(self.reports[1]["url"], self.missing)

    def test_a_video_that_plays_is_reported_playing_and_again_for_each_play(self):
        path_dir = tempfile.mkdtemp(prefix="gc-guide-play-")
        self.addCleanup(shutil.rmtree, path_dir, True)
        if not silent_video(os.path.join(path_dir, "v.mp4")):
            self.skipTest("ffmpeg is not installed")
        with open(os.path.join(path_dir, "v.mp4"), "rb") as handle:
            server = serve_ranged(handle.read())
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/v.mp4"
        self.listen()
        self.send({"kind": "pip", "state": "play", "url": url, "text": "V", "corner": "br"})
        reports = self.wait_reports(1, timeout=20)
        self.assertEqual(reports, [{"event": "pip", "state": "playing", "url": url}])
        self.assertTrue(self.overlay.pip_window.property("playingSent"))
        self.send({"kind": "pip", "state": "play", "url": url, "text": "V", "corner": "br"})
        self.assertEqual(len(self.wait_reports(2, timeout=20)), 2, "the same stream, played again, is reported again")
        self.assertEqual(self.reports[1]["state"], "playing")

    def test_a_failure_in_the_middle_seeks_back_to_the_last_position(self):
        path_dir = tempfile.mkdtemp(prefix="gc-guide-seek-")
        self.addCleanup(shutil.rmtree, path_dir, True)
        if not silent_video(os.path.join(path_dir, "long.mp4"), seconds=12):
            self.skipTest("ffmpeg is not installed")
        with open(os.path.join(path_dir, "long.mp4"), "rb") as handle:
            server = serve_ranged(handle.read())
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/long.mp4"
        self.send({"kind": "pip", "state": "play", "url": url, "text": "V", "corner": "br"})
        window = self.overlay.pip_window
        window.setProperty("retryDelay", 50)
        end = time.monotonic() + 15
        while time.monotonic() < end and window.property("lastPosition") < 1500:
            pump(self.app, 0.02)
        position = window.property("lastPosition")
        self.assertGreaterEqual(position, 1500, "the video plays before the failure")
        from PySide6.QtCore import Q_ARG, QMetaObject, Qt

        # The player's own error path (QML playerFailed), as QtMultimedia's errorOccurred calls it.
        self.assertTrue(QMetaObject.invokeMethod(window, "playerFailed", Qt.ConnectionType.DirectConnection, Q_ARG("QVariant", "boom")))
        self.assertEqual(window.property("retries"), 1)
        seen = []
        end = time.monotonic() + 2.5
        while time.monotonic() < end:
            pump(self.app, 0.02)
            seen.append(window.property("lastPosition"))
        self.assertEqual(window.property("resumeAt"), 0, "the seek was made")
        self.assertGreaterEqual(min(seen), position - 200, f"playing went on at the failed position, not from the start: {seen[:8]}")
        self.assertEqual(window.property("retries"), 1, "one retry was enough")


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
