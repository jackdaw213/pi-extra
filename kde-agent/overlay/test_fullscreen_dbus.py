"""The real D-Bus link (fullscreen.KWinLink) on a private bus, with a fake KWin in its own process.

Nothing here touches the desktop's bus or KWin. The test starts its own dbus-daemon, with a socket
in a temporary folder, and stops it at the end. A fake KWin (a child process) answers the scripting
calls and writes each call to a log. busctl plays the script's callDBus: KWin makes that call, and
the overlay's receiver gets the same message. Skipped without dbus-daemon or busctl.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fullscreen import INTERFACE, OBJECT_PATH, PANEL_REPORT, REPORT, SCRIPT_NAME, SERVICE, FullscreenDetector, KWinLink  # noqa: E402

# A fake of the two KWin objects the link calls. It logs each call and answers like KWin does: loadScript
# returns the script's id, and unloadScript returns whether it was loaded.
FAKE_KWIN = r"""
import sys
from PySide6.QtCore import QCoreApplication, QObject, Slot, ClassInfo
from PySide6.QtDBus import QDBusConnection

address, log, ready = sys.argv[1], sys.argv[2], sys.argv[3]


def record(line):
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


app = QCoreApplication(sys.argv)
bus = QDBusConnection.connectToBus(address, "fake-kwin")


@ClassInfo({"D-Bus Interface": "org.kde.kwin.Scripting"})
class Scripting(QObject):
    @Slot(str, str, result=int)
    def loadScript(self, path, name):
        record(f"loadScript {name} {path}")
        return 0

    @Slot(str, result=bool)
    def unloadScript(self, name):
        record(f"unloadScript {name}")
        return True


@ClassInfo({"D-Bus Interface": "org.kde.kwin.Script"})
class Script(QObject):
    @Slot()
    def run(self):
        record("run")


scripting = Scripting()
script = Script()
bus.registerObject("/Scripting", scripting, QDBusConnection.RegisterOption.ExportAllSlots)
bus.registerObject("/Scripting/Script0", script, QDBusConnection.RegisterOption.ExportAllSlots)
bus.registerService("org.kde.KWin")
with open(ready, "w", encoding="utf-8") as handle:
    handle.write("ready")
