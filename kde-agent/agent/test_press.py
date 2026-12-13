"""The screenshots in the daemon: the monitor's picture at a key press (kept in memory), the Screen line, the model's
screenshot command (the press picture once, then a new one), the 60 s limit, the failures.

The daemon (agentd.Agent on a thread, GuideDaemonCase) with the fake Pi and the fake talk engine. The pictures come
from a fake grabber (FakeGrabber: a solid colour, no desktop) or, in the two tests that say so, from the fake
Spectacle (fake_spectacle.py). Nothing reaches KWin, the microphone or a model.
"""

import base64
import io
import json
import os
import threading
import time
import unittest
from unittest import mock

from PIL import Image

import agentd
import screen
from fixtures import send_event
from test_guide_daemon import GuideDaemonCase


def solid(width=64, height=32):
    """A grab of one colour (reddish), as KWin's RGBX8888 bytes."""
    return screen.Grab(width, height, width * 4, "RGBA", "RGBA", bytes([200, 30, 30, 0]) * (width * height), "kwin")


class FakeGrabber:
    """The daemon's grabber: records each mode asked, waits on `gate` when given, raises `error` when given."""

    def __init__(self, gate=None, error=None):
        self.gate = gate
        self.error = error
        self.modes = []
        self.grabs = []

    def __call__(self, mode):
        self.modes.append(mode)
        if self.gate is not None:
            self.gate.wait(20)
        if self.error is not None:
            raise screen.ScreenError(self.error)
        grab = solid()
        self.grabs.append(grab)
        return grab


def decoded(reply):
    return Image.open(io.BytesIO(base64.b64decode(reply["data"])))


class PressCase(GuideDaemonCase):
    def setUp(self):
        super().setUp()
        self.logs = []
        self.agent.log = self.logs.append
        self.gates = []

    def tearDown(self):
        for gate in self.gates:
            gate.set()  # a grab still blocked by a test ends, so its thread does not linger
        super().tearDown()

    def gate(self):
        gate = threading.Event()
        self.gates.append(gate)
        return gate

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
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def press_status(self):
        return self.send({"cmd": "status"})["press_shot"]

    def wait_for_press(self):
        return self.wait_until(lambda: self.press_status() is not None)

    def wait_for_grab_done(self):
        return self.wait_until(lambda: not self.send({"cmd": "status"})["shot_running"])

    def field_key(self):
        send_event(self.pill_dir, {"event": "ask_open"})

    def ask_in_thread(self, text="what is this?"):
        holder = {}
        worker = threading.Thread(target=lambda: holder.update(self.send({"cmd": "ask", "text": text}, timeout=20)))
        worker.start()
        return worker, holder

    def use_fake(self, **kwargs):
        grabber = FakeGrabber(**kwargs)
        self.agent.grabber = grabber
        return grabber


