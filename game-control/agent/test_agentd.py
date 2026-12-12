"""The daemon (agentd.py) with the fake Pi (fake_pi.py): real sockets, a real subprocess, a scratch pill dir.

Nothing reaches the desktop or the model. The pill directory is a temporary one; the overlay is off.
"""

import json
import os
import shutil
import threading
import time
import unittest

import agentd
import kde_agent
import pi_command
from fixtures import DaemonThread, PillCapture, agent_environment, make_agent_dir, new_root, patched_environ, send_event
from pill import PillTransport


def is_ask(message, state, text=None):
    return message.get("kind") == "ask" and message.get("state") == state and (text is None or message.get("text") == text)


class DaemonCase(unittest.TestCase):
    """One daemon per test: started on a thread with its control socket, stopped with quit."""

    def setUp(self):
        self.root = new_root()
        self.pill_dir = os.path.join(self.root, "pills")
        os.makedirs(self.pill_dir, mode=0o700)
        make_agent_dir(self.root)
        self.env = agent_environment(self.root, self.pill_dir)
        self.environ = patched_environ({k: self.env[k] for k in (
            "PI_CODING_AGENT_DIR", "KDE_AGENT_PI", "GAME_CONTROL_PILL_DIR", "GAME_CONTROL_STATE_DIR",
            "GAME_CONTROL_AGENT_HOME", "GAME_CONTROL_OVERLAY", "FAKE_PI_LOG")})
        self.environ.__enter__()
        self.capture = PillCapture(self.pill_dir)
        self.control = os.path.join(self.pill_dir, "agent.sock")
        self.transport = PillTransport(self.pill_dir, runtime=os.path.join(self.root, "runtime"), autostart=False, log_path=os.path.join(self.pill_dir, "overlay.log"))
        self.agent = agentd.Agent(self.env, self.transport, paths=pi_command.default_paths(agent_home=self.env["GAME_CONTROL_AGENT_HOME"]), log=lambda text: None)
        self.daemon = DaemonThread(self.agent).start()
        self.assertTrue(self.wait_ping(), "the control socket did not answer")

    def tearDown(self):
        if self.daemon.thread.is_alive():
            kde_agent.request(self.control, {"cmd": "quit"}, timeout=5)
            self.daemon.join(10)
        self.capture.close()
        self.environ.__exit__(None, None, None)
        shutil.rmtree(self.root, ignore_errors=True)

    def wait_ping(self, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if kde_agent.request(self.control, {"cmd": "ping"}, timeout=2):
                return True
            time.sleep(0.02)
        return False

    def wait_until(self, predicate, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def ask(self, text, timeout=20):
        return kde_agent.request(self.control, {"cmd": "ask", "text": text}, timeout=timeout)

    def fake_log(self):
        path = self.env["FAKE_PI_LOG"]
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]


class AskTests(DaemonCase):
    def test_a_question_is_answered_and_the_pill_shows_it(self):
        result = self.ask("2+2")
        self.assertEqual(result["ok"], True)
        self.assertEqual(result["answer"], "4")
        self.assertEqual(result["tools"], [])
        self.assertIsNone(result["error"])
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("state") == "done" for m in ms if m.get("kind") == "status")))
        kinds = [(m["kind"], m.get("state") or m.get("text")) for m in self.capture.messages]
        self.assertEqual(kinds[0], ("clear", None))
        self.assertTrue(is_ask(self.capture.messages[1], "answer", "2+2"))
        self.assertIn(("text", "4"), kinds)
        self.assertIn(("status", "done"), kinds)
        self.assertTrue(all(m.get("source") == "agent" for m in self.capture.messages))
        self.assertEqual(self.fake_log()[0]["message"], "2+2", "the question went to pi as a prompt")

    def test_a_bash_call_is_recorded_and_shown_as_a_step(self):
        result = self.ask("bash")
        self.assertEqual(result["tools"], ["bash"])
        self.assertEqual(result["answer"], "There are 3 files.")
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("text") == "bash: ls /tmp/x" for m in ms)))

    def test_a_desktop_script_shows_its_last_log_line(self):
        result = self.ask("desktop")
        self.assertEqual(result["tools"], ["desktop_script"])
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("text") == "desktop_script: KCalc" for m in ms)))
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("text") == "step two" for m in ms)))

    def test_thinking_is_not_streamed_to_the_pill_and_not_to_the_answer(self):
        # WP3b: the pill shows action steps, not the thinking stream. The answer is still the text.
        result = self.ask("thinking")
        self.assertEqual(result["answer"], "4")
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "status" and m.get("state") == "done" for m in ms)))
        self.assertFalse(any(m.get("kind") == "thinking" for m in self.capture.messages))

    def test_a_model_error_is_reported(self):
        result = self.ask("error")
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"], "boom from the model")
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "status" and m.get("state") == "error" for m in ms)))

    def test_an_extension_dialog_is_answered_with_cancelled(self):
        result = self.ask("ui")
        self.assertEqual(result["answer"], "after the dialog")
        answers = [r for r in self.fake_log() if r.get("type") == "extension_ui_response"]
        self.assertEqual(answers, [{"type": "extension_ui_response", "id": "ui-1", "cancelled": True}])

    def test_an_empty_question_is_refused(self):
        result = kde_agent.request(self.control, {"cmd": "ask", "text": "   "}, timeout=5)
        self.assertEqual(result["ok"], False)

    def test_a_second_question_while_one_runs_is_refused(self):
        first = {}
        worker = threading.Thread(target=lambda: first.update(self.ask("slow")), daemon=True)
        worker.start()
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("text") == "working on it " for m in ms)))
        second = self.ask("2+2")
        self.assertEqual(second["ok"], False)
        self.assertIn("still answering", second["error"])
        stop = kde_agent.request(self.control, {"cmd": "stop"}, timeout=5)
        self.assertEqual(stop["stopped"], True)
        worker.join(10)
        self.assertEqual(first["aborted"], True)
        self.assertEqual(first["ok"], False)
        self.assertTrue(any(r.get("type") == "abort" for r in self.fake_log()), "stop sent an abort to pi")

    def test_stop_when_idle_does_nothing(self):
        self.assertEqual(kde_agent.request(self.control, {"cmd": "stop"}, timeout=5)["stopped"], False)

    def test_a_new_session_clears_the_pill(self):
        self.ask("2+2")
        result = kde_agent.request(self.control, {"cmd": "new"}, timeout=5)
        self.assertEqual(result["ok"], True)
        self.assertTrue(any(r.get("type") == "new_session" for r in self.fake_log()))

    def test_new_is_refused_while_a_run_goes_on(self):
        worker = threading.Thread(target=lambda: self.ask("slow"), daemon=True)
        worker.start()
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("text") == "working on it " for m in ms)))
        self.assertEqual(kde_agent.request(self.control, {"cmd": "new"}, timeout=5)["ok"], False)
        kde_agent.request(self.control, {"cmd": "stop"}, timeout=5)
        worker.join(10)


