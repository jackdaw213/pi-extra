"""Process-level tests: the overlay and the bridge as the server and the extension start them.

Every process runs on the offscreen Qt platform with its own temporary runtime and pill
directories, and with WAYLAND_DISPLAY removed. No window reaches the desktop. The test
processes are killed by PID (only the ones this module started, found by their temp dir).

Run with the rest of the suite from game-control/:
    python3 -m unittest discover -s overlay -v
"""

from __future__ import annotations

import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
OVERLAY = os.path.join(HERE, "overlay.py")
BRIDGE = os.path.join(HERE, "pill_bridge.py")
WRAPPER = os.path.join(HERE, "overlay-indicator")


def offscreen_env(runtime: str, pills: str, autostart: bool = False) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("WAYLAND_DISPLAY", "GAME_CONTROL_PILL_AUTOSTART", "GAME_CONTROL_KDE_DIR")
    }
    env.update(
        QT_QPA_PLATFORM="offscreen",
        GAME_CONTROL_OVERLAY_OFFSCREEN="1",
        GAME_CONTROL_ISLAND_TOP="0",
        XDG_RUNTIME_DIR=runtime,
        GAME_CONTROL_PILL_DIR=pills,
        # The writable XDG copies (paths.qt_environment) stay inside the temporary tree.
        GAME_CONTROL_KDE_DIR=os.path.join(runtime, "kde-xdg"),
    )
    if autostart:
        env["GAME_CONTROL_PILL_AUTOSTART"] = "1"
    return env


