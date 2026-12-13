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
from fixtures import DaemonThread, PillCapture, agent_environment, make_agent_dir, new_root, patched_environ, send_event, write_session
from pill import PillTransport


def is_ask(message, state, text=None):
    return message.get("kind") == "ask" and message.get("state") == state and (text is None or message.get("text") == text)


class DaemonCase(unittest.TestCase):
    """One daemon per test: started on a thread with its control socket, stopped with quit."""

    def extra_env(self):
        """Environment values of one test class (the daemon reads them at start)."""
        return None

    def setUp(self):
        self.root = new_root()
        self.pill_dir = os.path.join(self.root, "pills")
        os.makedirs(self.pill_dir, mode=0o700)
        make_agent_dir(self.root)
        self.env = agent_environment(self.root, self.pill_dir, extra=self.extra_env())
        self.environ = patched_environ({k: self.env[k] for k in (
            "PI_CODING_AGENT_DIR", "KDE_AGENT_PI", "KDE_AGENT_PILL_DIR", "KDE_AGENT_STATE_DIR",
            "KDE_AGENT_HOME", "KDE_AGENT_OVERLAY", "FAKE_PI_LOG")})
        self.environ.__enter__()
        self.capture = PillCapture(self.pill_dir)
        self.control = os.path.join(self.pill_dir, "agent.sock")
        self.transport = PillTransport(self.pill_dir, runtime=os.path.join(self.root, "runtime"), autostart=False, log_path=os.path.join(self.pill_dir, "overlay.log"))
        self.agent = agentd.Agent(self.env, self.transport, paths=pi_command.default_paths(agent_home=self.env["KDE_AGENT_HOME"]), log=lambda text: None)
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

    def request(self, payload, timeout=10):
        return kde_agent.request(self.control, payload, timeout=timeout)

    def sessions_dir(self):
        return pi_command.session_dir(self.env["KDE_AGENT_HOME"])

    def terminal_calls(self):
        path = self.env["FAKE_TERMINAL_LOG"]
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def current_file(self):
        return self.request({"cmd": "status"})["session"]["file"]

    def kinds(self, *names):
        """The fake Pi's commands of these types, in the order the daemon sent them (prompts by their question)."""
        out = []
        for record in self.fake_log():
            if record.get("type") in names:
                out.append(record["message"].rsplit("Operator says: ", 1)[-1] if record.get("type") == "prompt" else record["type"])
        return out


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
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("text") == "Listing files in x (tmp/)" for m in ms)))

    def test_a_desktop_script_shows_its_action_label(self):
        # The island shows the action label (design section 2); a successful run adds no end line.
        result = self.ask("desktop")
        self.assertEqual(result["tools"], ["desktop_script"])
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("text") == "Working in KCalc" for m in ms)))

    def test_a_remark_before_a_tool_call_reaches_the_pill_before_the_step(self):
        # The sentence a message writes before its tool call is a remark; the final answer (no tool call) is not.
        result = self.ask("remark")
        self.assertEqual(result["tools"], ["bash"])
        self.assertTrue(result["answer"].endswith("Second try worked."))
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "status" and m.get("state") == "done" for m in ms)))
        messages = self.capture.messages
        remarks = [i for i, m in enumerate(messages) if m.get("kind") == "remark"]
        steps = [i for i, m in enumerate(messages) if m.get("kind") == "step" and m.get("text") == "Listing files in x (tmp/)"]
        self.assertEqual([messages[i]["text"] for i in remarks], ["The stream failed, I try again."], "the thinking and the answer are not remarks")
        self.assertEqual(len(steps), 1)
        self.assertLess(remarks[0], steps[0], "the remark comes before the tool step it leads to")
        self.assertIs(messages[steps[0]].get("tool"), True, "the tool step counts toward Step N")
        self.assertFalse(any(m.get("kind") == "thinking" for m in messages))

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

    def test_quit_during_an_answer_aborts_it_first(self):
        worker = {}
        thread = threading.Thread(target=lambda: worker.update(self.ask("slow")), daemon=True)
        thread.start()
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("text") == "working on it " for m in ms)))
        self.assertEqual(kde_agent.request(self.control, {"cmd": "quit"}, timeout=5)["quitting"], True)
        thread.join(10)
        self.assertEqual(worker.get("aborted"), True, "the answer ends as aborted, not lost")
        self.assertTrue(self.daemon.join(10))
        self.assertTrue(any(r.get("type") == "abort" for r in self.fake_log()), "quit sent the abort to pi")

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
        flag = os.path.join(self.env["KDE_AGENT_STATE_DIR"], "pause")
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



