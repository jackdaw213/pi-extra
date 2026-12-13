"""The screenshot at a key press, in the daemon: the triggers, the Screen line, the wait, the failures.

The daemon (agentd.Agent on a thread, GuideDaemonCase) with the fake Pi, the fake talk engine and the fake
spectacle (fake_spectacle.py, through KDE_AGENT_SPECTACLE). No desktop is captured, no microphone, no model.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from PIL import Image

import agentd
from fixtures import send_event
from test_guide_daemon import GuideDaemonCase


class PressCase(GuideDaemonCase):
    def last_prompt(self):
        prompts = [r["message"] for r in self.fake_pi_log() if r.get("type") == "prompt"]
        self.assertTrue(prompts, "no prompt reached the agent")
        return prompts[-1]

    def prompts_sent(self):
        return [r for r in self.fake_pi_log() if r.get("type") == "prompt"]

    def spectacle_calls(self):
        path = self.env["FAKE_SPECTACLE_LOG"]
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def shots_folder(self):
        return os.path.join(self.pill_dir, "shots")

    def pictures(self):
        folder = self.shots_folder()
        return sorted(name for name in os.listdir(folder)) if os.path.isdir(folder) else []

    def press_path(self):
        return self.send({"cmd": "status"})["press_shot"]

    def wait_for_press(self, count=1):
        return self.wait_until(lambda: self.press_path() is not None and len(self.spectacle_calls()) >= count)

    def field_key(self):
        send_event(self.pill_dir, {"event": "ask_open"})

    def pill_text(self, kind, state=None):
        return [m for m in self.capture.drain() if m.get("kind") == kind and (state is None or m.get("state") == state)]


class KeyPressTests(PressCase):
    def test_a_talk_key_press_takes_a_screenshot_and_the_question_names_it(self):
        self.talk_text = "2+2"
        result = self.send({"cmd": "talk", "wav": None}, timeout=30)
        self.assertEqual((result["ok"], result["answer"], result["question"]), (True, "4", "2+2"), "the island and the result keep the plain question")
        calls = self.spectacle_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["argv"][:5], ["-i", "-b", "-n", "-a", "-o"], "the active window, no notification")
        self.assertEqual(calls[0]["XDG_CONFIG_HOME"], os.path.join(self.root, "cache", "kde-agent", "spectacle-config"))
        names = self.pictures()
        self.assertEqual(len(names), 1)
        self.assertTrue(names[0].startswith("press-") and names[0].endswith(".jpg"), names)
        path = os.path.join(self.shots_folder(), names[0])
        self.assertEqual(self.press_path(), path)
        with Image.open(path) as picture:
            self.assertEqual((picture.format, picture.width), ("JPEG", 1920))
        prompt = self.last_prompt()
        self.assertIn(f"Screen: a screenshot of the focused window from the key press is at {path} (", prompt)
        self.assertIn("For a newer one, run: kde-agent shot.", prompt)
        self.assertTrue(prompt.endswith("Operator says: 2+2"))

    def test_a_wav_take_is_not_a_key_press_and_takes_no_screenshot(self):
        wav = os.path.join(self.root, "q.wav")
        with open(wav, "wb") as handle:
            handle.write(b"RIFF")
        result = self.send({"cmd": "talk", "wav": wav}, timeout=30)
        self.assertEqual(result["answer"], "4")
        self.assertEqual(self.spectacle_calls(), [])
        self.assertNotIn("Screen:", self.last_prompt())

    def test_the_last_key_press_is_the_one_a_question_names(self):
        self.talk_text = "2+2"
        self.send({"cmd": "talk", "wav": None}, timeout=30)
        first = self.press_path()
        self.send({"cmd": "talk", "wav": None}, timeout=30)
        second = self.press_path()
        self.assertNotEqual(first, second)
        self.assertEqual(len(self.spectacle_calls()), 2)
        self.assertIn(f"is at {second} (", self.last_prompt())
        self.assertTrue(os.path.isfile(first), "the older picture stays until the pruning keeps six")

    def test_the_question_waits_for_a_screenshot_still_being_taken(self):
        self.env["FAKE_SPECTACLE_MODE"] = "delay"
        self.env["FAKE_SPECTACLE_DELAY"] = "1"
        self.field_key()
        self.assertTrue(self.wait_until(lambda: self.send({"cmd": "status"})["shot_running"]), "the field's press started a screenshot")
        started = time.monotonic()
        result = self.send({"cmd": "ask", "text": "what is this?"}, timeout=20)
        elapsed = time.monotonic() - started
        self.assertEqual(result["ok"], True)
        self.assertIn("Screen: a screenshot of the focused window", self.last_prompt(), "the question named the picture it waited for")
        self.assertGreater(elapsed, 0.5, "the question waited for the picture")
        self.assertLess(elapsed, 2.5, "the picture was ready after about one second")

    def test_a_screenshot_that_takes_longer_than_the_wait_is_not_named_and_the_loop_goes_on(self):
        self.env["FAKE_SPECTACLE_MODE"] = "delay"
        self.env["FAKE_SPECTACLE_DELAY"] = "6"
        self.field_key()
        self.assertTrue(self.wait_until(lambda: self.send({"cmd": "status"})["shot_running"]))
        started = time.monotonic()
        result = self.send({"cmd": "ask", "text": "what is this?"}, timeout=20)
        elapsed = time.monotonic() - started
        self.assertEqual(result["answer"], "you asked: what is this?")
        self.assertNotIn("Screen:", self.last_prompt(), "the question goes without the line after the wait")
        self.assertGreaterEqual(elapsed, agentd.PRESS_WAIT_S - 0.5)
        self.assertLess(elapsed, agentd.PRESS_WAIT_S + 2.0, "the wait is three seconds, not the screenshot's six")

    def test_the_loop_answers_while_a_question_waits_for_its_screenshot(self):
        self.env["FAKE_SPECTACLE_MODE"] = "delay"
        self.env["FAKE_SPECTACLE_DELAY"] = "2"
        self.field_key()
        self.assertTrue(self.wait_until(lambda: self.send({"cmd": "status"})["shot_running"]))
        holder = {}
        worker = threading.Thread(target=lambda: holder.update(self.send({"cmd": "ask", "text": "what is this?"}, timeout=20)))
        worker.start()
        self.assertTrue(self.wait_until(lambda: self.agent.held_question is not None))
        started = time.monotonic()
        self.assertTrue(self.send({"cmd": "status"}, timeout=5)["busy"], "the answer is running (its question is held)")
        self.assertLess(time.monotonic() - started, 1.0, "a status does not wait for the screenshot")
        worker.join(20)
        self.assertEqual(holder["ok"], True)

    def test_stop_while_the_question_waits_sends_nothing_to_the_agent(self):
        self.env["FAKE_SPECTACLE_MODE"] = "delay"
        self.env["FAKE_SPECTACLE_DELAY"] = "2"
        self.field_key()
        self.assertTrue(self.wait_until(lambda: self.send({"cmd": "status"})["shot_running"]))
        holder = {}
        worker = threading.Thread(target=lambda: holder.update(self.send({"cmd": "ask", "text": "what is this?"}, timeout=20)))
        worker.start()
        self.assertTrue(self.wait_until(lambda: self.agent.held_question is not None))
        self.assertEqual(self.send({"cmd": "stop"})["stopped"], True)
        worker.join(20)
        self.assertEqual(holder["aborted"], True, "the answer ends as stopped")
        self.assertEqual(self.prompts_sent(), [], "the question never reached the agent")
        self.assertFalse(any(r.get("type") == "abort" for r in self.fake_pi_log()), "there was nothing to abort in Pi")

    def test_a_failed_screenshot_is_logged_and_the_question_goes_without_the_line(self):
        self.env["FAKE_SPECTACLE_MODE"] = "fail"
        self.field_key()
        result = self.send({"cmd": "ask", "text": "what is this?"}, timeout=20)
        self.assertEqual(result["ok"], True)
        self.assertNotIn("Screen:", self.last_prompt())
        self.assertEqual(self.press_path(), None)
        with open(os.path.join(self.pill_dir, "shot.log"), encoding="utf-8") as handle:
            self.assertIn("spectacle: no display", handle.read(), "the reason is in the log file, not on the island")

    def test_the_switch_turns_the_key_press_screenshots_off(self):
        self.agent.press_shots_on = False
        self.field_key()
        self.talk_text = "2+2"
        self.send({"cmd": "talk", "wav": None}, timeout=30)
        result = self.send({"cmd": "ask", "text": "what is this?"}, timeout=20)
        self.assertEqual(result["ok"], True)
        self.assertEqual(self.spectacle_calls(), [])
        self.assertNotIn("Screen:", self.last_prompt())


class FieldAndToggleTests(PressCase):
    def test_a_click_that_opens_the_field_takes_a_screenshot(self):
        self.field_key()
        self.assertTrue(self.wait_for_press(), "the field's press left a picture")
        status = self.send({"cmd": "status"})
        self.assertTrue(status["field_open"], "the daemon knows the field is open (ask_open)")
        self.assertEqual(status["press_shot"], os.path.join(self.shots_folder(), self.pictures()[0]))

    def test_toggle_that_opens_the_field_takes_a_screenshot_and_closing_does_not(self):
        self.assertEqual(self.send({"cmd": "toggle"})["field"], "open")
        self.assertTrue(self.wait_for_press())
        self.assertEqual(self.send({"cmd": "toggle"})["field"], "closed")
        time.sleep(0.3)
        self.assertEqual(len(self.spectacle_calls()), 1, "closing the field takes no picture")

    def test_one_screenshot_at_a_time(self):
        self.env["FAKE_SPECTACLE_MODE"] = "delay"
        self.env["FAKE_SPECTACLE_DELAY"] = "1"
        self.field_key()
        self.field_key()
        self.assertTrue(self.wait_for_press())
        time.sleep(0.2)
        self.assertEqual(len(self.spectacle_calls()), 1, "the second request came while the first ran: refused")

    def test_a_question_after_the_field_names_the_picture_of_the_field(self):
        self.field_key()
        self.assertTrue(self.wait_for_press())
        result = self.send({"cmd": "ask", "text": "what is this?"}, timeout=20)
        self.assertEqual(result["ok"], True)
        self.assertIn(f"is at {self.press_path()} (", self.last_prompt())

    def test_status_reports_no_picture_before_any_press(self):
        status = self.send({"cmd": "status"})
        self.assertIsNone(status["press_shot"])
        self.assertFalse(status["shot_running"])


class FollowUpPressTests(PressCase):
    followup_setting = "on"

    def test_a_follow_up_take_takes_a_screenshot_too(self):
        self.followup_script = [("silent", "")]
        self.talk_text = "2+2"
        result = self.send({"cmd": "talk", "wav": None}, timeout=30)
        self.assertEqual(result["answer"], "4")
        self.assertTrue(self.wait_until(lambda: len(self.takes) == 2), "the follow-up take started by itself")
        self.assertTrue(self.wait_until(lambda: len(self.spectacle_calls()) == 2), "one picture for the key press, one for the follow-up")


class PressSettingTests(unittest.TestCase):
    def test_the_switch_reads_off_zero_false_and_no(self):
        self.assertTrue(agentd.press_shots_on({}))
        self.assertTrue(agentd.press_shots_on({"KDE_AGENT_PRESS_SHOT": "on"}))
        for value in ("off", " OFF ", "0", "false", "No"):
            self.assertFalse(agentd.press_shots_on({"KDE_AGENT_PRESS_SHOT": value}), value)

    def test_a_screenshot_that_hangs_is_stopped_at_its_limit_and_names_nothing(self):
        # No daemon: the screenshot methods only, with a child that sleeps where spectacle would hang.
        agent = agentd.Agent.__new__(agentd.Agent)
        agent.directory = tempfile.mkdtemp(prefix="gc-press-")
        self.addCleanup(shutil.rmtree, agent.directory, True)
        agent.log = lambda text: None
        agent.run = None
        agent.rpc = None
        agent.held_question = None
        agent.press_shot = None
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.PIPE, start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        os.set_blocking(proc.stdout.fileno(), False)
        agent.shot = agentd.ShotRun("press", proc, "/nowhere.jpg", 0.0, 1000.0)
        agent.tick_shot(1000.0 + agentd.SHOT_KILL_S - 1)
        self.assertIsNotNone(agent.shot, "still within its limit")
        agent.tick_shot(1000.0 + agentd.SHOT_KILL_S + 1)
        self.assertIsNone(agent.shot)
        self.assertIsNotNone(proc.returncode, "the child is stopped")
        self.assertIsNone(agent.press_shot, "no picture: nothing is named")

    def test_the_screen_line_needs_a_fresh_picture_that_is_still_there(self):
        agent = agentd.Agent.__new__(agentd.Agent)
        agent.press_shot = None
        self.assertIsNone(agent.screen_line(), "no picture yet")
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agentd.py")  # any existing file
        agent.press_shot = {"path": path, "wall": 0.0, "mono": 1000.0}
        self.assertIn(f"is at {path} (119 s old)", agent.screen_line(now=1119.0))
        self.assertIn("(0 s old)", agent.screen_line(now=1000.0))
        self.assertIsNone(agent.screen_line(now=1000.0 + agentd.PRESS_FRESH_S), "120 s or more is not named")
        agent.press_shot = {"path": path + ".gone", "wall": 0.0, "mono": 1000.0}
        self.assertIsNone(agent.screen_line(now=1001.0), "a picture that is gone is not named")


if __name__ == "__main__":
    unittest.main()
