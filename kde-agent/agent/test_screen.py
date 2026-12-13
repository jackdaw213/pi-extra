"""Screenshots (screen.py): the spectacle call, the JPEG, the size limit, the files kept, the CLI.

The spectacle runner is a fake (a function, or fake_spectacle.py in a child process). Nothing takes a
screenshot of the desktop; no window, no notification.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

import screen
from fixtures import patched_environ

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


class ScreenTestCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gc-screen-")
        self.cache = os.path.join(self.root, "cache")
        self.folder = os.path.join(self.root, "pills", "shots")
        self.env = {"XDG_CACHE_HOME": self.cache, "KDE_AGENT_SPECTACLE": ""}

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)


class CaptureTests(ScreenTestCase):
    def test_the_window_is_a_jpeg_in_the_folder_named_by_kind_and_time(self):
        calls = []
        path = screen.capture(self.folder, "press", "window", env=self.env, runner=picture_runner(calls=calls), now_ms=1700000000123)
        self.assertEqual(path, os.path.join(self.folder, "press-1700000000123.jpg"))
        with Image.open(path) as image:
            self.assertEqual(image.format, "JPEG")
        self.assertEqual(os.stat(self.folder).st_mode & 0o777, 0o700)
        self.assertEqual(os.listdir(self.folder), ["press-1700000000123.jpg"], "the PNG in between is gone")

    def test_spectacle_gets_the_flags_of_the_active_window_and_its_own_config(self):
        calls = []
        screen.capture(self.folder, "press", "window", env=self.env, runner=picture_runner(calls=calls), now_ms=5)
        argv = calls[0]["argv"]
        self.assertEqual(argv[:6], ["spectacle", "-i", "-b", "-n", "-a", "-o"])
        self.assertTrue(argv[6].endswith(".png") and argv[6].startswith(self.folder), argv[6])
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
        screen.capture(self.folder, "shot", "window", env=self.env, runner=picture_runner(), now_ms=6)
        with open(os.path.join(rc_folder, "spectaclerc"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "[General]\nother=1\n")

    def test_the_monitor_mode_passes_dash_m(self):
        calls = []
        screen.capture(self.folder, "shot", "monitor", env=self.env, runner=picture_runner(calls=calls), now_ms=7)
        self.assertEqual(calls[0]["argv"][4], "-m")

    def test_a_wide_picture_is_scaled_to_1920_and_keeps_its_shape(self):
        path = screen.capture(self.folder, "press", "window", env=self.env, runner=picture_runner(2400, 1200), now_ms=8)
        with Image.open(path) as image:
            self.assertEqual(image.size, (1920, 960))

    def test_a_picture_that_is_already_narrow_is_not_scaled(self):
        path = screen.capture(self.folder, "press", "window", env=self.env, runner=picture_runner(1000, 700), now_ms=9)
        with Image.open(path) as image:
            self.assertEqual(image.size, (1000, 700))

    def test_when_pil_cannot_read_the_picture_the_png_is_kept(self):
        path = screen.capture(self.folder, "press", "window", env=self.env, runner=picture_runner(garbage=True), now_ms=10)
        self.assertEqual(path, os.path.join(self.folder, "press-10.png"))
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), b"not a picture", "the file is the spectacle output, unchanged")
        self.assertEqual(os.listdir(self.folder), ["press-10.png"])

    def test_a_failed_spectacle_is_an_error_with_its_last_line(self):
        runner = picture_runner(rc=3, stderr=b"starting up\nspectacle: no display\n", write=False)
        with self.assertRaises(screen.ScreenError) as caught:
            screen.capture(self.folder, "press", "window", env=self.env, runner=runner, now_ms=11)
        self.assertEqual(str(caught.exception), "the screenshot failed (exit 3): spectacle: no display")
        self.assertEqual(os.listdir(self.folder), [], "no file is left behind")

    def test_no_file_written_is_an_error(self):
        with self.assertRaisesRegex(screen.ScreenError, "no picture was written"):
            screen.capture(self.folder, "press", "window", env=self.env, runner=picture_runner(write=False), now_ms=12)

    def test_a_timeout_is_an_error_that_names_the_limit(self):
        with self.assertRaisesRegex(screen.ScreenError, "did not finish in 10 s"):
            screen.capture(self.folder, "press", "window", env=self.env, runner=picture_runner(error=subprocess.TimeoutExpired("spectacle", 10)), now_ms=13)

    def test_a_missing_program_is_an_error_that_names_it(self):
        env = dict(self.env, KDE_AGENT_SPECTACLE="/no/such/spectacle-x")
        with self.assertRaisesRegex(screen.ScreenError, "not installed: /no/such/spectacle-x"):
            screen.capture(self.folder, "press", "window", env=env, now_ms=14)

    def test_the_program_can_be_a_command_with_words(self):
        calls = []
        env = dict(self.env, KDE_AGENT_SPECTACLE=f"{sys.executable} {FAKE_SPECTACLE}")
        screen.capture(self.folder, "press", "window", env=env, runner=picture_runner(calls=calls), now_ms=15)
        self.assertEqual(calls[0]["argv"][:2], [sys.executable, FAKE_SPECTACLE])

    def test_an_unknown_mode_is_refused_before_any_call(self):
        calls = []
        with self.assertRaisesRegex(screen.ScreenError, "window or monitor"):
            screen.capture(self.folder, "press", "region", env=self.env, runner=picture_runner(calls=calls), now_ms=16)
        self.assertEqual(calls, [])

    def test_a_folder_that_is_a_file_is_an_error(self):
        blocker = os.path.join(self.root, "blocker")
        with open(blocker, "w", encoding="utf-8") as handle:
            handle.write("x")
        with self.assertRaisesRegex(screen.ScreenError, "not usable"):
            screen.capture(os.path.join(blocker, "shots"), "press", "window", env=self.env, runner=picture_runner(), now_ms=17)


class KeepTests(ScreenTestCase):
    def make(self, kind, ms):
        os.makedirs(self.folder, exist_ok=True)
        path = os.path.join(self.folder, f"{kind}-{ms}.jpg")
        with open(path, "wb") as handle:
            handle.write(b"old")
        return path

    def test_the_newest_six_of_the_kind_stay_and_the_other_kind_is_not_touched(self):
        for ms in range(1, 9):
            self.make("press", 1000 + ms)
        for ms in range(1, 9):
            self.make("shot", 2000 + ms)
        screen.capture(self.folder, "press", "window", env=self.env, runner=picture_runner(), now_ms=3000)
        names = sorted(os.listdir(self.folder))
        presses = sorted(n for n in names if n.startswith("press-"))
        self.assertEqual(presses, sorted(f"press-{1000 + ms}.jpg" for ms in range(4, 9)) + ["press-3000.jpg"])
        self.assertEqual(len([n for n in names if n.startswith("shot-")]), 8)

    def test_a_cli_file_is_pruned_as_its_kind(self):
        for ms in range(1, 8):
            self.make("shot", ms)
        screen.capture_to(os.path.join(self.folder, "shot-99.jpg"), "window", env=self.env, runner=picture_runner())
        shots = sorted(n for n in os.listdir(self.folder) if n.startswith("shot-"))
        self.assertEqual(len(shots), 6)
        self.assertIn("shot-99.jpg", shots)
        self.assertNotIn("shot-1.jpg", shots)

    def test_a_name_already_taken_moves_one_millisecond_on(self):
        os.makedirs(self.folder)
        open(os.path.join(self.folder, "press-50.jpg"), "w").close()
        self.assertEqual(screen.new_name(self.folder, "press", 50), os.path.join(self.folder, "press-51.jpg"))

    def test_an_unknown_kind_is_a_programming_error(self):
        with self.assertRaises(ValueError):
            screen.new_name(self.folder, "video", 1)


class LineTests(unittest.TestCase):
    def test_the_screen_line_names_the_file_and_its_age(self):
        self.assertEqual(
            screen.press_line("/tmp/kde-agent/shots/press-1.jpg", 4.4),
            "Screen: a screenshot of the focused window from the key press is at /tmp/kde-agent/shots/press-1.jpg (4 s old). "
            "For a question about the screen, read that file first. For a newer one, run: kde-agent shot.",
        )
        self.assertIn("(12 s old)", screen.press_line("/x.jpg", 11.6))


class CommandLineTests(ScreenTestCase):
    def run_screen(self, *args, env=None):
        full = dict(os.environ, **(env or {}))
        return subprocess.run([sys.executable, os.path.join(HERE, "screen.py"), *args], env=full, capture_output=True, text=True, timeout=60)

    def test_capture_prints_the_path_of_the_jpeg_it_wrote(self):
        out = os.path.join(self.folder, "press-42.jpg")
        result = self.run_screen("capture", "--mode", "window", "--out", out, env={
            "KDE_AGENT_SPECTACLE": f"{sys.executable} {FAKE_SPECTACLE}", "XDG_CACHE_HOME": self.cache,
            "FAKE_SPECTACLE_LOG": os.path.join(self.root, "log.jsonl"), "FAKE_SPECTACLE_WIDTH": "2200",
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), out)
        with Image.open(out) as image:
            self.assertEqual((image.format, image.width), ("JPEG", 1920))
        with open(os.path.join(self.root, "log.jsonl"), encoding="utf-8") as handle:
            call = json.loads(handle.readline())
        self.assertEqual(call["argv"][:5], ["-i", "-b", "-n", "-a", "-o"])
        self.assertEqual(call["XDG_CONFIG_HOME"], os.path.join(self.cache, "kde-agent", "spectacle-config"))

    def test_a_failure_exits_one_with_the_reason_on_stderr(self):
        result = self.run_screen("capture", "--out", os.path.join(self.folder, "shot-1.jpg"), env={
            "KDE_AGENT_SPECTACLE": f"{sys.executable} {FAKE_SPECTACLE}", "XDG_CACHE_HOME": self.cache, "FAKE_SPECTACLE_MODE": "fail",
        })
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("screenshot failed (exit 3): spectacle: no display", result.stderr)

    def test_the_mode_must_be_window_or_monitor(self):
        result = self.run_screen("capture", "--mode", "region", "--out", os.path.join(self.folder, "x.jpg"))
        self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