class KeyPressTests(PressCase):
    def test_a_talk_key_press_grabs_the_monitor_into_memory_and_names_it(self):
        grabber = self.use_fake()
        self.talk_text = "2+2"
        result = self.send({"cmd": "talk", "wav": None}, timeout=30)
        self.assertEqual((result["ok"], result["answer"], result["question"]), (True, "4", "2+2"))
        self.assertTrue(self.wait_for_press())
        self.assertEqual(grabber.modes, ["monitor"], "the whole monitor, not the window")
        self.assertEqual(self.pictures(), [], "no file: the picture is in memory")
        self.assertEqual(self.spectacle_calls(), [])
        self.assertEqual(self.send({"cmd": "status"})["press_shot"]["mode"], "monitor")
        prompt = self.last_prompt()
        self.assertRegex(prompt, r"Screen: a screenshot of the monitor from the key press \(\d+ s ago\) is held\. To see it, call the screenshot tool\.")
        self.assertNotIn(".jpg", prompt, "the prompt names no file")
        self.assertTrue(prompt.endswith("Operator says: 2+2"))

    def test_the_default_grab_takes_the_monitor_through_spectacle_in_memory(self):
        # No fake grabber: the daemon's own grab runs, and with KDE_AGENT_GRAB=spectacle that is the fake Spectacle.
        self.talk_text = "2+2"
        self.send({"cmd": "talk", "wav": None}, timeout=30)
        self.assertTrue(self.wait_for_press())
        calls = self.spectacle_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["argv"][:5], ["-i", "-b", "-n", "-m", "-o"], "the monitor flag, no window")
        self.assertEqual(self.pictures(), [], "Spectacle wrote its PNG into a temporary folder that is gone")

    def test_a_wav_take_is_not_a_key_press_and_takes_no_picture(self):
        grabber = self.use_fake()
        wav = os.path.join(self.root, "q.wav")
        with open(wav, "wb") as handle:
            handle.write(b"RIFF")
        result = self.send({"cmd": "talk", "wav": wav}, timeout=30)
        self.assertEqual(result["answer"], "4")
        self.assertEqual(grabber.modes, [])
        self.assertNotIn("Screen:", self.last_prompt())

    def test_the_last_key_press_replaces_the_picture_of_the_one_before(self):
        grabber = self.use_fake()
        self.talk_text = "2+2"
        self.send({"cmd": "talk", "wav": None}, timeout=30)
        self.wait_for_grab_done()
        self.send({"cmd": "talk", "wav": None}, timeout=30)
        self.assertTrue(self.wait_until(lambda: len(grabber.grabs) == 2))
        self.assertTrue(self.wait_until(lambda: self.agent.press_shot is not None and self.agent.press_shot["grab"] is grabber.grabs[1]))
        self.assertEqual(grabber.modes, ["monitor", "monitor"])

    def test_a_question_waits_for_a_press_picture_still_being_grabbed(self):
        gate = self.gate()
        self.use_fake(gate=gate)
        self.field_key()
        self.assertTrue(self.wait_until(lambda: self.send({"cmd": "status"})["shot_running"]))
        worker, holder = self.ask_in_thread()
        self.assertTrue(self.wait_until(lambda: self.agent.held_question is not None))
        started = time.monotonic()
        self.assertTrue(self.send({"cmd": "status"}, timeout=5)["busy"], "the answer is running: its question is held")
        self.assertLess(time.monotonic() - started, 1.0, "a status does not wait for the picture")
        gate.set()
        worker.join(20)
        self.assertEqual(holder["ok"], True)
        self.assertIn("is held. To see it", self.last_prompt(), "the question names the picture it waited for")

    def test_a_picture_that_takes_longer_than_the_wait_is_not_named(self):
        gate = self.gate()
        self.use_fake(gate=gate)
        self.field_key()
        self.assertTrue(self.wait_until(lambda: self.send({"cmd": "status"})["shot_running"]))
        started = time.monotonic()
        result = self.send({"cmd": "ask", "text": "what is this?"}, timeout=20)
        elapsed = time.monotonic() - started
        self.assertEqual(result["answer"], "you asked: what is this?")
        self.assertNotIn("Screen:", self.last_prompt(), "the question goes without the line after the wait")
        self.assertGreaterEqual(elapsed, agentd.PRESS_WAIT_S - 0.5)
        self.assertLess(elapsed, agentd.PRESS_WAIT_S + 2.0, "the wait is three seconds")

    def test_stop_while_the_question_waits_sends_nothing_to_the_agent(self):
        gate = self.gate()
        self.use_fake(gate=gate)
        self.field_key()
        self.assertTrue(self.wait_until(lambda: self.send({"cmd": "status"})["shot_running"]))
        worker, holder = self.ask_in_thread()
        self.assertTrue(self.wait_until(lambda: self.agent.held_question is not None))
        self.assertEqual(self.send({"cmd": "stop"})["stopped"], True)
        worker.join(20)
        self.assertEqual(holder["aborted"], True, "the answer ends as stopped")
        self.assertEqual(self.prompts_sent(), [], "the question never reached the agent")
        self.assertFalse(any(r.get("type") == "abort" for r in self.fake_pi_log()), "there was nothing to abort in Pi")

    def test_a_failed_grab_is_logged_and_the_question_goes_without_the_line(self):
        self.use_fake(error="KWin did not take the picture: no active window")
        self.field_key()
        result = self.send({"cmd": "ask", "text": "what is this?"}, timeout=20)
        self.assertEqual(result["ok"], True)
        self.assertNotIn("Screen:", self.last_prompt())
        self.assertIsNone(self.press_status())
        self.assertTrue(any("screenshot failed: KWin did not take the picture: no active window" in line for line in self.logs), self.logs)

    def test_when_kwin_fails_the_picture_comes_from_spectacle(self):
        env = {key: value for key, value in self.env.items() if key != "KDE_AGENT_GRAB"}
        def dead_bus(*args):
            raise RuntimeError("no bus")

        self.agent.grabber = lambda mode: screen.grab(mode, env=env, kwin=lambda m: screen.kwin_grab(m, call=dead_bus))
        self.field_key()
        self.assertTrue(self.wait_for_press())
        self.assertEqual(len(self.spectacle_calls()), 1, "the fake Spectacle took the picture")
        self.assertTrue(any("via spectacle" in line and "KWin did not work: KWin did not take the picture: no bus" in line for line in self.logs), self.logs)

    def test_the_switch_turns_the_key_press_pictures_off(self):
        grabber = self.use_fake()
        self.agent.press_shots_on = False
        self.field_key()
        self.talk_text = "2+2"
        self.send({"cmd": "talk", "wav": None}, timeout=30)
        result = self.send({"cmd": "ask", "text": "what is this?"}, timeout=20)
        self.assertEqual(result["ok"], True)
        self.assertEqual(grabber.modes, [])
        self.assertNotIn("Screen:", self.last_prompt())
        self.assertIsNone(self.press_status())

    def test_one_grab_at_a_time(self):
        gate = self.gate()
        grabber = self.use_fake(gate=gate)
        self.field_key()
        self.field_key()
        self.assertTrue(self.wait_until(lambda: self.send({"cmd": "status"})["shot_running"]))
        time.sleep(0.2)
        self.assertEqual(grabber.modes, ["monitor"], "the second press came while the first ran: refused")
        gate.set()
        self.assertTrue(self.wait_for_press())

    def test_the_pi_child_is_told_where_the_socket_is(self):
        seen = {}
        spawn = self.agent._spawn_rpc

        def record(argv, cwd, env, stderr_path):
            seen.update(env)
            return spawn(argv, cwd, env, stderr_path)

        self.agent.rpc_factory = record
        self.send({"cmd": "ask", "text": "hello"}, timeout=20)
        self.assertEqual(seen.get("KDE_AGENT_SOCKET"), self.control)


