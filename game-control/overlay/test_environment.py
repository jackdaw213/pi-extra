"""The overlay's environment rules (paths.qt_environment) and its socket files (overlay.bind_sockets).

No Qt here: these run in any environment. Run with the rest of the suite from game-control/:
    python3 -m unittest discover -s overlay -v
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from paths import QT_THEME, qt_environment  # noqa: E402


class QtEnvironmentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="gc-env-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        self.base = os.path.join(self.root, "kde-xdg")

    def make_readonly(self, path: str) -> None:
        os.makedirs(path, exist_ok=True)
        os.chmod(path, 0o500)
        # Restore the mode before the temporary tree is removed.
        self.addCleanup(os.chmod, path, 0o700)

    def test_the_theme_is_forced_whatever_the_session_set(self) -> None:
        for before in ("kde", "KDE", "gtk3", ""):
            env = {"QT_QPA_PLATFORMTHEME": before, "GAME_CONTROL_KDE_DIR": self.base}
            qt_environment(env, self.home)
            self.assertEqual(env["QT_QPA_PLATFORMTHEME"], QT_THEME, before)
        self.assertEqual(QT_THEME, "generic")

    def test_a_read_only_config_dir_is_replaced_by_a_private_copy(self) -> None:
        cfg = os.path.join(self.home, ".config")
        self.make_readonly(cfg)
        env = {"GAME_CONTROL_KDE_DIR": self.base}
        qt_environment(env, self.home)
        self.assertEqual(env["XDG_CONFIG_HOME"], os.path.join(self.base, "config"))
        self.assertTrue(os.path.isdir(env["XDG_CONFIG_HOME"]))
        self.assertEqual(stat.S_IMODE(os.stat(env["XDG_CONFIG_HOME"]).st_mode), 0o700)
        self.assertTrue(env["XDG_CONFIG_DIRS"].startswith(cfg + ":"), env["XDG_CONFIG_DIRS"])

    def test_a_writable_config_dir_is_kept(self) -> None:
        os.makedirs(os.path.join(self.home, ".config"))
        env = {"GAME_CONTROL_KDE_DIR": self.base}
        qt_environment(env, self.home)
        self.assertNotIn("XDG_CONFIG_HOME", env)
        self.assertNotIn("XDG_CONFIG_DIRS", env)

    def test_an_explicit_xdg_config_home_is_the_one_checked(self) -> None:
        readonly = os.path.join(self.root, "ro-config")
        self.make_readonly(readonly)
        env = {"GAME_CONTROL_KDE_DIR": self.base, "XDG_CONFIG_HOME": readonly}
        qt_environment(env, self.home)
        self.assertEqual(env["XDG_CONFIG_HOME"], os.path.join(self.base, "config"))

    def test_read_only_data_and_state_dirs_are_replaced_too(self) -> None:
        data = os.path.join(self.home, ".local", "share")
        state = os.path.join(self.home, ".local", "state")
        self.make_readonly(data)
        self.make_readonly(state)
        env = {"GAME_CONTROL_KDE_DIR": self.base}
        qt_environment(env, self.home)
        self.assertEqual(env["XDG_DATA_HOME"], os.path.join(self.base, "data"))
        self.assertEqual(env["XDG_STATE_HOME"], os.path.join(self.base, "state"))

    def test_a_base_dir_that_cannot_be_created_does_not_stop_the_overlay(self) -> None:
        blocker = os.path.join(self.root, "a-file")
        open(blocker, "w").close()
        cfg = os.path.join(self.home, ".config")
        self.make_readonly(cfg)
        env = {"GAME_CONTROL_KDE_DIR": os.path.join(blocker, "under-a-file")}
        qt_environment(env, self.home)  # must not raise
        self.assertEqual(env["QT_QPA_PLATFORMTHEME"], QT_THEME)
        self.assertNotIn("XDG_CONFIG_HOME", env)


class SocketFileTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runtime = tempfile.mkdtemp(prefix="gc-sock-rt-")
        self.pills = tempfile.mkdtemp(prefix="gc-sock-pills-")
        os.chmod(self.runtime, 0o700)
        os.chmod(self.pills, 0o700)
        self.addCleanup(shutil.rmtree, self.runtime, True)
        self.addCleanup(shutil.rmtree, self.pills, True)

    def test_binding_creates_both_socket_files_and_unlink_removes_them(self) -> None:
        import overlay

        bound = overlay.bind_sockets(self.runtime, self.pills)
        self.addCleanup(bound.indicator.close)
        self.addCleanup(bound.pill.close)
        self.assertTrue(os.path.exists(bound.indicator_path))
        self.assertTrue(os.path.exists(bound.pill_path))
        bound.unlink()
        self.assertFalse(os.path.exists(bound.indicator_path))
        self.assertFalse(os.path.exists(bound.pill_path))

    def test_a_stale_file_from_a_dead_overlay_is_replaced(self) -> None:
        import overlay

        for path in (os.path.join(self.runtime, "computer-use-linux-indicator.sock"), os.path.join(self.pills, "pill.sock")):
            open(path, "w").close()
        bound = overlay.bind_sockets(self.runtime, self.pills)
        self.addCleanup(bound.indicator.close)
        self.addCleanup(bound.pill.close)
        self.assertTrue(os.path.exists(bound.indicator_path))

    def test_a_sender_gets_an_answer_from_a_bound_socket(self) -> None:
        import socket

        import overlay

        bound = overlay.bind_sockets(self.runtime, self.pills)
        self.addCleanup(bound.indicator.close)
        self.addCleanup(bound.pill.close)
        self.addCleanup(bound.unlink)
        sender = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(sender.close)
        sender.sendto(b'{"tool": "click", "x": 1, "y": 1}', bound.indicator_path)
        # The datagram waits in the kernel buffer until the loop reads it.
        self.assertEqual(bound.indicator.recv(4096), b'{"tool": "click", "x": 1, "y": 1}')


if __name__ == "__main__":
    unittest.main()
