"""The kde-agent command line against a real daemon process (agentd.py) with the fake Pi.

The CLI starts the daemon on the first command, as it does on the PC. Everything runs in a
temporary pill directory with the overlay off. No desktop input, no model.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import time
import unittest

import kde_agent
import pi_command
from fixtures import agent_environment, make_agent_dir, new_root, patched_environ, write_session


def wait_gone(path, timeout=5.0):
    end = time.monotonic() + timeout
    while os.path.exists(path) and time.monotonic() < end:
        time.sleep(0.05)


def run_cli(env, *argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = kde_agent.main(list(argv), env=env)
    return status, out.getvalue(), err.getvalue()


class CliTests(unittest.TestCase):
    def setUp(self):
        self.root = new_root()
        self.pill_dir = os.path.join(self.root, "pills")
        os.makedirs(self.pill_dir, mode=0o700)
        make_agent_dir(self.root)
        self.env = agent_environment(self.root, self.pill_dir)
        self.control = os.path.join(self.pill_dir, "agent.sock")

    def tearDown(self):
        if os.path.exists(self.control):
            kde_agent.request(self.control, {"cmd": "quit"}, timeout=5)
            wait_gone(self.control)
        shutil.rmtree(self.root, ignore_errors=True)

    def test_start_starts_the_daemon(self):
        self.assertFalse(os.path.exists(self.control))
        status, out, _err = run_cli(self.env, "start")
        self.assertEqual(status, 0)
        self.assertIn("running", out)
        self.assertEqual(json.loads(run_cli(self.env, "status")[1])["ok"], True)

    def test_ask_prints_the_answer_and_the_tools(self):
        status, out, err = run_cli(self.env, "ask", "2+2")
        self.assertEqual(status, 0)
        self.assertEqual(out.strip(), "4")
        self.assertNotIn("tools:", err)

    def test_ask_with_bash_names_the_tool_on_stderr(self):
        status, out, err = run_cli(self.env, "ask", "bash")
        self.assertEqual(status, 0)
        self.assertEqual(out.strip(), "There are 3 files.")
        self.assertIn("tools: bash", err)

    def test_ask_json_has_every_field(self):
        status, out, _err = run_cli(self.env, "ask", "--json", "2+2")
        result = json.loads(out)
        self.assertEqual(status, 0)
        self.assertEqual(set(result), {"ok", "question", "answer", "tools", "aborted", "error"})
        self.assertEqual(result["question"], "2+2")

    def test_a_model_error_is_an_exit_status_one(self):
        status, _out, err = run_cli(self.env, "ask", "error")
        self.assertEqual(status, 1)
        self.assertIn("boom from the model", err)

    def test_toggle_reports_the_field(self):
        self.assertEqual(run_cli(self.env, "toggle")[1].strip(), "kde-agent: ask field open")
        self.assertEqual(run_cli(self.env, "toggle")[1].strip(), "kde-agent: ask field closed")

    def test_commands_that_do_not_start_the_daemon_report_it_is_not_running(self):
        status, out, _err = run_cli(self.env, "stop")
        self.assertEqual(json.loads(out), {"ok": True, "stopped": False})
        self.assertFalse(os.path.exists(self.control), "stop must not start a daemon")
        status, out, _err = run_cli(self.env, "quit")
        self.assertEqual(json.loads(out)["quitting"], False)
        self.assertFalse(os.path.exists(self.control))

    def test_stop_and_new(self):
        self.assertEqual(json.loads(run_cli(self.env, "stop")[1])["stopped"], False)
        self.assertEqual(json.loads(run_cli(self.env, "new")[1])["ok"], True)

    def test_quit_stops_the_daemon(self):
        run_cli(self.env, "start")
        status, out, _err = run_cli(self.env, "quit")
        self.assertEqual(status, 0)
        self.assertTrue(json.loads(out)["quitting"])
        wait_gone(self.control)
        self.assertFalse(os.path.exists(self.control))

    def test_print_command_is_the_pi_bolt_rpc_line(self):
        # print-command reads the process environment (pi_command reads os.environ), as on the PC.
        with patched_environ({"PI_CODING_AGENT_DIR": os.path.join(self.root, "agent"), "KDE_AGENT_PI": "/opt/pi-test"}):
            status, out, _err = run_cli(self.env, "print-command")
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines()[0], "/opt/pi-test")
        self.assertIn("rpc", out.splitlines())

    def test_the_launcher_script_runs_the_same_cli(self):
        launcher = os.path.join(os.path.dirname(os.path.abspath(kde_agent.__file__)), "bin", "kde-agent")
        result = subprocess.run([launcher, "status"], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["ok"], True)



class ShotCliTests(unittest.TestCase):
    """`kde-agent shot`: a screenshot now, in the CLI's own process. No daemon. The fake spectacle takes no picture."""

    def setUp(self):
        self.root = new_root()
        self.pill_dir = os.path.join(self.root, "pills")
        os.makedirs(self.pill_dir, mode=0o700)
        make_agent_dir(self.root)
        self.env = agent_environment(self.root, self.pill_dir)
        self.control = os.path.join(self.pill_dir, "agent.sock")

    def tearDown(self):
        if os.path.exists(self.control):
            kde_agent.request(self.control, {"cmd": "quit"}, timeout=5)
            wait_gone(self.control)
        shutil.rmtree(self.root, ignore_errors=True)

    def spectacle_calls(self):
        path = self.env["FAKE_SPECTACLE_LOG"]
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def test_shot_prints_the_path_of_a_jpeg_in_the_shots_folder(self):
        status, out, err = run_cli(self.env, "shot")
        self.assertEqual(status, 0, err)
        path = out.strip()
        self.assertEqual(os.path.dirname(path), os.path.join(self.pill_dir, "shots"))
        self.assertRegex(os.path.basename(path), r"^shot-\d+\.jpg$")
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(self.spectacle_calls()[0]["argv"][3], "-a", "the focused window")

    def test_shot_monitor_takes_the_monitor_under_the_cursor(self):
        status, out, _err = run_cli(self.env, "shot", "--monitor")
        self.assertEqual(status, 0)
        self.assertTrue(os.path.isfile(out.strip()))
        self.assertEqual(self.spectacle_calls()[0]["argv"][3], "-m")

    def test_shot_needs_no_daemon(self):
        run_cli(self.env, "shot")
        self.assertFalse(os.path.exists(self.control), "shot must not start the daemon")

    def test_a_failed_shot_exits_one_with_the_reason_and_prints_no_path(self):
        self.env["FAKE_SPECTACLE_MODE"] = "fail"
        status, out, err = run_cli(self.env, "shot")
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.strip(), "kde-agent: the screenshot failed (exit 3): spectacle: no display")

    def test_the_help_lists_shot(self):
        self.assertIn("shot", kde_agent.build_parser().format_help())
        self.assertIn("kde-agent shot [--monitor]", kde_agent.__doc__)