class FieldAndToggleTests(PressCase):
    def test_a_click_that_opens_the_field_grabs_the_monitor(self):
        grabber = self.use_fake()
        self.field_key()
        self.assertTrue(self.wait_for_press())
        self.assertTrue(self.send({"cmd": "status"})["field_open"], "the daemon knows the field is open (ask_open)")
        self.assertEqual(grabber.modes, ["monitor"])

    def test_toggle_that_opens_the_field_grabs_and_closing_does_not(self):
        grabber = self.use_fake()
        self.assertEqual(self.send({"cmd": "toggle"})["field"], "open")
        self.assertTrue(self.wait_for_press())
        self.assertEqual(self.send({"cmd": "toggle"})["field"], "closed")
        time.sleep(0.3)
        self.assertEqual(grabber.modes, ["monitor"], "closing the field takes no picture")


class ScreenshotCommandTests(PressCase):
    def test_the_first_request_returns_the_press_picture_from_memory_and_discards_it(self):
        grabber = self.use_fake()
        self.field_key()
        self.assertTrue(self.wait_for_press())
        reply = self.send({"cmd": "screenshot", "mode": "window"}, timeout=20)
        self.assertEqual(reply["ok"], True, reply)
        self.assertEqual((reply["source"], reply["mode"], reply["mime"]), ("press", "monitor", "image/jpeg"))
        self.assertGreaterEqual(reply["age_s"], 0.0)
        self.assertLess(reply["age_s"], 5.0)
        self.assertEqual((reply["width"], reply["height"]), (64, 32))
        picture = decoded(reply)
        self.assertEqual(picture.format, "JPEG")
        self.assertGreater(picture.convert("RGB").getpixel((5, 5))[0], 150, "the picture is the one grabbed")
        self.assertIsNone(self.press_status(), "the first request took it: nothing is held")
        self.assertEqual(grabber.modes, ["monitor"], "no new grab for the held picture")

    def test_the_next_request_takes_a_new_picture_of_the_mode_asked(self):
        grabber = self.use_fake()
        self.field_key()
        self.assertTrue(self.wait_for_press())
        self.send({"cmd": "screenshot", "mode": "monitor"}, timeout=20)
        reply = self.send({"cmd": "screenshot", "mode": "window"}, timeout=20)
        self.assertEqual((reply["ok"], reply["source"], reply["mode"]), (True, "new", "window"))
        self.assertEqual(grabber.modes, ["monitor", "window"])

    def test_the_mode_passes_through_to_a_new_grab(self):
        grabber = self.use_fake()
        self.agent.press_shots_on = False
        monitor = self.send({"cmd": "screenshot", "mode": "monitor"}, timeout=20)
        window = self.send({"cmd": "screenshot", "mode": "window"}, timeout=20)
        self.assertEqual((monitor["source"], monitor["mode"]), ("new", "monitor"))
        self.assertEqual((window["source"], window["mode"]), ("new", "window"))
        self.assertEqual(grabber.modes, ["monitor", "window"])

    def test_the_default_mode_is_the_window(self):
        grabber = self.use_fake()
        self.agent.press_shots_on = False
        reply = self.send({"cmd": "screenshot"}, timeout=20)
        self.assertEqual((reply["ok"], reply["mode"]), (True, "window"))
        self.assertEqual(grabber.modes, ["window"])

    def test_an_unknown_mode_is_refused_before_any_grab(self):
        grabber = self.use_fake()
        reply = self.send({"cmd": "screenshot", "mode": "region"}, timeout=20)
        self.assertEqual(reply["ok"], False)
        self.assertIn("window or monitor", reply["error"])
        self.assertEqual(grabber.modes, [])

    def test_a_request_waits_for_the_press_picture_being_grabbed(self):
        gate = self.gate()
        grabber = self.use_fake(gate=gate)
        self.field_key()
        self.assertTrue(self.wait_until(lambda: self.send({"cmd": "status"})["shot_running"]))
        holder = {}
        worker = threading.Thread(target=lambda: holder.update(self.send({"cmd": "screenshot", "mode": "window"}, timeout=20)))
        worker.start()
        time.sleep(0.3)
        self.assertEqual(holder, {}, "the request waits")
        gate.set()
        worker.join(20)
        self.assertEqual((holder["ok"], holder["source"]), (True, "press"))
        self.assertEqual(grabber.modes, ["monitor"])

    def test_a_press_picture_older_than_60_seconds_is_not_served(self):
        grabber = self.use_fake()
        self.field_key()
        self.assertTrue(self.wait_for_press())
        self.agent.press_shot["mono"] -= agentd.PRESS_FRESH_S + 1
        reply = self.send({"cmd": "screenshot", "mode": "window"}, timeout=20)
        self.assertEqual((reply["ok"], reply["source"], reply["mode"]), (True, "new", "window"))
        self.assertEqual(grabber.modes, ["monitor", "window"])

    def test_a_press_picture_is_dropped_at_60_seconds_even_when_nobody_asks(self):
        self.use_fake()
        self.field_key()
        self.assertTrue(self.wait_for_press())
        self.agent.press_shot["mono"] -= agentd.PRESS_FRESH_S + 1
        self.assertTrue(self.wait_until(lambda: self.press_status() is None), "the daemon drops it on its own")

    def test_the_screen_line_stops_when_the_picture_is_fetched(self):
        self.use_fake()
        self.field_key()
        self.assertTrue(self.wait_for_press())
        self.send({"cmd": "ask", "text": "what is this?"}, timeout=20)
        self.assertIn("is held. To see it", self.last_prompt())
        self.send({"cmd": "screenshot"}, timeout=20)
        self.send({"cmd": "ask", "text": "and now?"}, timeout=20)
        self.assertNotIn("Screen:", self.last_prompt())

    def test_a_grab_that_does_not_finish_in_time_is_dropped_and_the_request_gets_a_new_one(self):
        gate = self.gate()
        grabber = self.use_fake(gate=gate)
        with mock.patch.object(agentd, "SHOT_KILL_S", 0.3):
            self.field_key()
            self.assertTrue(self.wait_until(lambda: self.send({"cmd": "status"})["shot_running"]))
            time.sleep(0.6)
            self.assertFalse(self.send({"cmd": "status"})["shot_running"], "the stuck grab is dropped")
        self.assertIsNone(self.press_status())
        gate.set()
        self.assertTrue(self.wait_until(lambda: self.logs and any("did not finish" in line for line in self.logs)))
        grabber.gate = None
        reply = self.send({"cmd": "screenshot", "mode": "window"}, timeout=20)
        self.assertEqual((reply["ok"], reply["source"]), (True, "new"))

    def test_status_reports_no_picture_before_any_press(self):
        status = self.send({"cmd": "status"})
        self.assertIsNone(status["press_shot"])
        self.assertFalse(status["shot_running"])

    def test_status_reports_the_held_picture_by_age_and_mode(self):
        self.use_fake()
        self.field_key()
        self.assertTrue(self.wait_for_press())
        status = self.send({"cmd": "status"})["press_shot"]
        self.assertEqual(status["mode"], "monitor")
        self.assertLess(status["age_s"], 5.0)


