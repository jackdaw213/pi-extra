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
from fixtures import agent_environment, make_agent_dir, new_root, patched_environ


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


if __name__ == "__main__":
    unittest.main()
