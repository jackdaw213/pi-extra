"""Tests for install.sh and kde_install.py (the KDE agent's shortcut installer).

Every run of install.sh gets a scratch HOME, XDG_CONFIG_HOME, XDG_DATA_HOME and XDG_RUNTIME_DIR, and a PATH
that holds fake busctl, systemctl, kbuildsycoca6 and (in most tests) kwriteconfig6 stubs. The stubs record their
calls. The PATH has no other KDE tool, so no test touches the real desktop, the real D-Bus or the real systemd.
The one test that uses the real kwriteconfig6 writes only inside the scratch HOME.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import kde_install  # noqa: E402

INSTALL = os.path.join(HERE, "install.sh")
HELPER = os.path.join(HERE, "kde_install.py")
KDE_AGENT = os.path.join(HERE, "bin", "kde-agent")
# A game-control checkout leaves entries and a unit at that path; install.sh derives it from its own folder.
LEGACY_KDE_AGENT = os.path.join(os.path.dirname(os.path.dirname(HERE)), "game-control", "agent", "bin", "kde-agent")
DESKTOP_ID = "net.local.kde-agent-talk.desktop"
UNIT = "kde-agent.service"
TOOLS = [
    "bash", "sh", "python3", "cat", "cp", "mv", "rm", "mkdir", "dirname", "basename", "sed", "grep", "cmp",
    "chmod", "realpath", "mktemp", "tr", "env", "head", "tail", "cut", "sort", "wc", "date", "ls", "readlink",
    "stat", "uname", "touch",
]
META_SPACE = 268435488
META_SHIFT_T = 301989972

# A shape like the operator's kglobalshortcutsrc. "conflict" puts Meta+Space on the KWin script's action.
CONFIG_TEMPLATE = """[ActivityManager]
_k_friendly_name=Activity Manager
switch-to-activity-911fa710=none,none,Switch to activity "Default"

[kwin]
Mouse Tiler: Toggle Visibility={mouse_tiler_key},none,Mouse Tiler: Toggle Visibility
Window Restore=Meta+Backspace,Meta+Backspace,Restore Window
_k_friendly_name=KWin