class FollowUpPressTests(PressCase):
    followup_setting = "on"

    def test_a_follow_up_take_grabs_the_monitor_too(self):
        grabber = self.use_fake()
        self.followup_script = [("silent", "")]
        self.talk_text = "2+2"
        result = self.send({"cmd": "talk", "wav": None}, timeout=30)
        self.assertEqual(result["answer"], "4")
        self.assertTrue(self.wait_until(lambda: len(self.takes) == 2), "the follow-up take started by itself")
        self.assertTrue(self.wait_until(lambda: len(grabber.modes) == 2), "one picture for the key press, one for the follow-up")
        self.assertEqual(grabber.modes, ["monitor", "monitor"])


class PressSettingTests(unittest.TestCase):
    def test_the_switch_reads_off_zero_false_and_no(self):
        self.assertTrue(agentd.press_shots_on({}))
        self.assertTrue(agentd.press_shots_on({"KDE_AGENT_PRESS_SHOT": "on"}))
        for value in ("off", " OFF ", "0", "false", "No"):
            self.assertFalse(agentd.press_shots_on({"KDE_AGENT_PRESS_SHOT": value}), value)

    def test_the_press_picture_is_held_for_60_seconds_and_no_longer(self):
        agent = agentd.Agent.__new__(agentd.Agent)
        agent.press_shot = None
        self.assertIsNone(agent.screen_line(), "no picture yet")
        agent.press_shot = {"grab": solid(), "mode": "monitor", "wall": 0.0, "mono": 1000.0}
        self.assertIn("(59 s ago)", agent.screen_line(now=1059.0))
        self.assertIn("(0 s ago)", agent.screen_line(now=1000.0))
        self.assertIsNone(agent.screen_line(now=1000.0 + agentd.PRESS_FRESH_S), "60 s or more is not named")
        self.assertIsNone(agent.press_age(now=999.0), "a picture from the future is not named")
        self.assertEqual(agentd.PRESS_FRESH_S, 60.0)


if __name__ == "__main__":
    unittest.main()