class ConversationTests(DaemonCase):
    """Conversations: the session files, sessions, resume and terminal, the phrase that starts a new one."""

    def test_a_question_is_kept_in_a_session_file_and_the_daemon_knows_it(self):
        self.ask("2+2")
        self.assertTrue(self.wait_until(lambda: self.current_file() is not None))
        files = [os.path.join(self.sessions_dir(), name) for name in os.listdir(self.sessions_dir())]
        self.assertEqual(files, [self.current_file()])
        reply = self.request({"cmd": "sessions"})
        self.assertEqual(reply["ok"], True)
        self.assertEqual(len(reply["sessions"]), 1)
        row = reply["sessions"][0]
        self.assertEqual((row["name"], row["messages"], row["current"]), ("2+2", 2, True))
        self.assertEqual(row["short"], row["id"][:8])

    def test_sessions_lists_the_newest_fifteen_first(self):
        for index in range(17):
            write_session(self.sessions_dir(), f"{index:08x}-0000", [f"question {index}"], name=f"topic {index}", age=index * 100)
        reply = self.request({"cmd": "sessions"})
        names = [row["name"] for row in reply["sessions"]]
        self.assertEqual(len(names), 15)
        self.assertEqual(names[0], "topic 0")
        self.assertEqual(names[-1], "topic 14")
        self.assertIsNone(reply["current"], "no conversation is open yet")

    def test_resume_by_an_id_prefix_switches_and_the_next_question_goes_there(self):
        self.ask("2+2")
        target = write_session(self.sessions_dir(), "1111aaaa-0000", ["nether portal question"], name="Nether portal")
        reply = self.request({"cmd": "resume", "query": "1111aaaa"})
        self.assertEqual((reply["ok"], reply["switched"], reply["session"]["name"]), (True, True, "Nether portal"))
        self.assertEqual(self.current_file(), target)
        self.assertEqual(self.ask("3+3")["answer"], "you asked: 3+3")
        with open(target, encoding="utf-8") as handle:
            roles = [json.loads(line).get("message", {}).get("role") for line in handle if line.strip()]
        self.assertEqual(roles.count("user") + roles.count("assistant"), 4, "the answer went into the resumed conversation")

    def test_resume_by_words_of_the_name(self):
        write_session(self.sessions_dir(), "2222bbbb-0000", ["q"], name="Redstone clock")
        reply = self.request({"cmd": "resume", "query": "REDSTONE"})
        self.assertEqual(reply["ok"], True)
        self.assertEqual(reply["session"]["short"], "2222bbbb")

    def test_an_ambiguous_name_is_an_error_with_the_candidates(self):
        write_session(self.sessions_dir(), "aa11aa11-0000", ["q"], name="Portal plan")
        write_session(self.sessions_dir(), "bb22bb22-0000", ["q"], name="Portal build")
        reply = self.request({"cmd": "resume", "query": "portal"})
        self.assertEqual(reply["ok"], False)
        self.assertIn("more than one", reply["error"])
        self.assertEqual(sorted(row["short"] for row in reply["candidates"]), ["aa11aa11", "bb22bb22"])
        self.assertFalse(any(r.get("type") == "switch_session" for r in self.fake_log()))

    def test_no_match_is_an_error_that_lists_the_recent_ones(self):
        write_session(self.sessions_dir(), "cc33cc33-0000", ["q"], name="Redstone clock")
        reply = self.request({"cmd": "resume", "query": "zebra"})
        self.assertEqual(reply["ok"], False)
        self.assertIn("no conversation matches", reply["error"])
        self.assertEqual([row["name"] for row in reply["candidates"]], ["Redstone clock"])

    def test_resume_of_the_open_conversation_does_nothing(self):
        self.ask("2+2")
        self.assertTrue(self.wait_until(lambda: self.current_file() is not None))
        mine = self.request({"cmd": "sessions"})["sessions"][0]["short"]
        reply = self.request({"cmd": "resume", "query": mine})
        self.assertEqual((reply["ok"], reply["switched"]), (True, False))
        self.assertFalse(any(r.get("type") == "switch_session" for r in self.fake_log()))

    def test_a_resume_during_an_answer_waits_until_the_answer_has_settled(self):
        target = write_session(self.sessions_dir(), "dd44dd44-0000", ["redstone clock question"], name="Redstone clock")
        worker = {}
        thread = threading.Thread(target=lambda: worker.update(self.ask("slow")), daemon=True)
        thread.start()
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("text") == "working on it " for m in ms)))
        reply = self.request({"cmd": "resume", "query": "redstone"})
        self.assertEqual((reply["ok"], reply["deferred"], reply["switched"]), (True, True, False))
        self.assertEqual(self.request({"cmd": "status"})["deferred"], "resume")
        self.assertFalse(any(r.get("type") == "switch_session" for r in self.fake_log()), "the switch waits for the answer")
        self.assertEqual(self.request({"cmd": "stop"})["stopped"], True)
        thread.join(10)
        self.assertTrue(self.wait_until(lambda: any(r.get("type") == "switch_session" for r in self.fake_log())))
        order = [r.get("type") for r in self.fake_log() if r.get("type") in ("abort", "switch_session")]
        self.assertEqual(order, ["abort", "switch_session"])
        self.assertTrue(self.wait_until(lambda: self.current_file() == target))
        self.assertIsNone(self.request({"cmd": "status"})["deferred"])

    def test_terminal_opens_the_current_conversation_and_the_daemon_starts_a_new_one(self):
        self.ask("2+2")
        self.assertTrue(self.wait_until(lambda: self.current_file() is not None))
        current = self.current_file()
        reply = self.request({"cmd": "terminal"})
        self.assertEqual((reply["ok"], reply["terminal"], reply["path"]), (True, True, current))
        self.assertTrue(self.wait_until(lambda: self.terminal_calls()))
        argv = self.terminal_calls()[-1]
        self.assertEqual(argv, ["--session", current, "--home", self.env["KDE_AGENT_HOME"]])
        self.assertEqual(self.kinds("prompt", "new_session"), ["2+2", "new_session"])
        self.assertTrue(self.wait_until(lambda: self.current_file() is None), "the daemon no longer writes the handed file")

    def test_terminal_of_another_conversation_leaves_the_current_one_alone(self):
        self.ask("2+2")
        self.assertTrue(self.wait_until(lambda: self.current_file() is not None))
        current = self.current_file()
        other = write_session(self.sessions_dir(), "ee55ee55-0000", ["other question"], name="Other")
        reply = self.request({"cmd": "terminal", "query": "other"})
        self.assertEqual(reply["ok"], True)
        self.assertTrue(self.wait_until(lambda: self.terminal_calls()))
        self.assertIn(other, self.terminal_calls()[-1])
        self.assertFalse(any(r.get("type") == "new_session" for r in self.fake_log()))
        self.assertEqual(self.current_file(), current)

    def test_a_conversation_open_in_another_pi_is_not_resumed_or_handed_over(self):
        import subprocess
        import sys

        target = write_session(self.sessions_dir(), "ab12ab12-0000", ["open elsewhere"], name="Open elsewhere")
        terminal_pi = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "--session", target])
        self.addCleanup(lambda: (terminal_pi.kill(), terminal_pi.wait()))
        time.sleep(0.3)
        reply = self.request({"cmd": "resume", "query": "ab12ab12"})
        self.assertEqual(reply["ok"], False)
        self.assertIn("open in another Pi", reply["error"])
        reply = self.request({"cmd": "terminal", "query": "ab12ab12"})
        self.assertEqual(reply["ok"], False)
        self.assertIn("open in another Pi", reply["error"])
        self.assertFalse(os.path.exists(self.env["FAKE_TERMINAL_LOG"]), "no second terminal")
        self.assertFalse(any(r.get("type") == "switch_session" for r in self.fake_log()))

    def test_terminal_with_no_conversation_says_so(self):
        reply = self.request({"cmd": "terminal"})
        self.assertEqual(reply["ok"], False)
        self.assertIn("no conversation to continue yet", reply["error"])
        self.assertFalse(os.path.exists(self.env["FAKE_TERMINAL_LOG"]))

    def test_terminal_during_an_answer_waits_for_the_settle(self):
        worker = {}
        thread = threading.Thread(target=lambda: worker.update(self.ask("slow")), daemon=True)
        thread.start()
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("text") == "working on it " for m in ms)))
        reply = self.request({"cmd": "terminal"})
        self.assertEqual((reply["ok"], reply["deferred"]), (True, True))
        self.assertFalse(os.path.exists(self.env["FAKE_TERMINAL_LOG"]), "nothing opens while the answer runs")
        self.request({"cmd": "stop"})
        thread.join(10)
        self.assertTrue(self.wait_until(lambda: self.terminal_calls()))
        self.assertTrue(self.wait_until(lambda: self.current_file() is None))
        self.assertEqual(self.kinds("abort", "new_session"), ["abort", "new_session"])

    def test_a_question_that_starts_with_new_conversation_asks_the_rest_in_a_new_one(self):
        self.ask("2+2")
        result = self.ask("New conversation, what is 3+3?")
        self.assertEqual((result["ok"], result["answer"]), (True, "you asked: what is 3+3?"))
        self.assertEqual(self.kinds("prompt", "new_session", "prompt"), ["2+2", "new_session", "what is 3+3?"])

    def test_the_phrase_alone_only_resets_and_the_island_says_so(self):
        self.ask("2+2")
        result = self.ask("Okay, start over.")
        self.assertEqual((result["ok"], result["answer"], result["question"]), (True, "New conversation.", ""))
        self.assertEqual(self.kinds("prompt", "new_session"), ["2+2", "new_session"], "no model call for the reset")
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "text" and m.get("text") == agentd.NEW_CONVERSATION_READY for m in ms)))
        shown = [m for m in self.capture.drain() if m.get("kind") in ("clear", "ask", "text", "status")]
        tail = [(m["kind"], m.get("state"), m.get("text")) for m in shown[-4:]]
        self.assertEqual(tail, [
            ("clear", None, None),
            ("ask", "answer", agentd.NEW_CONVERSATION_TITLE),
            ("text", None, agentd.NEW_CONVERSATION_READY),
            ("status", "done", None),
        ], "the island shows the reset as a short answer, not a step on a hidden island")

    def test_status_reports_the_conversation(self):
        status = self.request({"cmd": "status"})
        self.assertEqual(status["session"], {"file": None, "name": None})
        self.assertIsNone(status["deferred"])


