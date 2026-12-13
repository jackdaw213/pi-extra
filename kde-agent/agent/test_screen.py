"""Screenshots (screen.py): the KWin grab (a fake bus call), the Spectacle fallback (a fake runner), the JPEG, the
files kept by `kde-agent shot`, the CLI.

Nothing here reaches KWin or the desktop. The KWin call is a function that writes pixels into the pipe (as KWin
does); the Spectacle call is a fake runner or fake_spectacle.py in a child process.
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

import screen

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE_SPECTACLE = os.path.join(HERE, "fake_spectacle.py")


def picture_runner(width=2400, height=1200, rc=0, stderr=b"", write=True, calls=None, error=None, garbage=False):
    """A fake spectacle: writes a PNG to the -o file (as the real one does), or does what the test says."""

    def run(argv, env, timeout):
        if calls is not None:
            calls.append({"argv": argv, "env": env, "timeout": timeout})
        if error is not None:
            raise error
        target = argv[argv.index("-o") + 1]
        if write:
            if garbage:
                with open(target, "wb") as handle:
                    handle.write(b"not a picture")
            else:
                Image.new("RGB", (width, height), (10, 120, 200)).save(target, "PNG")
        return subprocess.CompletedProcess(argv, rc, b"", stderr)

    return run


def kwin_call(width=64, height=32, fmt=16, stride=None, pixels=None, info=None, error=None, calls=None):
    """A fake KWin call: writes the pixels into the pipe before it returns (a real KWin may do that), then the metadata."""

    def call(method, options, write_fd, timeout):
        if calls is not None:
            calls.append({"method": method, "options": options, "timeout": timeout})
        if error is not None:
            raise error
        size = stride if stride is not None else width * 4
        body = pixels if pixels is not None else bytes([10, 20, 30, 0]) * ((size * height) // 4)
        view = memoryview(body)
        while view:
            written = os.write(write_fd, view)
            view = view[written:]
        meta = {"type": "raw", "width": width, "height": height, "stride": size, "format": fmt, "scale": 1.0}
        meta.update(info or {})
        return meta

    return call


def decode(jpeg):
    return Image.open(io.BytesIO(jpeg)).convert("RGB")


class ScreenTestCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gc-screen-")
        self.cache = os.path.join(self.root, "cache")
        self.folder = os.path.join(self.root, "pills", "shots")
        # Spectacle only: no test reaches KWin.
        self.env = {"XDG_CACHE_HOME": self.cache, "KDE_AGENT_SPECTACLE": "", "KDE_AGENT_GRAB": "spectacle"}

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def kwin_env(self):
        """The environment of a real run: KWin first (no KDE_AGENT_GRAB), Spectacle as the fallback."""
        return {"XDG_CACHE_HOME": self.cache, "KDE_AGENT_SPECTACLE": ""}


class KWinGrabTests(ScreenTestCase):
    def test_the_monitor_is_the_active_screen_at_native_resolution(self):
        calls = []
        grabbed = screen.kwin_grab("monitor", call=kwin_call(calls=calls))
        self.assertEqual(calls[0]["method"], "CaptureActiveScreen")
        self.assertEqual(calls[0]["options"], {"include-cursor": False, "native-resolution": True})
        self.assertEqual((grabbed.width, grabbed.height, grabbed.source), (64, 32, "kwin"))

    def test_the_window_keeps_its_decoration(self):
        calls = []
        screen.kwin_grab("window", call=kwin_call(calls=calls))
        self.assertEqual(calls[0]["method"], "CaptureActiveWindow")
        self.assertEqual(calls[0]["options"], {"include-decoration": True})

    def test_a_monitor_picture_bigger_than_the_pipe_arrives_whole(self):
        # 3440x1440 at 4 bytes a pixel: 19.8 MB, written before the call returns. The reader thread takes it in.
        grabbed = screen.kwin_grab("monitor", call=kwin_call(width=3440, height=1440, pixels=bytes([10, 20, 30, 0]) * (3440 * 1440)))
        self.assertEqual(len(grabbed.data), 3440 * 4 * 1440)
        self.assertEqual(bytes(grabbed.data[:4]), bytes([10, 20, 30, 0]))

    def test_each_qimage_format_maps_to_a_pil_layout(self):
        expected = {4: "BGRA", 5: "BGRA", 6: "BGRA", 16: "RGBA", 17: "RGBA", 18: "RGBA"}
        for fmt, raw in expected.items():
            grabbed = screen.kwin_grab("window", call=kwin_call(fmt=fmt))
            self.assertEqual((grabbed.pil_mode, grabbed.pil_raw), ("RGBA", raw), fmt)

    def test_bgra_bytes_come_out_as_their_colour(self):
        # One red pixel in ARGB32 (little-endian bytes B, G, R, A): it must read as red, not blue.
        pixel = bytes([0, 0, 255, 255])
        grabbed = screen.kwin_grab("window", call=kwin_call(width=2, height=2, fmt=5, pixels=pixel * 4))
        self.assertGreater(decode(screen.encode(grabbed).jpeg).getpixel((0, 0))[0], 240)
        # The same red as RGBA8888 (bytes R, G, B, A): also red.
        grabbed = screen.kwin_grab("window", call=kwin_call(width=2, height=2, fmt=17, pixels=bytes([255, 0, 0, 255]) * 4))
        self.assertGreater(decode(screen.encode(grabbed).jpeg).getpixel((0, 0))[0], 240)

    def test_an_unknown_format_is_an_error_that_names_it(self):
        with self.assertRaisesRegex(screen.ScreenError, "format this agent does not read: 99"):
            screen.kwin_grab("window", call=kwin_call(fmt=99))

    def test_a_picture_that_is_not_raw_is_an_error(self):
        with self.assertRaisesRegex(screen.ScreenError, "sent a fd picture, not raw pixels"):
            screen.kwin_grab("window", call=kwin_call(info={"type": "fd"}))

    def test_a_short_picture_is_an_error(self):
        with self.assertRaisesRegex(screen.ScreenError, "is short"):
            screen.kwin_grab("window", call=kwin_call(width=64, height=32, pixels=b"\0" * 100))

    def test_a_failed_call_is_an_error_with_its_reason(self):
        with self.assertRaisesRegex(screen.ScreenError, "KWin did not take the picture: no active window"):
            screen.kwin_grab("window", call=kwin_call(error=RuntimeError("no active window")))

    def test_the_pixels_are_kept_as_they_arrived(self):
        grabbed = screen.kwin_grab("window", call=kwin_call())
        self.assertIsInstance(grabbed.data, bytearray)


class GrabTests(ScreenTestCase):
    def test_kwin_is_the_first_route(self):
        calls = []
        grabbed = screen.grab("monitor", env=self.kwin_env(), kwin=lambda mode: screen.kwin_grab(mode, call=kwin_call(calls=calls)), runner=picture_runner())
        self.assertEqual(grabbed.source, "kwin")
        self.assertIsNone(grabbed.kwin_error)
        self.assertEqual(len(calls), 1)

    def test_a_kwin_failure_falls_back_to_spectacle_and_keeps_the_reason(self):
        calls = []
        failing = lambda mode: screen.kwin_grab(mode, call=kwin_call(error=RuntimeError("no bus")))  # noqa: E731
        grabbed = screen.grab("window", env=self.kwin_env(), kwin=failing, runner=picture_runner(calls=calls))
        self.assertEqual(grabbed.source, "spectacle")
        self.assertEqual(grabbed.kwin_error, "KWin did not take the picture: no bus")
        self.assertEqual(len(calls), 1, "Spectacle took the picture")

    def test_the_spectacle_setting_skips_kwin(self):
        calls = []
        grabbed = screen.grab("window", env=self.env, kwin=lambda mode: calls.append(mode), runner=picture_runner())
        self.assertEqual(calls, [], "KWin was not asked")
        self.assertEqual(grabbed.source, "spectacle")

    def test_an_unknown_mode_is_refused_before_any_call(self):
        calls = []
        with self.assertRaisesRegex(screen.ScreenError, "window or monitor"):
            screen.grab("region", env=self.kwin_env(), kwin=lambda mode: calls.append(mode))
        self.assertEqual(calls, [])


class SpectacleGrabTests(ScreenTestCase):
    def test_the_picture_is_read_into_memory_and_its_file_is_removed(self):
        calls = []
        grabbed = screen.spectacle_grab("monitor", self.env, runner=picture_runner(2400, 1200, calls=calls))
        self.assertEqual((grabbed.width, grabbed.height, grabbed.pil_mode, grabbed.source), (2400, 1200, "RGB", "spectacle"))
        self.assertEqual(len(grabbed.data), 2400 * 1200 * 3)
        target = calls[0]["argv"][-1]
        self.assertFalse(os.path.exists(target), "the PNG is gone at once")
        self.assertFalse(os.path.exists(os.path.dirname(target)), "its temporary folder too")

    def test_spectacle_gets_the_flags_of_the_mode_and_its_own_config(self):
        calls = []
        screen.spectacle_grab("window", self.env, runner=picture_runner(calls=calls))
        screen.spectacle_grab("monitor", self.env, runner=picture_runner(calls=calls))
        window, monitor = calls[0]["argv"], calls[1]["argv"]
        self.assertEqual(window[:6], ["spectacle", "-i", "-b", "-n", "-a", "-o"])
        self.assertEqual(monitor[:6], ["spectacle", "-i", "-b", "-n", "-m", "-o"])
        self.assertEqual(calls[0]["env"]["XDG_CONFIG_HOME"], os.path.join(self.cache, "kde-agent", "spectacle-config"))
        self.assertEqual(calls[0]["timeout"], 10.0)
        rc = os.path.join(self.cache, "kde-agent", "spectacle-config", "spectaclerc")
        with open(rc, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "[General]\nclipboardGroup=PostScreenshotDoNothing\n")

    def test_an_existing_spectaclerc_is_kept(self):
        rc_folder = os.path.join(self.cache, "kde-agent", "spectacle-config")
        os.makedirs(rc_folder)
        with open(os.path.join(rc_folder, "spectaclerc"), "w", encoding="utf-8") as handle:
            handle.write("[General]\nother=1\n")
        screen.spectacle_grab("window", self.env, runner=picture_runner())
        with open(os.path.join(rc_folder, "spectaclerc"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "[General]\nother=1\n")

    def test_a_failed_spectacle_is_an_error_with_its_last_line(self):
        runner = picture_runner(rc=3, stderr=b"starting up\nspectacle: no display\n", write=False)
        with self.assertRaises(screen.ScreenError) as caught:
            screen.spectacle_grab("window", self.env, runner=runner)
        self.assertEqual(str(caught.exception), "the screenshot failed (exit 3): spectacle: no display")

    def test_no_file_written_is_an_error(self):
        with self.assertRaisesRegex(screen.ScreenError, "no picture was written"):
            screen.spectacle_grab("window", self.env, runner=picture_runner(write=False))

    def test_a_file_pil_cannot_read_is_an_error(self):
        with self.assertRaisesRegex(screen.ScreenError, "could not be read"):
            screen.spectacle_grab("window", self.env, runner=picture_runner(garbage=True))

    def test_a_timeout_is_an_error_that_names_the_limit(self):
        with self.assertRaisesRegex(screen.ScreenError, "did not finish in 10 s"):
            screen.spectacle_grab("window", self.env, runner=picture_runner(error=subprocess.TimeoutExpired("spectacle", 10)))

    def test_a_missing_program_is_an_error_that_names_it(self):
        env = dict(self.env, KDE_AGENT_SPECTACLE="/no/such/spectacle-x")
        with self.assertRaisesRegex(screen.ScreenError, "not installed: /no/such/spectacle-x"):
            screen.spectacle_grab("window", env)

    def test_the_program_can_be_a_command_with_words(self):
        calls = []
        env = dict(self.env, KDE_AGENT_SPECTACLE=f"{sys.executable} {FAKE_SPECTACLE}")
        grabbed = screen.spectacle_grab("window", env, runner=picture_runner(calls=calls))
        self.assertEqual(calls[0]["argv"][:2], [sys.executable, FAKE_SPECTACLE])
        self.assertEqual(grabbed.width, 2400)


class EncodeTests(ScreenTestCase):
    def test_a_wide_picture_is_scaled_to_1920_and_keeps_its_shape(self):
        picture = screen.encode(screen.kwin_grab("monitor", call=kwin_call(width=3440, height=1440)))
        self.assertEqual((picture.width, picture.height), (1920, 804))
        self.assertEqual((decode(picture.jpeg).width, decode(picture.jpeg).height), (1920, 804))

    def test_a_picture_that_is_already_narrow_is_not_scaled(self):
        picture = screen.encode(screen.kwin_grab("window", call=kwin_call(width=1000, height=700)))
        self.assertEqual((picture.width, picture.height), (1000, 700))

    def test_the_jpeg_is_a_jpeg(self):
        picture = screen.encode(screen.kwin_grab("window", call=kwin_call()))
        self.assertEqual(Image.open(io.BytesIO(picture.jpeg)).format, "JPEG")

    def test_a_grab_that_does_not_fit_its_size_is_an_error(self):
        broken = screen.Grab(64, 32, 256, "RGBA", "RGBA", bytearray(10), "test")
        with self.assertRaisesRegex(screen.ScreenError, "could not be read"):
            screen.encode(broken)


class CaptureTests(ScreenTestCase):
    def test_the_file_is_a_jpeg_named_by_time_in_the_folder(self):
        path = screen.capture(self.folder, "window", env=self.env, runner=picture_runner(), now_ms=1700000000123)
        self.assertEqual(path, os.path.join(self.folder, "shot-1700000000123.jpg"))
        with Image.open(path) as image:
            self.assertEqual(image.format, "JPEG")
        self.assertEqual(os.stat(self.folder).st_mode & 0o777, 0o700)
        self.assertEqual(os.listdir(self.folder), ["shot-1700000000123.jpg"], "no temporary file is left")

    def test_the_monitor_mode_passes_dash_m(self):
        calls = []
        screen.capture(self.folder, "monitor", env=self.env, runner=picture_runner(calls=calls), now_ms=7)
        self.assertEqual(calls[0]["argv"][4], "-m")

    def test_a_wide_picture_is_scaled_to_1920(self):
        path = screen.capture(self.folder, "window", env=self.env, runner=picture_runner(2400, 1200), now_ms=8)
        with Image.open(path) as image:
            self.assertEqual(image.size, (1920, 960))

    def test_a_failed_capture_leaves_no_file(self):
        with self.assertRaisesRegex(screen.ScreenError, "exit 3"):
            screen.capture(self.folder, "window", env=self.env, runner=picture_runner(rc=3, write=False), now_ms=11)
        self.assertEqual(os.listdir(self.folder), [])

    def test_a_folder_that_is_a_file_is_an_error(self):
        blocker = os.path.join(self.root, "blocker")
        with open(blocker, "w", encoding="utf-8") as handle:
            handle.write("x")
        with self.assertRaisesRegex(screen.ScreenError, "not usable"):
            screen.capture(os.path.join(blocker, "shots"), "window", env=self.env, runner=picture_runner(), now_ms=17)

    def test_capture_to_writes_the_file_it_is_given(self):
        out = os.path.join(self.root, "x", "one.jpg")
        os.makedirs(os.path.dirname(out))
        self.assertEqual(screen.capture_to(out, "window", env=self.env, runner=picture_runner()), out)
        with Image.open(out) as image:
            self.assertEqual(image.format, "JPEG")


class KeepTests(ScreenTestCase):
    def make(self, name):
        os.makedirs(self.folder, exist_ok=True)
        path = os.path.join(self.folder, name)
        with open(path, "wb") as handle:
            handle.write(b"old")
        return path

    def test_the_newest_six_shots_stay_and_other_names_are_not_touched(self):
        for ms in range(1, 9):
            self.make(f"shot-{1000 + ms}.jpg")
        self.make("press-5.jpg")  # an older version's name is not this code's to delete
        screen.capture(self.folder, "window", env=self.env, runner=picture_runner(), now_ms=3000)
        names = sorted(os.listdir(self.folder))
        shots = sorted(n for n in names if n.startswith("shot-"))
        self.assertEqual(shots, sorted(f"shot-{1000 + ms}.jpg" for ms in range(4, 9)) + ["shot-3000.jpg"])
        self.assertIn("press-5.jpg", names)

    def test_a_name_already_taken_moves_one_millisecond_on(self):
        os.makedirs(self.folder)
        open(os.path.join(self.folder, "shot-50.jpg"), "w").close()
        self.assertEqual(screen.new_name(self.folder, 50), os.path.join(self.folder, "shot-51.jpg"))


class LineTests(unittest.TestCase):
    def test_the_screen_line_says_a_monitor_picture_is_held(self):
        self.assertEqual(
            screen.press_line(4.4),
            "Screen: a screenshot of the monitor from the key press (4 s ago) is held. To see it, call the screenshot tool.",
        )
        self.assertIn("(12 s ago)", screen.press_line(11.6))


class CommandLineTests(ScreenTestCase):
    def run_screen(self, *args, env=None):
        full = dict(os.environ, **(env or {}))
        return subprocess.run([sys.executable, os.path.join(HERE, "screen.py"), *args], env=full, capture_output=True, text=True, timeout=60)

    def test_capture_prints_the_path_of_the_jpeg_it_wrote(self):
        out = os.path.join(self.folder, "shot-42.jpg")
        result = self.run_screen("capture", "--mode", "monitor", "--out", out, env={
            "KDE_AGENT_SPECTACLE": f"{sys.executable} {FAKE_SPECTACLE}", "XDG_CACHE_HOME": self.cache, "KDE_AGENT_GRAB": "spectacle",
            "FAKE_SPECTACLE_LOG": os.path.join(self.root, "log.jsonl"), "FAKE_SPECTACLE_WIDTH": "2200",
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), out)
        with Image.open(out) as image:
            self.assertEqual((image.format, image.width), ("JPEG", 1920))
        with open(os.path.join(self.root, "log.jsonl"), encoding="utf-8") as handle:
            call = json.loads(handle.readline())
        self.assertEqual(call["argv"][:5], ["-i", "-b", "-n", "-m", "-o"])
        self.assertEqual(call["XDG_CONFIG_HOME"], os.path.join(self.cache, "kde-agent", "spectacle-config"))

    def test_a_failure_exits_one_with_the_reason_on_stderr(self):
        result = self.run_screen("capture", "--out", os.path.join(self.folder, "shot-1.jpg"), env={
            "KDE_AGENT_SPECTACLE": f"{sys.executable} {FAKE_SPECTACLE}", "XDG_CACHE_HOME": self.cache, "FAKE_SPECTACLE_MODE": "fail",
            "KDE_AGENT_GRAB": "spectacle",
        })
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("screenshot failed (exit 3): spectacle: no display", result.stderr)

    def test_the_mode_must_be_window_or_monitor(self):
        result = self.run_screen("capture", "--mode", "region", "--out", os.path.join(self.folder, "x.jpg"))
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