app.exec()
"""


def stop_process(process: subprocess.Popen) -> None:
    """End a child this test started."""
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


@unittest.skipUnless(shutil.which("dbus-daemon") and shutil.which("busctl"), "needs dbus-daemon and busctl")
class KWinLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtGui import QGuiApplication

        # One application per process (test_qt.py makes the same one), so the receiver runs in the same loop.
        cls.app = QGuiApplication.instance() or QGuiApplication(['kde-agent-test'])

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="gc-kwin-dbus-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.address = f"unix:path={os.path.join(self.dir, 'bus')}"
        bus = subprocess.Popen(
            ["dbus-daemon", "--session", f"--address={self.address}", "--nofork", "--nopidfile"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(stop_process, bus)
        self.assertTrue(self.wait_for(lambda: os.path.exists(os.path.join(self.dir, "bus"))), "the private bus did not start")
        self.logs: list[str] = []
        self.changes = 0

    def count_change(self) -> None:
        self.changes += 1

    def link(self) -> KWinLink:
        """A link on the private bus with a connection name no other test uses."""
        return KWinLink(self.address, name=f"kde-agent-test-{uuid.uuid4().hex}")

    def wait_for(self, predicate, seconds: float = 5.0) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if predicate():
                return True
            self.app.processEvents()
            time.sleep(0.01)
        return predicate()

    def start_fake_kwin(self) -> str:
        """Start the fake KWin on the private bus. Returns the path of its call log."""
        script = os.path.join(self.dir, "fake_kwin.py")
        with open(script, "w", encoding="utf-8") as handle:
            handle.write(FAKE_KWIN)
        log = os.path.join(self.dir, "kwin.log")
        ready = os.path.join(self.dir, "ready")
        errors = open(os.path.join(self.dir, "fake_kwin.err"), "w", encoding="utf-8")
        self.addCleanup(errors.close)
        fake = subprocess.Popen([sys.executable, script, self.address, log, ready], stdout=subprocess.DEVNULL, stderr=errors)
        self.addCleanup(stop_process, fake)
        self.assertTrue(self.wait_for(lambda: os.path.exists(ready)), "the fake KWin did not start")
        return log

    def kwin_calls(self, log: str) -> list[str]:
        if not os.path.exists(log):
            return []
        with open(log, encoding="utf-8") as handle:
            return handle.read().splitlines()

    def send_report(self, output: str, full: bool) -> tuple[int, str]:
        """What the script's callDBus does: a call from another process to the overlay's receiver."""
        return self.busctl(REPORT, "sb", output, "true" if full else "false")

    def send_panel(self, output: str, height: int) -> tuple[int, str]:
        return self.busctl(PANEL_REPORT, "si", output, str(height))

    def busctl(self, method: str, signature: str, *args: str) -> tuple[int, str]:
        call = subprocess.Popen(
            [
                "busctl",
                f"--address={self.address}",
                "call",
                SERVICE,
                OBJECT_PATH,
                INTERFACE,
                method,
                signature,
                *args,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        end = time.monotonic() + 10
        while call.poll() is None and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.005)
        if call.poll() is None:
            stop_process(call)
        _out, err = call.communicate()
        return call.returncode, err

    def test_the_script_is_loaded_run_and_unloaded_and_its_reports_arrive(self) -> None:
        log = self.start_fake_kwin()
        detector = FullscreenDetector(self.dir, self.logs.append, self.count_change)
        self.assertTrue(detector.start(self.link()), self.logs)
        self.assertEqual(self.logs, [])
        self.assertEqual(
            self.kwin_calls(log),
            [f"unloadScript {SCRIPT_NAME}", f"loadScript {SCRIPT_NAME} {detector.script}", "run"],
            "a stale copy is unloaded first, then the script is loaded and run",
        )

        code, err = self.send_report("DP-1", True)
        self.assertEqual(code, 0, err)
        self.assertTrue(self.wait_for(lambda: detector.on_output("DP-1")), "the full-screen report did not arrive")
        self.assertEqual(self.changes, 1)

        code, err = self.send_report("DP-1", False)
        self.assertEqual(code, 0, err)
        self.assertTrue(self.wait_for(lambda: not detector.on_output("DP-1")), "the report that ends it did not arrive")

        code, err = self.send_panel("DP-1", 32)
        self.assertEqual(code, 0, err)
        self.assertTrue(self.wait_for(lambda: detector.panel_on("DP-1") == 32), "the panel report did not arrive")
        code, err = self.send_panel("DP-1", 0)
        self.assertEqual(code, 0, err)
        self.assertTrue(self.wait_for(lambda: detector.panel_on("DP-1") == 0), "the hidden panel report did not arrive")

        detector.stop()
        self.assertEqual(self.kwin_calls(log)[-1], f"unloadScript {SCRIPT_NAME}", "the script is unloaded at exit")
        code, _err = self.send_report("DP-1", True)
        self.assertNotEqual(code, 0, "the name is given back: nothing answers now")

    def test_without_kwin_the_start_fails_with_one_log_line_and_the_name_is_free(self) -> None:
        detector = FullscreenDetector(self.dir, self.logs.append, self.count_change)
        self.assertFalse(detector.start(self.link()))
        self.assertEqual(len(self.logs), 1, self.logs)
        self.assertIn("fullscreen detection is off", self.logs[0])
        self.assertIn("org.kde.KWin", self.logs[0])
        code, _err = self.send_report("DP-1", True)
        self.assertNotEqual(code, 0, "a failed start leaves no receiver behind")
        self.assertFalse(detector.on_output("DP-1"))

    def test_a_name_another_process_holds_is_a_logged_failure(self) -> None:
        from PySide6.QtDBus import QDBusConnection

        holder = QDBusConnection.connectToBus(self.address, f"someone-else-{uuid.uuid4().hex}")
        self.assertTrue(holder.registerService(SERVICE))
        self.addCleanup(holder.unregisterService, SERVICE)
        detector = FullscreenDetector(self.dir, self.logs.append, self.count_change)
        self.assertFalse(detector.start(self.link()))
        self.assertEqual(len(self.logs), 1, self.logs)
        self.assertIn("already taken", self.logs[0])


if __name__ == "__main__":
    unittest.main()