class IdleConversationTests(DaemonCase):
    def extra_env(self):
        return {"KDE_AGENT_IDLE_NEW_S": "0.4"}

    def test_a_question_after_a_pause_starts_a_new_conversation(self):
        self.ask("2+2")
        time.sleep(0.7)
        self.assertEqual(self.ask("3+3")["ok"], True)
        self.assertEqual(self.kinds("prompt", "new_session", "prompt"), ["2+2", "new_session", "3+3"])
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "step" and m.get("text") == "New conversation after a pause." for m in ms)))

    def test_a_follow_up_without_a_pause_stays_in_the_conversation(self):
        self.ask("2+2")
        self.ask("3+3")
        self.assertEqual(self.kinds("new_session"), [])

    def test_a_resumed_conversation_is_continued_by_the_next_question_however_late(self):
        self.ask("2+2")
        write_session(self.sessions_dir(), "ff66ff66-0000", ["old question"], name="Old one")
        self.assertEqual(self.request({"cmd": "resume", "query": "old one"})["switched"], True)
        time.sleep(0.7)
        self.assertEqual(self.ask("3+3")["ok"], True)
        self.assertEqual(self.kinds("new_session"), [], "the operator picked this conversation: it continues")

    def test_after_the_first_answer_in_a_resumed_conversation_the_pause_rule_applies_again(self):
        write_session(self.sessions_dir(), "ff77ff77-0000", ["old question"], name="Old one")
        self.assertEqual(self.request({"cmd": "resume", "query": "old one"})["switched"], True)
        self.ask("3+3")
        time.sleep(0.7)
        self.ask("4+4")
        self.assertEqual(self.kinds("new_session"), ["new_session"])


class IdleOffTests(DaemonCase):
    def extra_env(self):
        return {"KDE_AGENT_IDLE_NEW_S": "0"}

    def test_zero_turns_the_pause_rule_off(self):
        self.ask("2+2")
        time.sleep(0.5)
        self.ask("3+3")
        self.assertEqual(self.kinds("new_session"), [])


if __name__ == "__main__":
    unittest.main()
