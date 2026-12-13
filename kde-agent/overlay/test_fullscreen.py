"""The full-screen detector (fullscreen.py) without Qt: the KWin script, the reports and the failure path.

The D-Bus link is a fake here. test_fullscreen_dbus.py runs the real link on a private bus with a
fake KWin, so no test touches the desktop's bus or KWin.
"""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest

from fullscreen import (
    PANEL_REPORT,
    INTERFACE,
    OBJECT_PATH,
    REPORT,
    SCRIPT_FILE,
    SERVICE,
    FullscreenDetector,
    script_source,
    write_script,
)


class FakeLink:
    """Records the calls the detector makes. `fail` names the calls that raise."""

    def __init__(self, fail=()) -> None:
        self.fail = set(fail)
        self.calls: list[tuple] = []
        self.report = None
        self.panel = None

    def _step(self, name: str, *args) -> None:
        self.calls.append((name, *args))
        if name in self.fail:
            raise RuntimeError(f"{name} refused")

    def register(self, on_report, on_panel=None) -> None:
        self._step("register")
        self.report = on_report
        self.panel = on_panel

    def load(self, path: str) -> None:
        self._step("load", path)

    def unload(self) -> None:
        self._step("unload")

    def unregister(self) -> None:
        self._step("unregister")


class DetectorTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.runtime = tempfile.mkdtemp(prefix="gc-fullscreen-")
        self.addCleanup(shutil.rmtree, self.runtime, True)
        self.logs: list[str] = []
        self.changes = 0
        self.detector = FullscreenDetector(self.runtime, self.logs.append, self.count_change)

    def count_change(self) -> None:
        self.changes += 1


class ScriptTests(unittest.TestCase):
    def test_the_script_calls_the_name_and_report_the_overlay_registers(self) -> None:
        source = script_source()
        self.assertIn(f'var SERVICE = "{SERVICE}";', source)
        self.assertIn(f'var INTERFACE = "{INTERFACE}";', source)
        self.assertIn(f'var OBJECT_PATH = "{OBJECT_PATH}";', source)
        self.assertIn(f'var REPORT = "{REPORT}";', source)
        self.assertEqual(REPORT, "FullscreenChanged", "the Qt receiver exports this name")

    def test_the_script_hears_the_active_window_and_its_full_screen_and_output_changes(self) -> None:
        source = script_source()
        for expected in (
            "workspace.windowActivated.connect",
            "workspace.windowRemoved.connect",
            "workspace.activeWindow",
            "win.fullScreenChanged.connect(report)",
            "win.outputChanged.connect(report)",
            "win.fullScreen",
            "callDBus(SERVICE, OBJECT_PATH, INTERFACE, REPORT, output, fullScreen)",
        ):
            self.assertIn(expected, source)

    def test_the_script_reports_the_top_panel_when_it_shows_or_hides(self) -> None:
        source = script_source()
        self.assertIn(f'var PANEL_REPORT = "{PANEL_REPORT}";', source)
        for expected in (
            "win.hiddenChanged.connect(reportPanels)",
            "win.frameGeometryChanged.connect(reportPanels)",
            "workspace.windowAdded.connect",
            "win.hidden ? 0",
            "callDBus(SERVICE, OBJECT_PATH, INTERFACE, PANEL_REPORT, key, heights[key])",
        ):
            self.assertIn(expected, source)

    def test_the_script_never_writes_or_reads_the_config(self) -> None:
        source = script_source()
        for forbidden in ("writeConfig", "readConfig", "KConfig", ".config"):
            self.assertNotIn(forbidden, source)

    @unittest.skipUnless(shutil.which("node"), "node checks the JavaScript syntax")
    def test_the_script_is_valid_javascript(self) -> None:
        with tempfile.TemporaryDirectory(prefix="gc-fullscreen-js-") as folder:
            path = os.path.join(folder, "script.js")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(script_source())
            done = subprocess.run(["node", "--check", path], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_script_file_is_private_and_holds_the_script(self) -> None:
        runtime = tempfile.mkdtemp(prefix="gc-fullscreen-file-")
        self.addCleanup(shutil.rmtree, runtime, True)
        path = write_script(runtime)
        self.assertEqual(os.path.basename(path), SCRIPT_FILE)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), script_source())
        self.assertEqual(write_script(runtime), path, "a second write replaces the first")