class PillClickTests(DaemonCase):
    def test_an_ask_from_the_pill_starts_a_run_and_closes_the_field(self):
        self.agent.field_open = True
        send_event(self.pill_dir, {"event": "ask", "text": "2+2"})
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "text" and m.get("text") == "4" for m in ms)))
        self.assertFalse(self.agent.field_open)
        status = kde_agent.request(self.control, {"cmd": "status"}, timeout=5)
        self.assertEqual(status["busy"], False)
        self.assertEqual(status["field_open"], False)

    def test_ask_hide_from_the_pill_closes_the_field_state(self):
        kde_agent.request(self.control, {"cmd": "toggle"}, timeout=5)
        send_event(self.pill_dir, {"event": "ask_hide"})
        self.assertTrue(self.wait_until(lambda: kde_agent.request(self.control, {"cmd": "status"}, timeout=5)["field_open"] is False))

    def test_stop_from_the_pill_aborts_the_run(self):
        worker = {}
        thread = threading.Thread(target=lambda: worker.update(self.ask("slow")), daemon=True)
        thread.start()
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("text") == "working on it " for m in ms)))
        send_event(self.pill_dir, {"event": "stop"})
        thread.join(10)
        self.assertEqual(worker.get("aborted"), True)

    def test_pause_writes_the_takeover_flag_and_resume_removes_it(self):
        flag = os.path.join(self.env["GAME_CONTROL_STATE_DIR"], "pause")
        send_event(self.pill_dir, {"event": "pause"})
        self.assertTrue(self.wait_until(lambda: os.path.exists(flag)))
        send_event(self.pill_dir, {"event": "resume"})
        self.assertTrue(self.wait_until(lambda: not os.path.exists(flag)))



class ToggleTests(DaemonCase):
    def test_toggle_opens_and_closes_the_field(self):
        first = kde_agent.request(self.control, {"cmd": "toggle"}, timeout=5)
        self.assertEqual(first["field"], "open")
        self.assertTrue(self.capture.wait_for(lambda ms: any(is_ask(m, "open") for m in ms)))
        second = kde_agent.request(self.control, {"cmd": "toggle"}, timeout=5)
        self.assertEqual(second["field"], "closed")
        self.assertTrue(self.capture.wait_for(lambda ms: any(is_ask(m, "close") for m in ms)))


class StatusTests(DaemonCase):
    def test_status_reports_the_daemon(self):
        status = kde_agent.request(self.control, {"cmd": "status"}, timeout=5)
        self.assertEqual(status["ok"], True)
        self.assertEqual(status["busy"], False)
        self.assertEqual(status["pill_dir"], self.pill_dir)
        self.assertEqual(status["pi_running"], False, "pi starts with the first question, not before")

    def test_unknown_commands_are_refused(self):
        self.assertEqual(kde_agent.request(self.control, {"cmd": "dance"}, timeout=5)["ok"], False)

    def test_quit_removes_the_control_socket(self):
        result = kde_agent.request(self.control, {"cmd": "quit"}, timeout=5)
        self.assertEqual(result["quitting"], True)
        self.assertTrue(self.daemon.join(10))
        self.assertFalse(os.path.exists(self.control))


if __name__ == "__main__":
    unittest.main()