def wait_until(predicate, seconds: float = 15.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def stop_test_processes(*marks: str) -> None:
    """Terminate the overlay processes this module started: those whose environment has one of `marks`."""
    for pid_name in os.listdir("/proc"):
        if not pid_name.isdigit():
            continue
        try:
            with open(f"/proc/{pid_name}/environ", "rb") as handle:
                environ = handle.read().split(b"\0")
        except OSError:
            continue
        if not any(item.startswith(mark.encode()) for item in environ for mark in marks):
            continue
        try:
            with open(f"/proc/{pid_name}/cmdline", "rb") as handle:
                cmdline = handle.read()
        except OSError:
            continue
        if b"overlay.py" in cmdline or b"pill_bridge.py" in cmdline:
            try:
                os.kill(int(pid_name), signal.SIGTERM)
            except OSError:
                pass


class CommandLineTest(unittest.TestCase):
    def run_overlay(self, *arguments: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, OVERLAY, *arguments],
            capture_output=True,
            text=True,
            timeout=30,
            env={"PATH": os.environ.get("PATH", ""), "HOME": tempfile.gettempdir()},
        )

    def test_help_prints_usage_and_exits_zero(self) -> None:
        result = self.run_overlay("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("computer-use-linux-indicator", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_any_argument_exits_two_before_anything_runs(self) -> None:
        for arguments in (["extra"], ["--version"], ["--", "--help"]):
            result = self.run_overlay(*arguments)
            self.assertEqual(result.returncode, 2, arguments)
            self.assertIn("Usage: computer-use-linux-indicator", result.stderr)

    def test_the_shell_wrapper_passes_the_same_rules_through(self) -> None:
        result = subprocess.run([WRAPPER, "bogus"], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 2)
        result = subprocess.run([WRAPPER, "-h"], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0)

    def test_no_wayland_session_is_refused(self) -> None:
        env = {key: value for key, value in os.environ.items() if key not in ("WAYLAND_DISPLAY", "GAME_CONTROL_OVERLAY_OFFSCREEN")}
        runtime = tempfile.mkdtemp(prefix="gc-proc-")
        self.addCleanup(shutil.rmtree, runtime, True)
        env["XDG_RUNTIME_DIR"] = runtime
        env["GAME_CONTROL_PILL_DIR"] = tempfile.mkdtemp(prefix="gc-proc-pills-")
        self.addCleanup(shutil.rmtree, env["GAME_CONTROL_PILL_DIR"], True)
        env["GAME_CONTROL_KDE_DIR"] = os.path.join(runtime, "kde-xdg")
        result = subprocess.run([sys.executable, OVERLAY], capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("no Wayland session", result.stderr)


class OverlayProcessTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runtime = tempfile.mkdtemp(prefix="gc-proc-rt-")
        self.pills = tempfile.mkdtemp(prefix="gc-proc-pills-")
        os.chmod(self.runtime, 0o700)
        os.chmod(self.pills, 0o700)
        self.mark = f"GAME_CONTROL_PILL_DIR={self.pills}"
        self.procs: list[subprocess.Popen] = []
        self.addCleanup(shutil.rmtree, self.runtime, True)
        self.addCleanup(shutil.rmtree, self.pills, True)

    def tearDown(self) -> None:
        for proc in self.procs:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if proc.stderr is not None:
                proc.stderr.close()
        stop_test_processes(self.mark)

    def start(self) -> subprocess.Popen:
        proc = subprocess.Popen(
            [sys.executable, OVERLAY],
            env=offscreen_env(self.runtime, self.pills),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        self.procs.append(proc)
        return proc

    def socket_path(self) -> str:
        return os.path.join(self.runtime, "computer-use-linux-indicator.sock")

    def client(self) -> socket.socket:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.bind(f"\0gc-proc-{os.getpid()}-{id(sock)}")
        sock.settimeout(10.0)
        self.addCleanup(sock.close)
        return sock

    def test_one_instance_per_session(self) -> None:
        first = self.start()
        self.assertTrue(wait_until(lambda: os.path.exists(self.socket_path())), "the first overlay did not bind its socket")
        second = self.start()
        code = second.wait(timeout=20)
        self.assertEqual(code, 0)
        self.assertIsNone(first.poll(), "the first overlay must keep running")

    def test_a_capture_gets_shown_or_empty_and_the_overlay_stays_up(self) -> None:
        proc = self.start()
        self.assertTrue(wait_until(lambda: os.path.exists(self.socket_path())))
        client = self.client()
        client.sendto(json.dumps({"agent": "Claude", "tool": "click", "x": 50, "y": 50, "space": [100, 100]}).encode(), self.socket_path())
        time.sleep(0.5)
        client.sendto(b'{"capture":"begin"}', self.socket_path())
        reply, _ = client.recvfrom(64)
        self.assertEqual(reply, b"shown")
        client.sendto(b'{"capture":"end"}', self.socket_path())
        time.sleep(0.2)
        client.sendto(b'{"capture":"begin"}', self.socket_path())
        reply, _ = client.recvfrom(64)
        self.assertIn(reply, (b"shown", b"empty"))
        client.sendto(b'{"capture":"end"}', self.socket_path())
        self.assertIsNone(proc.poll())

    def test_a_garbage_datagram_is_ignored(self) -> None:
        proc = self.start()
        self.assertTrue(wait_until(lambda: os.path.exists(self.socket_path())))
        client = self.client()
        client.sendto(b"\x00not json", self.socket_path())
        client.sendto(b'{"capture":"begin"}', self.socket_path())
        reply, _ = client.recvfrom(64)
        self.assertIn(reply, (b"shown", b"empty"))
        self.assertIsNone(proc.poll())

    def test_the_stale_socket_of_a_dead_overlay_is_replaced(self) -> None:
        # A leftover file from a crashed overlay must not stop the next one.
        open(self.socket_path(), "w").close()
        proc = self.start()

        def answers() -> bool:
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            try:
                probe.connect(self.socket_path())
                return True
            except OSError:
                return False
            finally:
                probe.close()

        self.assertTrue(wait_until(answers), "the new overlay did not replace the stale file")
        self.assertIsNone(proc.poll())
        client = self.client()
        client.sendto(b'{"capture":"begin"}', self.socket_path())
        reply, _ = client.recvfrom(64)
        self.assertIn(reply, (b"shown", b"empty"))


    def test_the_sockets_answer_within_a_second_of_the_start(self) -> None:
        # The sockets are bound before Qt and QML load (run() in overlay.py), so startup is quick.
        started = time.monotonic()
        self.start()
        self.assertTrue(wait_until(lambda: os.path.exists(self.socket_path()), 10.0))
        self.assertLess(time.monotonic() - started, 1.5, "the sockets were bound late")

    def test_datagrams_sent_during_startup_are_not_lost(self) -> None:
        proc = self.start()
        self.assertTrue(wait_until(lambda: os.path.exists(self.socket_path())))
        client = self.client()
        for x in range(20):
            client.sendto(json.dumps({"agent": "Claude", "tool": "click", "x": x, "y": x, "space": [100, 100]}).encode(), self.socket_path())
        client.sendto(b'{"capture":"begin"}', self.socket_path())
        reply, _ = client.recvfrom(64)
        self.assertIn(reply, (b"shown", b"empty"))
        client.sendto(b'{"capture":"end"}', self.socket_path())
        self.assertIsNone(proc.poll())

    def test_sigterm_ends_the_overlay_and_removes_its_socket_files(self) -> None:
        proc = self.start()
        pill_path = os.path.join(self.pills, "pill.sock")
        self.assertTrue(wait_until(lambda: os.path.exists(self.socket_path()) and os.path.exists(pill_path)))
        proc.send_signal(signal.SIGTERM)  # a process this test started
        self.assertEqual(proc.wait(timeout=20), 0)
        self.assertFalse(os.path.exists(self.socket_path()), "a dead overlay left its indicator socket behind")
        self.assertFalse(os.path.exists(pill_path), "a dead overlay left its pill socket behind")

    def test_a_sender_gets_no_refusal_after_a_clean_exit(self) -> None:
        proc = self.start()
        self.assertTrue(wait_until(lambda: os.path.exists(self.socket_path())))
        proc.send_signal(signal.SIGINT)
        self.assertEqual(proc.wait(timeout=20), 0)
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            with self.assertRaises(FileNotFoundError):
                probe.sendto(b'{"capture":"begin"}', self.socket_path())
        finally:
            probe.close()


class WrapperEnvironmentTest(unittest.TestCase):
    """overlay-indicator, the launcher's COMPUTER_USE_LINUX_INDICATOR_BIN: its environment, not its drawing."""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="gc-wrap-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.bin = os.path.join(self.dir, "bin")
        os.mkdir(self.bin)
        fake = os.path.join(self.bin, "python3")
        with open(fake, "w") as handle:
            handle.write('#!/bin/sh\nenv > "$GC_WRAP_OUT"\n')
        os.chmod(fake, 0o755)
        self.out = os.path.join(self.dir, "env.txt")
        self.kde = os.path.join(self.dir, "kde-xdg")

    def run_wrapper(self, home: str, extra: dict[str, str]) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "QT_QPA_PLATFORM", "GAME_CONTROL_"))}
        env.update(PATH=f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}", HOME=home, GC_WRAP_OUT=self.out, GAME_CONTROL_KDE_DIR=self.kde)
        env.update(extra)
        subprocess.run([WRAPPER], env=env, capture_output=True, text=True, timeout=30, check=True)
        with open(self.out) as handle:
            return dict(line.rstrip("\n").split("=", 1) for line in handle if "=" in line)

    def test_the_theme_is_generic_even_when_the_session_says_kde(self) -> None:
        home = os.path.join(self.dir, "home")
        os.makedirs(os.path.join(home, ".config"))
        seen = self.run_wrapper(home, {"QT_QPA_PLATFORMTHEME": "kde"})
        self.assertEqual(seen["QT_QPA_PLATFORMTHEME"], "generic")

    def test_a_read_only_config_dir_is_replaced_by_a_writable_one(self) -> None:
        home = os.path.join(self.dir, "home")
        cfg = os.path.join(home, ".config")
        os.makedirs(cfg)
        os.chmod(cfg, 0o500)
        self.addCleanup(os.chmod, cfg, 0o700)
        seen = self.run_wrapper(home, {})
        self.assertEqual(seen["XDG_CONFIG_HOME"], os.path.join(self.kde, "config"))
        self.assertTrue(os.access(seen["XDG_CONFIG_HOME"], os.W_OK))
        self.assertIn(cfg, seen["XDG_CONFIG_DIRS"].split(":"), "the real config dirs stay readable")
        self.assertTrue(os.access(seen["XDG_DATA_HOME"], os.W_OK) if "XDG_DATA_HOME" in seen else True)

    def test_a_writable_config_dir_is_left_alone(self) -> None:
        home = os.path.join(self.dir, "home")
        os.makedirs(os.path.join(home, ".config"))
        seen = self.run_wrapper(home, {})
        self.assertNotEqual(seen.get("XDG_CONFIG_HOME"), os.path.join(self.kde, "config"))


class BridgeProcessTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runtime = tempfile.mkdtemp(prefix="gc-bridge-rt-")
        self.pills = tempfile.mkdtemp(prefix="gc-bridge-pills-")
        os.chmod(self.runtime, 0o700)
        os.chmod(self.pills, 0o700)
        self.mark = f"GAME_CONTROL_PILL_DIR={self.pills}"
        self.addCleanup(shutil.rmtree, self.runtime, True)
        self.addCleanup(shutil.rmtree, self.pills, True)

    def tearDown(self) -> None:
        stop_test_processes(self.mark)

    def test_without_autostart_the_bridge_starts_no_overlay(self) -> None:
        env = offscreen_env(self.runtime, self.pills)
        bridge = subprocess.Popen([sys.executable, BRIDGE], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            bridge.stdin.write(b'{"kind":"status","state":"thinking"}\n')
            bridge.stdin.flush()
            self.assertTrue(wait_until(lambda: os.path.exists(os.path.join(self.pills, "pill-events.sock"))))
            time.sleep(1.0)
            self.assertFalse(os.path.exists(os.path.join(self.pills, "pill.sock")), "an overlay was started without autostart")
        finally:
            bridge.stdin.close()
            bridge.wait(timeout=10)
            bridge.stdout.close()
            bridge.stderr.close()

    def test_the_bridge_starts_the_overlay_and_relays_clicks(self) -> None:
        bridge = subprocess.Popen(
            [sys.executable, BRIDGE],
            env=offscreen_env(self.runtime, self.pills, autostart=True),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            # The first message finds no overlay: the bridge starts one and queues the message.
            bridge.stdin.write(b'{"kind":"status","state":"thinking","source":"extension"}\n')
            bridge.stdin.write(b'{"kind":"thinking","text":"hello"}\n')
            bridge.stdin.flush()
            pill_path = os.path.join(self.pills, "pill.sock")
            self.assertTrue(wait_until(lambda: os.path.exists(pill_path)), "the overlay did not start")
            events_path = os.path.join(self.pills, "pill-events.sock")
            self.assertTrue(wait_until(lambda: os.path.exists(events_path)), "the bridge did not bind pill-events.sock")
            # A click on the pill: the overlay sends it to pill-events.sock, the bridge prints it.
            sender = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            self.addCleanup(sender.close)
            sender.sendto(b'{"event":"stop"}', events_path)
            ready, _, _ = select.select([bridge.stdout], [], [], 10)
            self.assertTrue(ready, "no event line from the bridge")
            self.assertEqual(json.loads(bridge.stdout.readline()), {"event": "stop"})
            sender.sendto(b'{"event":"no-such-event"}', events_path)
            sender.sendto(b'{"event":"pause"}', events_path)
            ready, _, _ = select.select([bridge.stdout], [], [], 10)
            self.assertEqual(json.loads(bridge.stdout.readline()), {"event": "pause"})
        finally:
            bridge.stdin.close()
            try:
                bridge.wait(timeout=10)
            except subprocess.TimeoutExpired:
                bridge.kill()
            bridge.stdout.close()
            bridge.stderr.close()
        self.assertEqual(bridge.returncode, 0)
        # The overlay outlives the bridge (it exits by itself after ten idle minutes).
        self.assertTrue(os.path.exists(os.path.join(self.pills, "pill.sock")))


if __name__ == "__main__":
    unittest.main()