class DetectorTests(DetectorTestCase):
    def test_start_registers_writes_and_loads_the_script(self) -> None:
        link = FakeLink()
        self.assertTrue(self.detector.start(link))
        self.assertEqual([call[0] for call in link.calls], ["register", "load"])
        self.assertEqual(link.calls[1][1], self.detector.script)
        self.assertTrue(os.path.exists(self.detector.script))
        self.assertEqual(self.logs, [], "a start that works logs nothing")

    def test_a_panel_report_sets_the_height_and_calls_back_only_on_a_change(self) -> None:
        link = FakeLink()
        self.detector.start(link)
        self.assertIsNone(self.detector.panel_on("DP-1"), "no report yet: the config files count")
        link.panel("DP-1", 32)
        self.assertEqual(self.detector.panel_on("DP-1"), 32)
        self.assertEqual(self.changes, 1)
        link.panel("DP-1", 32)
        self.assertEqual(self.changes, 1, "the same report again changes nothing")
        link.panel("DP-1", 0)
        self.assertEqual(self.detector.panel_on("DP-1"), 0, "a hidden panel")
        self.assertEqual(self.changes, 2)
        self.assertIsNone(self.detector.panel_on("DP-2"))

    def test_stop_forgets_the_panel(self) -> None:
        link = FakeLink()
        self.detector.start(link)
        link.panel("DP-1", 0)
        self.detector.stop()
        self.assertIsNone(self.detector.panel_on("DP-1"))

    def test_a_report_sets_the_output_and_calls_back_only_on_a_change(self) -> None:
        link = FakeLink()
        self.detector.start(link)
        link.report("DP-1", True)
        self.assertTrue(self.detector.on_output("DP-1"))
        self.assertFalse(self.detector.on_output("DP-2"))
        self.assertEqual(self.changes, 1)
        link.report("DP-1", True)
        self.assertEqual(self.changes, 1, "the same report again changes nothing")
        link.report("DP-1", False)
        self.assertFalse(self.detector.on_output("DP-1"))
        self.assertEqual(self.changes, 2)

    def test_a_full_screen_window_on_another_output_does_not_count(self) -> None:
        link = FakeLink()
        self.detector.start(link)
        link.report("DP-2", True)
        self.assertFalse(self.detector.on_output("DP-1"), "only the output with the window moves its island")
        self.assertTrue(self.detector.on_output("DP-2"))

    def test_a_window_whose_output_is_not_named_matches_only_an_unnamed_screen(self) -> None:
        link = FakeLink()
        self.detector.start(link)
        link.report("", True)
        self.assertFalse(self.detector.on_output("DP-1"), "a named output never matches an unnamed report")
        self.assertTrue(self.detector.on_output(""), "offscreen Qt screens have no name: the tests use this")
        link.report("", False)
        self.assertFalse(self.detector.on_output(""), "not full screen: nothing matches")

    def test_the_detector_is_off_until_it_starts(self) -> None:
        self.assertFalse(self.detector.on_output("DP-1"))
        self.assertEqual(self.changes, 0)

    def test_a_taken_name_is_one_log_line_and_the_island_stays_under_the_panel(self) -> None:
        link = FakeLink(fail={"register"})
        self.assertFalse(self.detector.start(link))
        self.assertEqual(len(self.logs), 1, self.logs)
        self.assertIn("fullscreen detection is off", self.logs[0])
        self.assertIn("register refused", self.logs[0])
        self.assertEqual([call[0] for call in link.calls], ["register"], "nothing else is done: the name is not ours")
        self.assertFalse(self.detector.on_output("DP-1"))

    def test_a_script_that_will_not_load_releases_the_name_and_logs_once(self) -> None:
        link = FakeLink(fail={"load"})
        self.assertFalse(self.detector.start(link))
        self.assertEqual(len(self.logs), 1, self.logs)
        self.assertIn("load refused", self.logs[0])
        self.assertIn(("unregister",), link.calls, "the name is given back")
        self.assertFalse(os.path.exists(os.path.join(self.runtime, SCRIPT_FILE)), "the script file is removed")

    def test_a_runtime_folder_that_is_missing_is_a_logged_failure_not_a_crash(self) -> None:
        detector = FullscreenDetector(os.path.join(self.runtime, "missing"), self.logs.append, self.count_change)
        self.assertFalse(detector.start(FakeLink()))
        self.assertEqual(len(self.logs), 1, self.logs)

    def test_stop_unloads_releases_and_removes_the_script_once(self) -> None:
        link = FakeLink()
        self.detector.start(link)
        path = self.detector.script
        link.report("DP-1", True)
        self.detector.stop()
        self.assertEqual(link.calls[-2:], [("unload",), ("unregister",)])
        self.assertFalse(self.detector.on_output("DP-1"))
        self.assertFalse(os.path.exists(path))
        count = len(link.calls)
        self.detector.stop()
        self.assertEqual(len(link.calls), count, "a second stop does nothing")

    def test_stop_never_raises_when_the_desktop_has_gone(self) -> None:
        link = FakeLink(fail={"unload", "unregister"})
        self.detector.start(link)
        self.detector.stop()  # must not raise
        self.assertEqual(self.logs, [], "the end of the overlay has nothing to report to")

    def test_stop_before_start_does_nothing(self) -> None:
        self.detector.stop()
        self.assertEqual(self.logs, [])

    def test_stop_while_a_window_is_full_screen_tells_the_island_once(self) -> None:
        link = FakeLink()
        self.detector.start(link)
        link.report("DP-1", True)
        self.assertEqual(self.changes, 1)
        self.detector.stop()
        self.assertEqual(self.changes, 2, "the island is told the state is gone")
        self.detector.stop()
        self.assertEqual(self.changes, 2)


if __name__ == "__main__":
    unittest.main()