[org.kde.konsole.desktop]
_k_friendly_name=Konsole
_launch=Meta+T
"""

STUB_BUSCTL = r'''
import json, os, sys
META_SPACE = 268435488
log_dir = os.environ["FAKE_LOG_DIR"]
args = sys.argv[1:]
with open(os.path.join(log_dir, "busctl.log"), "a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\n")
if os.environ.get("FAKE_BUS_DOWN") == "1":
    sys.stderr.write("The name org.kde.kglobalaccel was not provided by any .service files\n")
    sys.exit(1)
i = args.index("call")
method, signature = args[i + 4], args[i + 5]
rest = args[i + 6:]
def reply(data):
    print(json.dumps({"type": "x", "data": data}))
def seqs_from_args(values):
    count = int(values[0])
    out, pos = [], 1
    for _ in range(count):
        n = int(values[pos]); pos += 1
        out.append([int(v) for v in values[pos:pos + n]]); pos += n
    return out
if method == "doRegister":
    sys.exit(0)
# rest[0] is the count of the action id array ("4"), rest[1:5] the four strings, rest[5:] the sequences.
if method == "shortcutKeys":
    aid = rest[1:5]
    if os.environ.get("FAKE_LIVE_CONFLICT") == "1" and aid[0] == "kwin":
        reply([[[[META_SPACE, 0, 0, 0]]]])
    elif os.environ.get("FAKE_LOADED") == "1" and aid[0].endswith("kde-agent-talk.desktop"):
        # doRegister loaded the saved key for our action (FAKE_LOADED): the key is there, maybe inactive.
        reply([[[[META_SPACE, 0, 0, 0]]]])
    else:
        reply([[]])
    sys.exit(0)
if method == "setShortcutKeys":
    keys = seqs_from_args(rest[5:])
    if os.environ.get("FAKE_REFUSE") == "1":
        reply([[]])
    else:
        reply([[[s + [0] * (4 - len(s))] for s in keys]])
    sys.exit(0)
if method == "globalShortcutsByKey":
    if os.environ.get("FAKE_LIVE_CONFLICT") == "1":
        reply([[["Mouse Tiler: Toggle Visibility", "Mouse Tiler: Toggle Visibility", "kwin", "KWin", "default",
                 "Default Context", [META_SPACE], []]]])
    else:
        reply([[]])
    sys.exit(0)
if method == "unregister":
    reply([True])
    sys.exit(0)
sys.exit(0)
'''

STUB_SYSTEMCTL = r'''
import json, os, sys
with open(os.path.join(os.environ["FAKE_LOG_DIR"], "systemctl.log"), "a", encoding="utf-8") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\n")
'''

STUB_SYCOCA = r'''
import json, os, sys
with open(os.path.join(os.environ["FAKE_LOG_DIR"], "kbuildsycoca6.log"), "a", encoding="utf-8") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\n")
'''

# kwriteconfig6 stub: records its arguments and then does what kwriteconfig6 does, through the helper.
STUB_KWRITECONFIG = r'''
import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.path.join(os.environ["FAKE_LOG_DIR"], "kwriteconfig6.log"), "a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\n")
file_name, groups, key, value = None, [], None, None
i = 0
while i < len(args):
    arg = args[i]
    if arg == "--file":
        file_name = args[i + 1]; i += 2; continue
    if arg == "--group":
        groups.append(args[i + 1]); i += 2; continue
    if arg == "--key":
        key = args[i + 1]; i += 2; continue
    if arg == "--notify":
        i += 1; continue
    value = arg
    i += 1
result = subprocess.run([sys.executable, os.environ["FAKE_HELPER"], "kwrite", file_name, "/".join(groups), key, value])
sys.exit(result.returncode)
'''


def write_stub(path: str, body: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(f"#!{sys.executable}\n{body}")
    os.chmod(path, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def tree_snapshot(root: str) -> dict:
    result = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root)
            if os.path.isdir(full) and not os.path.islink(full):
                result[rel] = "<dir>"
            else:
                with open(full, "rb") as handle:
                    result[rel] = handle.read()
    return result


class InstallCase(unittest.TestCase):
    """A scratch HOME, stub tools first on PATH, and a helper that runs install.sh."""

    def setUp(self) -> None:
        self.base = tempfile.mkdtemp(prefix="kde-agent-install-")
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.home = os.path.join(self.base, "home")
        self.config_dir = os.path.join(self.home, ".config")
        self.data_dir = os.path.join(self.home, ".local", "share")
        self.apps = os.path.join(self.data_dir, "applications")
        self.units = os.path.join(self.config_dir, "systemd", "user")
        self.shortcuts = os.path.join(self.config_dir, "kglobalshortcutsrc")
        self.backup = self.shortcuts + ".kde-agent.bak"
        self.desktop = os.path.join(self.apps, DESKTOP_ID)
        self.unit_file = os.path.join(self.units, UNIT)
        self.runtime = os.path.join(self.base, "run")
        self.logs = os.path.join(self.base, "logs")
        self.stubs = os.path.join(self.base, "stubs")
        self.toolbin = os.path.join(self.base, "tools")
        for directory in (self.config_dir, self.apps, self.logs, self.stubs, self.toolbin):
            os.makedirs(directory, exist_ok=True)
        os.makedirs(self.runtime, mode=0o700)
        self.make_tools()
        self.make_stubs()

    def make_tools(self) -> None:
        """Symlinks to the basic tools only: no kwriteconfig6, busctl or systemctl in the scratch PATH."""
        for name in TOOLS:
            found = shutil.which(name)
            if found:
                os.symlink(found, os.path.join(self.toolbin, name))

    def make_stubs(self) -> None:
        write_stub(os.path.join(self.stubs, "busctl"), STUB_BUSCTL)
        write_stub(os.path.join(self.stubs, "systemctl"), STUB_SYSTEMCTL)
        write_stub(os.path.join(self.stubs, "kbuildsycoca6"), STUB_SYCOCA)
        self.add_kwriteconfig_stub()

    def add_kwriteconfig_stub(self) -> None:
        write_stub(os.path.join(self.stubs, "kwriteconfig6"), STUB_KWRITECONFIG)

    def remove_kwriteconfig_stub(self) -> None:
        os.unlink(os.path.join(self.stubs, "kwriteconfig6"))

    def env(self, **extra: str) -> dict:
        env = {
            "PATH": f"{self.stubs}:{self.toolbin}",
            "HOME": self.home,
            "XDG_CONFIG_HOME": self.config_dir,
            "XDG_DATA_HOME": self.data_dir,
            "XDG_RUNTIME_DIR": self.runtime,
            "XDG_CURRENT_DESKTOP": "KDE",
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={os.path.join(self.base, 'no-bus')}",
            "FAKE_LOG_DIR": self.logs,
            "FAKE_HELPER": HELPER,
            "LANG": "C.UTF-8",
        }
        env.update(extra)
        return env

    def run_install(self, *args: str, env: dict | None = None, script: str = INSTALL) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", script, *args],
            env=env if env is not None else self.env(),
            capture_output=True,
            text=True,
            timeout=120,
        )

    def write_config(self, mouse_tiler_key: str = "Ctrl+Alt+Y") -> None:
        with open(self.shortcuts, "w", encoding="utf-8") as handle:
            handle.write(CONFIG_TEMPLATE.format(mouse_tiler_key=mouse_tiler_key))

    def write_old_entry(self, name: str, exec_value: str, extra: str = "") -> str:
        path = os.path.join(self.apps, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(
                "[Desktop Entry]\n"
                f"Exec={exec_value}\n"
                "Name=KDE agent: ask\n"
                "NoDisplay=true\n"
                "StartupNotify=false\n"
                "Type=Application\n"
                "X-KDE-GlobalAccel-CommandShortcut=true\n"
                f"{extra}"
            )
        return path

    def calls(self, log_name: str) -> list:
        path = os.path.join(self.logs, log_name)
        if not os.path.exists(path):
            return []
        return [json.loads(line) for line in read_text(path).splitlines() if line.strip()]

    def busctl_methods(self) -> list:
        return [args[args.index("call") + 4] for args in self.calls("busctl.log") if "call" in args]

    def busctl_call(self, method: str) -> list:
        for args in self.calls("busctl.log"):
            if "call" in args and args[args.index("call") + 4] == method:
                return args
        return []


class FreshInstallTests(InstallCase):
    def test_fresh_install_writes_entry_and_binds_default_key(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        before = read_text(self.shortcuts)
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        desktop = read_text(self.desktop)
        self.assertIn("[Desktop Entry]\n", desktop)
        self.assertIn(f"Exec={KDE_AGENT} talk\n", desktop)
        self.assertIn("Name=KDE agent: talk\n", desktop)
        self.assertIn("X-KDE-GlobalAccel-CommandShortcut=true\n", desktop)
        self.assertIn("NoDisplay=true\n", desktop)

        config = read_text(self.shortcuts)
        self.assertIn("[services][net.local.kde-agent-talk.desktop]\n", config)
        self.assertIn("_launch=Meta+Space\n", config)
        self.assertIn("_k_friendly_name=KDE agent: talk\n", config)
        self.assertIn("Mouse Tiler: Toggle Visibility=Ctrl+Alt+Y,none,Mouse Tiler: Toggle Visibility\n", config)

        backup = read_text(self.backup)
        self.assertEqual(backup, before, "the backup holds the file as it was before this run")

        writes = self.calls("kwriteconfig6.log")
        self.assertIn(
            ["--file", self.shortcuts, "--group", "services", "--group", DESKTOP_ID,
             "--key", "_launch", "--notify", "Meta+Space"],
            writes,
        )
        self.assertEqual(self.calls("kbuildsycoca6.log"), [[]])
        self.assertIn("doRegister", self.busctl_methods())
        set_call = self.busctl_call("setShortcutKeys")
        self.assertIn(str(META_SPACE), set_call, "the key goes to kglobalaccel when doRegister did not load it")
        self.assertIn("kglobalaccel set Meta+Space", result.stdout)
        self.assertIn("active now", result.stdout)
        self.assertIn("Test: press Meta+Space", result.stdout)

    def test_the_key_is_set_with_set_present_and_no_autoloading(self) -> None:
        """Only SetPresent|NoAutoloading (2|4 = 6) makes the key active: NoAutoloading alone left it inactive."""
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        set_call = self.busctl_call("setShortcutKeys")
        self.assertEqual(set_call[-1], "6", "the flags argument is the last one of the call")
        self.assertEqual(set_call[set_call.index("setShortcutKeys") + 1:set_call.index("setShortcutKeys") + 3], ["asa(ai)u", "4"])

    def test_the_flags_are_sent_even_when_the_key_is_already_loaded(self) -> None:
        """doRegister loads the saved key. The early "already loaded" return used to skip the flags, so the key stayed inactive."""
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        result = self.run_install(env=self.env(FAKE_LOADED="1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        set_calls = [args for args in self.calls("busctl.log") if "setShortcutKeys" in args]
        self.assertEqual(len(set_calls), 1, "setShortcutKeys is called even when the key was loaded")
        self.assertEqual(set_calls[0][-1], "6")
        self.assertIn(str(META_SPACE), set_calls[0])
        self.assertIn("kglobalaccel has Meta+Space for KDE agent: talk; set it active", result.stdout)
        self.assertIn("active now", result.stdout)

    def test_no_shortcuts_file_is_created_and_no_backup(self) -> None:
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(os.path.exists(self.shortcuts))
        self.assertFalse(os.path.exists(self.backup))
        self.assertIn("_launch=Meta+Space\n", read_text(self.shortcuts))

    def test_without_kwriteconfig6_the_helper_writes_the_same_section(self) -> None:
        self.remove_kwriteconfig_stub()
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        result = self.run_install("--key", "Meta+Shift+T")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls("kwriteconfig6.log"), [])
        config = read_text(self.shortcuts)
        self.assertIn("[services][net.local.kde-agent-talk.desktop]\n_k_friendly_name=KDE agent: talk\n_launch=Meta+Shift+T\n", config)
        self.assertIn("Window Restore=Meta+Backspace,Meta+Backspace,Restore Window\n", config)

    @unittest.skipUnless(shutil.which("kwriteconfig6"), "kwriteconfig6 is not installed")
    def test_real_kwriteconfig6_writes_the_section(self) -> None:
        self.remove_kwriteconfig_stub()
        os.symlink(shutil.which("kwriteconfig6"), os.path.join(self.toolbin, "kwriteconfig6"))
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        result = self.run_install("--key", "Meta+Shift+T")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        config = read_text(self.shortcuts)
        self.assertIn("_launch=Meta+Shift+T\n", config)
        self.assertIn("[services][net.local.kde-agent-talk.desktop]\n", config)
        self.assertIn("Mouse Tiler: Toggle Visibility=Ctrl+Alt+Y,none,Mouse Tiler: Toggle Visibility\n", config)


class ConflictTests(InstallCase):
    def test_conflict_refused_names_the_action_and_changes_nothing(self) -> None:
        self.write_config(mouse_tiler_key="Meta+Space")
        before = tree_snapshot(self.home)
        result = self.run_install()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('Meta+Space is already bound to "Mouse Tiler: Toggle Visibility" (component kwin)', result.stderr)
        self.assertIn("--key", result.stderr)
        self.assertIn("--force", result.stderr)
        self.assertEqual(tree_snapshot(self.home), before)
        self.assertEqual(self.calls("busctl.log"), [])
        self.assertEqual(self.calls("kwriteconfig6.log"), [])

    def test_force_moves_the_key_and_keeps_a_backup(self) -> None:
        self.write_config(mouse_tiler_key="Meta+Space")
        before = read_text(self.shortcuts)
        env = self.env(FAKE_LIVE_CONFLICT="1")
        result = self.run_install("--force", env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        config = read_text(self.shortcuts)
        self.assertIn("Mouse Tiler: Toggle Visibility=none,none,Mouse Tiler: Toggle Visibility\n", config)
        self.assertIn("_launch=Meta+Space\n", config)
        self.assertEqual(read_text(self.backup), before)
        self.assertIn("--force: Meta+Space moves from", result.stdout + result.stderr)
        steal = self.busctl_call("setForeignShortcutKeys")
        self.assertEqual(steal[steal.index("setForeignShortcutKeys") + 2:], ["4", "kwin", "Mouse Tiler: Toggle Visibility",
                                                                              "KWin", "Mouse Tiler: Toggle Visibility", "0"])
        self.assertIn("took Meta+Space from Mouse Tiler: Toggle Visibility", result.stdout)

    def test_key_option_avoids_the_conflict(self) -> None:
        self.write_config(mouse_tiler_key="Meta+Space")
        result = self.run_install("--key", "Meta+Shift+T")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("_launch=Meta+Shift+T\n", read_text(self.shortcuts))
        self.assertIn("Mouse Tiler: Toggle Visibility=Meta+Space,none,Mouse Tiler: Toggle Visibility\n",
                      read_text(self.shortcuts))
        self.assertIn(str(META_SHIFT_T), self.busctl_call("setShortcutKeys"))

    def test_conflict_with_kconfig_escaped_tab_is_found_and_forced(self) -> None:
        """KConfig writes the tab between two keys as the two characters \\t (kwin does this for Alt+Tab)."""
        with open(self.shortcuts, "w", encoding="utf-8") as handle:
            handle.write(
                "[kwin]\n"
                "Walk Through Windows=Alt+Tab\\tMeta+Tab,Alt+Tab\\tMeta+Tab,Walk Through Windows\n"
            )
        refused = self.run_install("--key", "Alt+Tab")
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn('Alt+Tab is already bound to "Walk Through Windows" (component kwin)', refused.stderr)
        self.assertFalse(os.path.exists(self.desktop))

        forced = self.run_install("--key", "Alt+Tab", "--force")
        self.assertEqual(forced.returncode, 0, forced.stdout + forced.stderr)
        config = read_text(self.shortcuts)
        self.assertIn("Walk Through Windows=Meta+Tab,Alt+Tab\\tMeta+Tab,Walk Through Windows\n", config)
        self.assertIn("_launch=Alt+Tab\n", config)

    def test_key_option_accepts_the_equals_form(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        result = self.run_install("--key=Ctrl+Alt+F5")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("_launch=Ctrl+Alt+F5\n", read_text(self.shortcuts))

    def test_bad_key_is_a_usage_error(self) -> None:
        result = self.run_install("--key", "Meta+Nonsense")
        self.assertEqual(result.returncode, 2)
        self.assertIn("not a key", result.stderr)
        self.assertFalse(os.path.exists(self.desktop))

    def test_unknown_option_and_missing_value(self) -> None:
        self.assertEqual(self.run_install("--bogus").returncode, 2)
        self.assertEqual(self.run_install("--key").returncode, 2)
        self.assertEqual(self.run_install("--uninstall", "--force").returncode, 2)


class OldEntryTests(InstallCase):
    def test_old_entries_for_this_checkout_are_removed_and_printed(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        toggle = self.write_old_entry("net.local.kde-agent.desktop", f"{KDE_AGENT} toggle")
        talk2 = self.write_old_entry("net.local.kde-agent-2.desktop", f"{KDE_AGENT} talk")
        other = self.write_old_entry("other-tool.desktop", "/usr/bin/true")
        with open(self.shortcuts, "a", encoding="utf-8") as handle:
            handle.write("\n[services][net.local.kde-agent.desktop]\n_launch=Meta+Shift+K\n")
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(os.path.exists(toggle))
        self.assertFalse(os.path.exists(talk2))
        self.assertTrue(os.path.exists(other), "a desktop file for another program is left alone")
        self.assertIn(f"removed: {toggle}", result.stdout)
        self.assertIn(f"removed: {talk2}", result.stdout)
        config = read_text(self.shortcuts)
        self.assertNotIn("[services][net.local.kde-agent.desktop]", config)
        self.assertIn("[services][net.local.kde-agent-talk.desktop]", config)
        unregistered = [args for args in self.calls("busctl.log") if "unregister" in args]
        names = sorted(args[args.index("unregister") + 2] for args in unregistered)
        self.assertEqual(names, ["net.local.kde-agent-2.desktop", "net.local.kde-agent.desktop"])

    def test_entry_of_the_checkout_before_the_rename_is_removed(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        old = self.write_old_entry("net.local.kde-agent.desktop", f"{LEGACY_KDE_AGENT} talk")
        with open(self.shortcuts, "a", encoding="utf-8") as handle:
            handle.write("\n[services][net.local.kde-agent.desktop]\n_launch=Meta+Shift+K\n")
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(os.path.exists(old))
        self.assertIn(f"removed: {old}", result.stdout)
        self.assertNotIn("[services][net.local.kde-agent.desktop]", read_text(self.shortcuts))

    def test_old_entry_bound_to_the_key_does_not_block_the_install(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        self.write_old_entry("net.local.kde-agent.desktop", f"{KDE_AGENT} toggle")
        with open(self.shortcuts, "a", encoding="utf-8") as handle:
            handle.write("\n[services][net.local.kde-agent.desktop]\n_launch=Meta+Shift+T\n")
        result = self.run_install("--key", "Meta+Shift+T")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_exec_with_quotes_is_still_recognised(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        quoted = self.write_old_entry("net.local.kde-agent-3.desktop", f'"{KDE_AGENT}" toggle')
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(os.path.exists(quoted))

    def test_entry_for_another_checkout_is_left_alone(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        elsewhere = self.write_old_entry("net.local.kde-agent.desktop", "/nonexistent/kde-agent/agent/bin/kde-agent toggle")
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(os.path.exists(elsewhere))


class IdempotenceTests(InstallCase):
    def test_second_run_changes_nothing(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        self.write_old_entry("net.local.kde-agent.desktop", f"{KDE_AGENT} toggle")
        first = self.run_install("--autostart")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        after_first = tree_snapshot(self.home)
        writes_after_first = len(self.calls("kwriteconfig6.log"))
        second = self.run_install("--autostart")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(tree_snapshot(self.home), after_first)
        self.assertEqual(len(self.calls("kwriteconfig6.log")), writes_after_first, "no KConfig write on the second run")
        self.assertIn(f"unchanged: {self.desktop}", second.stdout)
        self.assertNotIn("removed:", second.stdout)
        self.assertIn("unchanged:", second.stdout)

    def test_second_run_after_conflict_force_is_stable(self) -> None:
        self.write_config(mouse_tiler_key="Meta+Space")
        self.assertEqual(self.run_install("--force").returncode, 0)
        after_first = tree_snapshot(self.home)
        second = self.run_install("--force")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(tree_snapshot(self.home), after_first)


class AutostartTests(InstallCase):
    def test_autostart_writes_unit_and_enables_it(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        result = self.run_install("--autostart")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        unit = read_text(self.unit_file)
        self.assertIn(f"ExecStart={KDE_AGENT} daemon\n", unit)
        self.assertIn("PartOf=graphical-session.target\n", unit)
        self.assertIn("After=graphical-session.target\n", unit)
        self.assertIn("WantedBy=graphical-session.target\n", unit)
        systemctl = self.calls("systemctl.log")
        self.assertIn(["--user", "daemon-reload"], systemctl)
        self.assertIn(["--user", "enable", "--now", UNIT], systemctl)

    def test_without_autostart_no_unit_and_no_systemctl(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(os.path.exists(self.unit_file))
        self.assertEqual(self.calls("systemctl.log"), [])
        self.assertIn("starts on the first key press", result.stdout)

    def write_unit(self, exec_path: str) -> None:
        os.makedirs(self.units, exist_ok=True)
        with open(self.unit_file, "w", encoding="utf-8") as handle:
            handle.write(f"[Unit]\nDescription=KDE agent daemon\n\n[Service]\nExecStart={exec_path} daemon\n")

    def test_legacy_unit_without_autostart_is_removed_and_disabled(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        self.write_unit(LEGACY_KDE_AGENT)
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(os.path.exists(self.unit_file))
        self.assertIn(f"old unit: {self.unit_file} runs {LEGACY_KDE_AGENT}", result.stdout)
        self.assertIn(["--user", "disable", "--now", UNIT], self.calls("systemctl.log"))

    def test_legacy_unit_with_autostart_points_at_this_checkout(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        self.write_unit(LEGACY_KDE_AGENT)
        result = self.run_install("--autostart")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        unit = read_text(self.unit_file)
        self.assertIn(f"ExecStart={KDE_AGENT} daemon\n", unit)
        self.assertNotIn(LEGACY_KDE_AGENT, unit)
        self.assertIn(["--user", "enable", "--now", UNIT], self.calls("systemctl.log"))

    def test_unit_of_another_checkout_is_left_alone(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        elsewhere = "/nonexistent/other/kde-agent/agent/bin/kde-agent"
        self.write_unit(elsewhere)
        result = self.run_install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"ExecStart={elsewhere} daemon", read_text(self.unit_file))
        self.assertEqual(self.calls("systemctl.log"), [])

    def test_unit_path_with_spaces_is_quoted(self) -> None:
        agent_copy = os.path.join(self.base, "my agent")
        os.makedirs(os.path.join(agent_copy, "bin"))
        shutil.copy(INSTALL, agent_copy)
        shutil.copy(HELPER, agent_copy)
        real = os.path.join(agent_copy, "bin", "kde-agent")
        shutil.copy(KDE_AGENT, real)
        os.chmod(real, 0o755)
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        result = self.run_install("--autostart", script=os.path.join(agent_copy, "install.sh"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f'ExecStart="{real}" daemon\n', read_text(self.unit_file))
        self.assertIn(f'Exec="{real}" talk\n', read_text(self.desktop))


class UninstallTests(InstallCase):
    def test_uninstall_removes_entry_of_the_checkout_before_the_rename(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        old = self.write_old_entry("net.local.kde-agent.desktop", f"{LEGACY_KDE_AGENT} talk")
        result = self.run_install("--uninstall")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(os.path.exists(old))

    def test_uninstall_removes_entry_section_unit_and_unregisters(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        self.write_old_entry("net.local.kde-agent-2.desktop", f"{KDE_AGENT} talk")
        self.assertEqual(self.run_install("--autostart").returncode, 0)
        self.assertTrue(os.path.exists(self.desktop))
        self.assertTrue(os.path.exists(self.unit_file))
        result = self.run_install("--uninstall")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(os.path.exists(self.desktop))
        self.assertFalse(os.path.exists(self.unit_file))
        self.assertFalse(os.path.exists(os.path.join(self.apps, "net.local.kde-agent-2.desktop")))
        config = read_text(self.shortcuts)
        self.assertNotIn("[services][net.local.kde-agent-talk.desktop]", config)
        self.assertIn("Mouse Tiler: Toggle Visibility=Ctrl+Alt+Y", config, "other actions are not touched")
        systemctl = self.calls("systemctl.log")
        self.assertIn(["--user", "disable", "--now", UNIT], systemctl)
        self.assertIn(["--user", "daemon-reload"], systemctl)
        names = [args[args.index("unregister") + 2] for args in self.calls("busctl.log") if "unregister" in args]
        self.assertIn(DESKTOP_ID, names)
        self.assertIn("removed:", result.stdout)

    def test_uninstall_twice_is_quiet_the_second_time(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        self.assertEqual(self.run_install().returncode, 0)
        self.assertEqual(self.run_install("--uninstall").returncode, 0)
        again = self.run_install("--uninstall")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("no kde-agent.service to remove", again.stdout)
        self.assertNotIn("removed:", again.stdout)


class DryRunTests(InstallCase):
    def setUpOldState(self) -> None:
        self.write_config(mouse_tiler_key="Meta+Space")
        self.write_old_entry("net.local.kde-agent.desktop", f"{KDE_AGENT} toggle")
        with open(self.shortcuts, "a", encoding="utf-8") as handle:
            handle.write("\n[services][net.local.kde-agent.desktop]\n_launch=Meta+Shift+K\n")

    def assert_no_side_effects(self, before: dict) -> None:
        self.assertEqual(tree_snapshot(self.home), before, "a dry run changes no file")
        for log in ("busctl.log", "systemctl.log", "kwriteconfig6.log", "kbuildsycoca6.log"):
            self.assertEqual(self.calls(log), [], f"a dry run runs no {log[:-4]}")

    def test_dry_run_install_with_autostart_changes_nothing_and_prints_every_write(self) -> None:
        self.setUpOldState()
        before = tree_snapshot(self.home)
        result = self.run_install("--dry-run", "--autostart", "--key", "Meta+Shift+T")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_no_side_effects(before)
        out = result.stdout
        self.assertIn(f"would write {self.desktop}:", out)
        self.assertIn(f"would write {self.unit_file}:", out)
        self.assertIn("would back up", out)
        self.assertIn("would run: kwriteconfig6", out)
        self.assertIn("would run: busctl", out)
        self.assertIn("setShortcutKeys", out)
        self.assertIn("would run: systemctl --user enable --now kde-agent.service", out)
        self.assertIn("would remove", out)
        self.assertIn("Dry run: nothing was changed", out)

    def test_dry_run_uninstall_changes_nothing(self) -> None:
        self.setUpOldState()
        self.assertEqual(self.run_install("--key", "Meta+Shift+T", "--autostart").returncode, 0)
        before = tree_snapshot(self.home)
        for name in os.listdir(self.logs):
            os.unlink(os.path.join(self.logs, name))
        result = self.run_install("--dry-run", "--uninstall")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(tree_snapshot(self.home), before)
        self.assertIn(f"would remove {self.desktop}", result.stdout)
        self.assertIn("would run: busctl", result.stdout)
        self.assertIn("would run: systemctl --user disable --now kde-agent.service", result.stdout)
        self.assertEqual(self.calls("busctl.log"), [])
        self.assertEqual(self.calls("systemctl.log"), [])

    def test_dry_run_conflict_still_refuses(self) -> None:
        self.write_config(mouse_tiler_key="Meta+Space")
        before = tree_snapshot(self.home)
        result = self.run_install("--dry-run")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(tree_snapshot(self.home), before)


class SessionTests(InstallCase):
    def test_not_a_kde_session_is_refused(self) -> None:
        env = self.env(XDG_CURRENT_DESKTOP="GNOME")
        result = self.run_install(env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("not a KDE Plasma session", result.stderr)
        self.assertFalse(os.path.exists(self.desktop))

    def test_kde_in_a_list_counts(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        env = self.env(XDG_CURRENT_DESKTOP="ubuntu:KDE")
        self.assertEqual(self.run_install(env=env).returncode, 0)

    def test_missing_kde_agent_is_refused(self) -> None:
        folder = os.path.join(self.base, "agent-without-bin")
        os.makedirs(folder)
        shutil.copy(INSTALL, folder)
        shutil.copy(HELPER, folder)
        result = self.run_install(script=os.path.join(folder, "install.sh"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("is missing or not executable", result.stderr)

    def test_help_prints_usage(self) -> None:
        result = self.run_install("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("--dry-run", result.stdout)
        self.assertIn("--force", result.stdout)


class KglobalaccelDownTests(InstallCase):
    def test_kglobalaccel_not_answering_leaves_the_file_for_next_login(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        result = self.run_install(env=self.env(FAKE_BUS_DOWN="1"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("_launch=Meta+Space\n", read_text(self.shortcuts))
        self.assertIn("takes effect at the next login", result.stdout)

    def test_key_refused_by_kglobalaccel_is_an_error(self) -> None:
        self.write_config(mouse_tiler_key="Ctrl+Alt+Y")
        result = self.run_install(env=self.env(FAKE_REFUSE="1"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("kglobalaccel kept Meta+Space", result.stderr)


class HelperTests(unittest.TestCase):
    """kde_install.py without the shell script."""

    def test_stale_desktops_matches_a_legacy_path_that_no_longer_exists(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            gone = "/nonexistent-repo/game-control/agent/bin/kde-agent"
            path = os.path.join(directory, "net.local.kde-agent.desktop")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(f"[Desktop Entry]\nExec={gone} talk\n")
            self.assertEqual(kde_install.stale_desktops(directory, KDE_AGENT, "", legacy=[gone]), [path])
            self.assertEqual(kde_install.stale_desktops(directory, KDE_AGENT, ""), [])

    def test_parse_key_spellings(self) -> None:
        self.assertEqual(kde_install.parse_key("Meta+Space"), ("Meta+Space", META_SPACE))
        self.assertEqual(kde_install.parse_key("super+space"), ("Meta+Space", META_SPACE))
        self.assertEqual(kde_install.parse_key("shift+meta+t"), ("Meta+Shift+T", META_SHIFT_T))
        self.assertEqual(kde_install.parse_key("Ctrl+Alt+Left"), ("Ctrl+Alt+Left", 0x0D000012))
        self.assertEqual(kde_install.parse_key("Meta+Ctrl+C"), ("Meta+Ctrl+C", 0x14000043))
        self.assertEqual(kde_install.parse_key("Ctrl+Alt+F5"), ("Ctrl+Alt+F5", 0x0D000034))
        self.assertIsNone(kde_install.parse_key("Meta+"))
        self.assertIsNone(kde_install.parse_key("Meta+Meta+A"))
        self.assertIsNone(kde_install.parse_key("Hyper+A"))
        self.assertIsNone(kde_install.parse_key("Meta+Frobnicate"))

    def test_conflicts_handle_tabs_none_and_metadata(self) -> None:
        text = (
            "[kwin]\n"
            "_k_friendly_name=KWin\n"
            "Multi=Ctrl+Alt+Q\tMeta+Space,none,Multi action, with a comma\n"
            "Off=none,Meta+Space,Default only\n"
            "[services][org.kde.konsole.desktop]\n"
            "_launch=Meta+Space\n"
            "[services][net.local.kde-agent-talk.desktop]\n"
            "_launch=Meta+Space\n"
        ).splitlines()
        found = kde_install.find_conflicts(text, "Meta+Space", skip=["services/net.local.kde-agent-talk.desktop"])
        self.assertEqual(
            found,
            [
                (("kwin",), "Multi", "Multi action, with a comma"),
                (("services", "org.kde.konsole.desktop"), "_launch", "_launch"),
            ],
        )

    def test_the_shortcut_flags_are_set_present_and_no_autoloading(self) -> None:
        self.assertEqual(kde_install.SET_PRESENT, 2)
        self.assertEqual(kde_install.NO_AUTOLOADING, 4)
        self.assertEqual(kde_install.SHORTCUT_FLAGS, 6)

    def test_kconfig_escapes_round_trip(self) -> None:
        self.assertEqual(kde_install.kconfig_unescape("Alt+Tab\\tMeta+Tab"), "Alt+Tab\tMeta+Tab")
        self.assertEqual(kde_install.kconfig_unescape("a\\\\b\\s"), "a\\b ")
        self.assertEqual(kde_install.kconfig_escape("Ctrl+Alt+Q\tMeta+Space"), "Ctrl+Alt+Q\\tMeta+Space")
        self.assertEqual(kde_install.kconfig_escape("a\\b "), "a\\\\b\\s")
        for text in ["plain", "tab\there", "back\\slash", " lead and trail "]:
            self.assertEqual(kde_install.kconfig_unescape(kde_install.kconfig_escape(text)), text)

    def test_conflicts_and_unbind_read_escaped_tabs(self) -> None:
        lines = ["[kwin]", "Walk Through Windows=Alt+Tab\\tMeta+Tab,Alt+Tab\\tMeta+Tab,Walk Through Windows"]
        self.assertEqual(
            kde_install.find_conflicts(lines, "Alt+Tab", skip=[]),
            [(("kwin",), "Walk Through Windows", "Walk Through Windows")],
        )
        self.assertEqual(
            kde_install.unbind_value(lines, ("kwin",), "Walk Through Windows", "Alt+Tab"),
            "Meta+Tab,Alt+Tab\tMeta+Tab,Walk Through Windows",
        )

    def test_unbind_keeps_default_and_description(self) -> None:
        lines = ["[kwin]", "Multi=Ctrl+Alt+Q\tMeta+Space,Meta+Space,Multi, with comma", "Lone=Meta+Space,none,L"]
        self.assertEqual(kde_install.unbind_value(lines, ("kwin",), "Multi", "Meta+Space"),
                         "Ctrl+Alt+Q,Meta+Space,Multi, with comma")
        self.assertEqual(kde_install.unbind_value(lines, ("kwin",), "Lone", "Meta+Space"), "none,none,L")
        self.assertIsNone(kde_install.unbind_value(lines, ("kwin",), "Lone", "Meta+Shift+T"))

    def test_set_and_remove_group_round_trip(self) -> None:
        lines = ["[kwin]", "a=1", ""]
        kde_install.set_value(lines, ("services", "x.desktop"), "_launch", "Meta+Space")
        kde_install.set_value(lines, ("services", "x.desktop"), "_launch", "Meta+T")
        self.assertEqual(lines, ["[kwin]", "a=1", "", "[services][x.desktop]", "_launch=Meta+T"])
        removed, result = kde_install.remove_group(lines, ("services", "x.desktop"))
        self.assertTrue(removed)
        self.assertEqual(result, ["[kwin]", "a=1"])
        removed, _ = kde_install.remove_group(result, ("services", "x.desktop"))
        self.assertFalse(removed)

    def test_quoting(self) -> None:
        self.assertEqual(kde_install.quote_desktop("/usr/bin/kde-agent"), "/usr/bin/kde-agent")
        self.assertEqual(kde_install.quote_desktop("/a b/kde-agent"), '"/a b/kde-agent"')
        self.assertEqual(kde_install.quote_desktop('/a "b"/x%y'), '"/a \\"b\\"/x%%y"')
        self.assertEqual(kde_install.quote_unit("/a b/kde-agent"), '"/a b/kde-agent"')
        self.assertEqual(kde_install.quote_unit("/a$b/x"), '"/a$$b/x"')

    def test_stale_desktops_match_only_the_given_agent(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            agent = os.path.join(folder, "agent", "bin", "kde-agent")
            os.makedirs(os.path.dirname(agent))
            with open(agent, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\n")
            def write(name: str, exec_value: str) -> None:
                with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
                    handle.write(f"[Desktop Entry]\nExec={exec_value}\n")
            write("a.desktop", f"{agent} toggle")
            write("b.desktop", f'"{agent}" talk')
            write("c.desktop", "/usr/bin/other talk")
            write("d.desktop", f"{agent}-other talk")
            write("keep.desktop", f"{agent} talk")
            found = kde_install.stale_desktops(folder, agent, keep="keep.desktop")
            self.assertEqual([os.path.basename(p) for p in found], ["a.desktop", "b.desktop"])


if __name__ == "__main__":
    unittest.main()