class ConversationCliTests(unittest.TestCase):
    """sessions, resume and terminal, against a real daemon with the fake Pi (and the fake terminal)."""

    def setUp(self):
        self.root = new_root()
        self.pill_dir = os.path.join(self.root, "pills")
        os.makedirs(self.pill_dir, mode=0o700)
        make_agent_dir(self.root)
        self.env = agent_environment(self.root, self.pill_dir)
        self.control = os.path.join(self.pill_dir, "agent.sock")
        self.sessions = pi_command.session_dir(self.env["KDE_AGENT_HOME"])

    def tearDown(self):
        if os.path.exists(self.control):
            kde_agent.request(self.control, {"cmd": "quit"}, timeout=5)
            wait_gone(self.control)
        shutil.rmtree(self.root, ignore_errors=True)

    def test_sessions_lists_the_conversations_newest_first(self):
        write_session(self.sessions, "aa11aa11-0000", ["nether portal"], name="Nether portal", age=600)
        write_session(self.sessions, "bb22bb22-0000", ["redstone"], name="Redstone clock", age=60)
        status, out, _err = run_cli(self.env, "sessions")
        self.assertEqual(status, 0)
        lines = out.splitlines()
        self.assertEqual(lines[0], "kde-agent: recent conversations, newest first (* is the current one):")
        self.assertTrue(lines[1].startswith("  bb22bb22  "), lines[1])
        self.assertTrue(lines[1].endswith("1 messages  Redstone clock") or lines[1].endswith("2 messages  Redstone clock"), lines[1])
        self.assertIn("Nether portal", lines[2])

    def test_sessions_json_has_the_fields_and_the_current_mark(self):
        write_session(self.sessions, "cc33cc33-0000", ["q"], name="Only one")
        status, out, _err = run_cli(self.env, "sessions", "--json")
        result = json.loads(out)
        self.assertEqual(status, 0)
        self.assertEqual(result["ok"], True)
        self.assertEqual(len(result["sessions"]), 1)
        self.assertEqual(set(result["sessions"][0]), {"id", "short", "name", "named", "last", "messages", "path", "current"})

    def test_sessions_with_none_says_so(self):
        self.assertIn("no conversations yet", run_cli(self.env, "sessions")[1])

    def test_resume_prints_the_switch(self):
        write_session(self.sessions, "dd44dd44-0000", ["nether portal"], name="Nether portal")
        status, out, err = run_cli(self.env, "resume", "nether")
        self.assertEqual(status, 0, err)
        self.assertEqual(out.strip(), 'kde-agent: back in the conversation "Nether portal" (dd44dd44).')

    def test_resume_of_an_ambiguous_name_is_an_error_that_lists_them(self):
        write_session(self.sessions, "ee55ee55-0000", ["q"], name="Portal plan")
        write_session(self.sessions, "ff66ff66-0000", ["q"], name="Portal build")
        status, out, err = run_cli(self.env, "resume", "portal")
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertIn("more than one conversation matches", err)
        self.assertIn("ee55ee55 Portal plan", err)
        self.assertIn("ff66ff66 Portal build", err)

    def test_terminal_records_the_launch_of_the_terminal_pi(self):
        write_session(self.sessions, "11aa11aa-0000", ["redstone clock"], name="Redstone clock")
        status, out, err = run_cli(self.env, "terminal", "redstone")
        self.assertEqual(status, 0, err)
        self.assertEqual(out.strip(), 'kde-agent: opening "Redstone clock" in the terminal.')
        path = os.path.join(self.sessions, "2026-12-13T10-00-00_11aa11aa-0000.jsonl")
        log = self.env["FAKE_TERMINAL_LOG"]
        end = time.monotonic() + 5
        while not os.path.exists(log) and time.monotonic() < end:  # the launcher runs on its own: wait for its record
            time.sleep(0.05)
        with open(log, encoding="utf-8") as handle:
            self.assertEqual(json.loads(handle.readline()), ["--session", path, "--home", self.env["KDE_AGENT_HOME"]])

    def test_terminal_without_a_conversation_is_an_error(self):
        status, _out, err = run_cli(self.env, "terminal")
        self.assertEqual(status, 1)
        self.assertIn("no conversation to continue yet", err)

    def test_the_help_lists_the_conversation_commands(self):
        text = kde_agent.build_parser().format_help()
        for word in ("sessions", "resume", "terminal", "new"):
            self.assertIn(word, text)
        self.assertIn("kde-agent sessions", kde_agent.__doc__)
        self.assertIn("kde-agent resume", kde_agent.__doc__)
        self.assertIn("kde-agent terminal", kde_agent.__doc__)



if __name__ == "__main__":
    unittest.main()
