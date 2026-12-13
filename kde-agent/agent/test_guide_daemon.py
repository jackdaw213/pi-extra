"""The guide and the voice input in the daemon: cards, picture-in-picture, talk, memory, steps.

A real daemon thread (agentd.Agent) with the fake Pi (fake_pi.py) and the fake talk engine
(fake_talk.py). The pill directory is temporary and the overlay is off; the dry run keeps the
picture-in-picture from reaching any overlay. No microphone, no model, no network.
"""

import json
import os
import shutil
import sys
import threading
import time
import unittest

import agentd
import kde_agent
import pi_command
import talk
from fixtures import DaemonThread, PillCapture, agent_environment, make_agent_dir, new_root, patched_environ, send_event, write_session
from pill import PillTransport

FAKE_TALK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_talk.py")
PAGE_2 = "https://www.youtube.com/watch?v=mBHv5TieD-U"


def cards_payload(count=5):
    return [
        {
            "title": f"Nether portal guide {n}",
            "channel": f"channel {n}",
            "duration": f"{n}:30",
            "url": f"https://www.youtube.com/watch?v=vid{n:08d}"[:43],
            "thumb": f"https://i.ytimg.com/vi/vid{n:08d}/hq.jpg",
        }
        for n in range(1, count + 1)
    ]


class GuideDaemonCase(unittest.TestCase):
    # The follow-up take is off here, so the voice tests see no take after their answer. FollowUpTests turns it on.
    followup_setting = "off"

    def setUp(self):
        self.root = new_root()
        self.pill_dir = os.path.join(self.root, "pills")
        os.makedirs(self.pill_dir, mode=0o700)
        make_agent_dir(self.root)
        self.memory_path = os.path.join(self.root, "memory.json")
        self.env = agent_environment(self.root, self.pill_dir, extra={
            "KDE_AGENT_DRY_RUN": "1",
            "KDE_AGENT_MEMORY": self.memory_path,
            "KDE_AGENT_FOLLOWUP": self.followup_setting,
            "FAKE_TALK_LOG": os.path.join(self.root, "fake-talk.log"),
        })
        self.environ = patched_environ({k: self.env[k] for k in (
            "PI_CODING_AGENT_DIR", "KDE_AGENT_PI", "KDE_AGENT_PILL_DIR", "KDE_AGENT_STATE_DIR",
            "KDE_AGENT_HOME", "KDE_AGENT_OVERLAY", "FAKE_PI_LOG")})
        self.environ.__enter__()
        self.talk_mode = "text"
        self.talk_text = "2+2"
        # Each follow-up take takes the next (mode, text) of this list; an empty list means a silent take.
        self.followup_script = []
        self.takes = []
        self.capture = PillCapture(self.pill_dir)
        self.control = os.path.join(self.pill_dir, "agent.sock")
        self.transport = PillTransport(self.pill_dir, runtime=os.path.join(self.root, "runtime"), autostart=False,
                                       log_path=os.path.join(self.pill_dir, "overlay.log"))
        self.agent = agentd.Agent(
            self.env,
            self.transport,
            paths=pi_command.default_paths(agent_home=self.env["KDE_AGENT_HOME"]),
            log=lambda text: None,
            talk_factory=self.make_talk,
            talk_check=lambda env: [],
        )
        self.daemon = DaemonThread(self.agent).start()
        self.assertTrue(self.wait_ping(), "the control socket did not answer")

    def tearDown(self):
        if self.daemon.thread.is_alive():
            kde_agent.request(self.control, {"cmd": "quit"}, timeout=5)
            self.daemon.join(10)
        self.capture.close()
        self.environ.__exit__(None, None, None)
        shutil.rmtree(self.root, ignore_errors=True)

    def make_talk(self, env, wav, followup=False):
        argv = [sys.executable, FAKE_TALK]
        if wav:
            argv += ["--wav", wav]
        if followup:
            argv += ["--followup"]
        child = dict(env)
        if followup:
            mode, text = self.followup_script.pop(0) if self.followup_script else ("silent", "")
        else:
            mode, text = self.talk_mode, self.talk_text
        child["FAKE_TALK_MODE"] = mode
        child["FAKE_TALK_TEXT"] = text
        self.takes.append({"followup": followup, "wav": wav, "mode": mode})
        return talk.TalkSession(argv, child, os.path.join(self.pill_dir, "talk.log"))

    def wait_ping(self, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if kde_agent.request(self.control, {"cmd": "ping"}, timeout=2):
                return True
            time.sleep(0.02)
        return False

    def send(self, payload, timeout=20):
        return kde_agent.request(self.control, payload, timeout=timeout)

    def wait_until(self, predicate, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def pill_kinds(self, kind, state=None):
        self.capture.drain()
        return [m for m in self.capture.messages if m.get("kind") == kind and (state is None or m.get("state") == state)]

    def fake_pi_log(self):
        path = self.env["FAKE_PI_LOG"]
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]


class CardsTests(GuideDaemonCase):
    def test_cards_reach_the_pill_with_a_step_and_show_in_status(self):
        result = self.send({"cmd": "cards", "items": cards_payload(5)})
        self.assertEqual(result, {"ok": True, "count": 5})
        shown = self.capture.wait_for(lambda ms: any(m.get("kind") == "cards" and m.get("state") == "show" for m in ms))
        self.assertTrue(shown)
        message = self.pill_kinds("cards", "show")[-1]
        self.assertEqual([item["n"] for item in message["items"]], [1, 2, 3, 4, 5])
        self.assertEqual(message["items"][0]["title"], "Nether portal guide 1")
        self.assertNotIn("url", message["items"][0], "the overlay never gets the page URL")
        self.assertTrue(any(m.get("kind") == "step" and m.get("text", "").startswith("Found 5 videos") for m in self.capture.messages))
        status = self.send({"cmd": "status"})
        self.assertEqual(len(status["cards"]), 5)

    def test_bad_cards_are_refused_and_nothing_is_shown(self):
        result = self.send({"cmd": "cards", "items": [{"channel": "no title"}]})
        self.assertEqual(result["ok"], False)
        self.assertIn("title", result["error"])
        self.assertEqual(self.pill_kinds("cards"), [])

    def test_hide_clears_the_strip(self):
        self.send({"cmd": "cards", "items": cards_payload(2)})
        self.assertEqual(self.send({"cmd": "cards", "action": "hide"}), {"ok": True, "count": 0})
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "cards" and m.get("state") == "hide" for m in ms)))
        self.assertEqual(self.send({"cmd": "cards_get"})["items"], [])

    def test_cards_get_returns_the_full_cards_with_urls(self):
        self.send({"cmd": "cards", "items": cards_payload(3)})
        items = self.send({"cmd": "cards_get"})["items"]
        self.assertEqual(items[1]["url"], cards_payload(3)[1]["url"])


class PictureInPictureTests(GuideDaemonCase):
    def play(self, **extra):
        payload = {"cmd": "pip", "action": "play", "url": "https://rr1.googlevideo.com/videoplayback?id=abc", "source_url": PAGE_2, "title": "Portal video"}
        payload.update(extra)
        return self.send(payload)

    def test_play_is_recorded_and_not_sent_to_the_overlay_in_a_dry_run(self):
        result = self.play(corner="bl")
        self.assertEqual(result["ok"], True)
        self.assertEqual(result["pip"]["source_url"], PAGE_2)
        self.assertEqual(result["pip"]["corner"], "bl")
        self.assertEqual(self.pill_kinds("pip"), [], "dry run: nothing is sent to the overlay")
        self.assertEqual(self.send({"cmd": "status"})["pip"]["url"], "https://rr1.googlevideo.com/videoplayback?id=abc")

    def test_play_hides_the_cards_and_steps_say_what_opens(self):
        self.send({"cmd": "cards", "items": cards_payload(2)})
        self.play()
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "cards" and m.get("state") == "hide" for m in ms)))
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "step" and m.get("text") == "Opening picture-in-picture: Portal video" for m in ms)))
        self.assertEqual(self.send({"cmd": "cards_get"})["items"], [])

    def test_the_default_corner_is_bottom_right(self):
        self.assertEqual(self.play()["pip"]["corner"], "br")

    def test_a_play_request_needs_an_http_stream(self):
        result = self.send({"cmd": "pip", "action": "play", "url": "file:///etc/passwd"})
        self.assertEqual(result["ok"], False)
        self.assertIn("stream URL", result["error"])

    def test_pause_resume_corner_and_close(self):
        self.play()
        self.assertTrue(self.send({"cmd": "pip", "action": "pause"})["pip"]["paused"])
        self.assertFalse(self.send({"cmd": "pip", "action": "resume"})["pip"]["paused"])
        self.assertEqual(self.send({"cmd": "pip", "action": "corner", "corner": "tl"})["pip"]["corner"], "tl")
        self.assertIsNone(self.send({"cmd": "pip", "action": "close"})["pip"])
        self.assertEqual(self.send({"cmd": "pip", "action": "pause"})["ok"], False)

    def test_a_bad_corner_is_refused(self):
        self.play()
        self.assertEqual(self.send({"cmd": "pip", "action": "corner", "corner": "middle"})["ok"], False)

    def test_the_corner_default_comes_from_the_environment(self):
        self.env["KDE_AGENT_PIP_CORNER"] = "tr"
        self.agent.env = self.env
        self.assertEqual(self.play()["pip"]["corner"], "tr")


class PipStateTests(GuideDaemonCase):
    """The player's report (pill-events.sock, event "pip") moves the state: starting, then playing or error."""

    STREAM = "https://rr1.googlevideo.com/videoplayback?id=state"

    def play(self, url=None):
        return self.send({"cmd": "pip", "action": "play", "url": url or self.STREAM, "source_url": PAGE_2, "title": "Portal video"})

    def pip_status(self):
        return (self.send({"cmd": "status"}) or {}).get("pip") or {}

    def report(self, record):
        send_event(self.pill_dir, dict({"event": "pip"}, **record))

    def test_a_play_is_starting_until_the_player_reports(self):
        self.play()
        state = self.pip_status()
        self.assertEqual((state["status"], state["error"]), ("starting", ""))

    def test_the_playing_report_sets_playing(self):
        self.play()
        self.report({"state": "playing", "url": self.STREAM})
        self.assertTrue(self.wait_until(lambda: self.pip_status().get("status") == "playing"))
        self.assertEqual(self.pip_status()["error"], "")

    def test_a_report_without_a_url_applies_to_the_current_video(self):
        self.play()
        self.report({"state": "playing"})
        self.assertTrue(self.wait_until(lambda: self.pip_status().get("status") == "playing"))

    def test_the_error_report_keeps_its_text_and_shows_a_step(self):
        self.play()
        self.report({"state": "error", "text": "Could not open file", "url": self.STREAM})
        self.assertTrue(self.wait_until(lambda: self.pip_status().get("status") == "error"))
        state = self.pip_status()
        self.assertEqual(state["error"], "Could not open file")
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "step" and m.get("text") == "Picture-in-picture did not play: Could not open file" for m in ms)))

    def test_an_error_without_text_says_the_video_did_not_open(self):
        self.play()
        self.report({"state": "error"})
        self.assertTrue(self.wait_until(lambda: self.pip_status().get("status") == "error"))
        self.assertEqual(self.pip_status()["error"], "the video did not open")

    def test_a_report_about_another_stream_is_old_and_ignored(self):
        self.play()
        self.report({"state": "error", "text": "old video", "url": "https://rr1.googlevideo.com/videoplayback?id=old"})
        self.report({"state": "playing", "url": "https://rr1.googlevideo.com/videoplayback?id=old"})
        self.report({"state": "playing", "url": self.STREAM})  # the datagrams are read in order: the old ones came first
        self.assertTrue(self.wait_until(lambda: self.pip_status().get("status") == "playing"))
        self.assertEqual(self.pip_status()["error"], "", "the old error was not kept")

    def test_a_report_with_no_video_playing_is_ignored(self):
        self.report({"state": "playing"})
        self.report({"state": "error", "text": "x"})
        self.assertEqual(self.send({"cmd": "ping"})["ok"], True, "the daemon keeps running")
        self.assertIsNone(self.pip_status().get("status"))
        self.assertIsNone(self.send({"cmd": "status"})["pip"])

    def test_a_play_again_starts_again_and_a_close_forgets_the_video(self):
        self.play()
        self.report({"state": "error", "text": "boom", "url": self.STREAM})
        self.assertTrue(self.wait_until(lambda: self.pip_status().get("status") == "error"))
        self.play()
        self.assertEqual(self.pip_status()["status"], "starting", "the same stream is played again")
        self.report({"state": "playing", "url": self.STREAM})
        self.assertTrue(self.wait_until(lambda: self.pip_status().get("status") == "playing"))
        self.send({"cmd": "pip", "action": "pause"})
        self.assertEqual(self.pip_status()["status"], "playing", "a pause keeps the state")
        self.send({"cmd": "pip", "action": "close"})
        self.assertIsNone(self.send({"cmd": "status"})["pip"])
        self.report({"state": "playing", "url": self.STREAM})
        self.assertIsNone(self.send({"cmd": "status"})["pip"], "a report after close changes nothing")

    def test_the_state_is_in_status_for_the_cli_to_read(self):
        self.play()
        self.report({"state": "playing", "url": self.STREAM})
        self.assertTrue(self.wait_until(lambda: self.pip_status().get("status") == "playing"))
        status = self.send({"cmd": "status"})
        self.assertEqual(status["pip"]["status"], "playing")
        self.assertEqual(status["pip"]["url"], self.STREAM)


class PipSizeTests(GuideDaemonCase):
    """The player's width: 854 by default, changed by `pip size`, kept across videos, sent to the overlay."""

    def size(self, **request):
        return self.send(dict({"cmd": "pip", "action": "size"}, **request))

    def test_the_default_is_854_and_the_status_shows_it(self):
        self.assertEqual(self.send({"cmd": "status"})["pip_width"], 854)

    def test_the_environment_sets_the_start_width(self):
        env = dict(self.env, KDE_AGENT_PIP_WIDTH="1280")
        agent = agentd.Agent(env, self.transport, paths=pi_command.default_paths(agent_home=env["KDE_AGENT_HOME"]), log=lambda text: None)
        self.assertEqual(agent.pip_width, 1280)
        self.assertEqual(agentd.Agent(dict(env, KDE_AGENT_PIP_WIDTH="huge"), self.transport, log=lambda text: None).pip_width, 854)

    def test_bigger_and_smaller_step_by_a_quarter_of_the_width(self):
        result = self.size(step="bigger")
        self.assertEqual((result["ok"], result["width"], result["height"]), (True, 1068, 601))
        self.assertEqual(self.size(step="smaller")["width"], 854)
        self.assertEqual(self.send({"cmd": "status"})["pip_width"], 854)

    def test_a_width_or_a_word_sets_the_size_within_the_limits(self):
        self.assertEqual(self.size(width=1280)["width"], 1280)
        self.assertEqual(self.size(width=1600)["height"], 900)
        self.assertEqual(self.size(width=99999)["width"], 1920)
        self.assertEqual(self.size(width=1)["width"], 854)

    def test_a_request_with_no_size_is_refused(self):
        result = self.send({"cmd": "pip", "action": "size", "width": "wide"})
        self.assertEqual(result["ok"], False)
        self.assertIn("pip size takes", result["error"])

    def test_the_size_goes_to_the_overlay_and_the_next_video_keeps_it(self):
        self.agent.dry_run = False  # the dry run records only; this test reads what the overlay would get
        self.size(width=1280)
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "pip" and m.get("state") == "size" for m in ms)))
        self.assertEqual(self.pill_kinds("pip", "size")[-1]["width"], 1280)
        self.send({"cmd": "pip", "action": "play", "url": "https://rr1.googlevideo.com/videoplayback?id=size", "source_url": PAGE_2, "title": "T"})
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "pip" and m.get("state") == "play" for m in ms)))
        pip_messages = [m for m in self.capture.messages if m.get("kind") == "pip"]
        self.assertEqual([m["state"] for m in pip_messages[-2:]], ["size", "play"], "the size is sent with each play")
        self.assertEqual(pip_messages[-2]["width"], 1280)
        self.assertEqual(self.send({"cmd": "status"})["pip_width"], 1280)

    def test_a_size_message_has_a_step_for_the_island(self):
        self.size(width=1600)
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "step" and m.get("text") == "Picture-in-picture size: 1600 x 900" for m in ms)))


class TalkTests(GuideDaemonCase):
    def test_a_spoken_question_is_asked_and_answered(self):
        self.talk_text = "2+2"
        result = self.send({"cmd": "talk", "wav": None}, timeout=30)
        self.assertEqual(result["ok"], True)
        self.assertEqual(result["question"], "2+2")
        self.assertEqual(result["answer"], "4")
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "status" and m.get("state") == "listening" for m in ms)))
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "status" and m.get("state") == "transcribing" for m in ms)))
        self.assertTrue(any(m.get("kind") == "ask" and m.get("state") == "answer" and m.get("text") == "2+2" for m in self.capture.messages))

    def test_the_talk_command_passes_a_wav_to_the_engine(self):
        wav = os.path.join(self.root, "q.wav")
        with open(wav, "wb") as handle:
            handle.write(b"RIFF")
        result = self.send({"cmd": "talk", "wav": wav}, timeout=30)
        self.assertEqual(result["answer"], "4")
        with open(os.path.join(self.root, "fake-talk.log"), encoding="utf-8") as handle:
            self.assertIn(["--wav", wav], [json.loads(line) for line in handle])

    def test_a_missing_wav_is_refused_without_a_take(self):
        result = self.send({"cmd": "talk", "wav": os.path.join(self.root, "nope.wav")})
        self.assertEqual(result["ok"], False)
        self.assertIn("no such file", result["error"])

    def test_silence_gives_no_question(self):
        self.talk_mode = "silent"
        result = self.send({"cmd": "talk", "wav": None}, timeout=30)
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"], "no speech heard")
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "status" and m.get("text") == "I did not hear a question." for m in ms)))
        self.assertEqual(self.fake_pi_log(), [], "no question was sent to the agent")

    def test_an_engine_error_is_shown_and_answered(self):
        self.talk_mode = "error"
        result = self.send({"cmd": "talk", "wav": None}, timeout=30)
        self.assertEqual(result["ok"], False)
        self.assertIn("microphone is busy", result["error"])
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "status" and m.get("state") == "error" for m in ms)))

    def test_a_second_talk_ends_the_take_and_the_first_gets_the_answer(self):
        self.talk_mode = "hang"
        self.talk_text = "2+2"
        holder = {}

        def first():
            holder["result"] = self.send({"cmd": "talk", "wav": None}, timeout=40)

        worker = threading.Thread(target=first)
        worker.start()
        # The engine says "speech" once its signal handler is in place: only then does a second press count.
        self.assertTrue(self.wait_until(lambda: any(m.get("kind") == "status" and m.get("state") == "hearing" for m in self.capture.drain())))
        second = self.send({"cmd": "talk", "wav": None}, timeout=10)
        self.assertEqual(second, {"ok": True, "talk": "stopping"})
        worker.join(40)
        self.assertEqual(holder["result"]["answer"], "4")


class TalkKeyTests(GuideDaemonCase):
    """The one shortcut (`kde-agent talk`) in each state: idle, recording, answering, answered."""

    def talk_in_background(self, holder, timeout=40):
        worker = threading.Thread(target=lambda: holder.update(result=self.send({"cmd": "talk", "wav": None}, timeout=timeout)))
        worker.start()
        return worker

    def test_idle_press_shows_listening_at_once(self):
        # The time from the CLI call to the island's Listening state: the take starts and the pill hears of it.
        self.talk_mode = "hang"
        holder = {}
        started = time.monotonic()
        worker = self.talk_in_background(holder)
        listening = None
        end = time.monotonic() + 5.0
        while listening is None and time.monotonic() < end:
            self.capture.drain()
            found = [m for m in self.capture.messages if m.get("kind") == "status" and m.get("state") == "listening"]
            if found:
                listening = time.monotonic()
            else:
                time.sleep(0.005)
        self.assertIsNotNone(listening, "the island is told of the take")
        elapsed = listening - started
        self.assertLess(elapsed, 1.0, f"Listening came {elapsed:.3f} s after the press")
        self.send({"cmd": "talk", "wav": None})
        worker.join(40)
        self.assertEqual(holder["result"]["answer"], "4")

    def test_a_press_while_answering_hints_and_starts_nothing(self):
        self.talk_mode = "text"
        first = {}
        worker = threading.Thread(target=lambda: first.update(self.send({"cmd": "ask", "text": "slow"}, timeout=20)), daemon=True)
        worker.start()
        self.assertTrue(self.wait_until(lambda: any(m.get("text") == "working on it " for m in self.capture.drain())))
        result = self.send({"cmd": "talk", "wav": None}, timeout=5)
        self.assertEqual(result["ok"], False)
        self.assertIn("still answering", result["error"])
        self.assertTrue(self.wait_until(lambda: any(m.get("kind") == "step" and m.get("text") == "Still working. Click Stop to cancel." for m in self.capture.drain())))
        self.assertIsNone(self.agent.talk, "no take started")
        self.send({"cmd": "stop"})
        worker.join(10)

    def test_a_press_after_an_answer_starts_a_new_take(self):
        # With the follow-up off (the base case), a press after an answer is the only way to ask again.
        self.talk_text = "2+2"
        first = self.send({"cmd": "talk", "wav": None}, timeout=30)
        self.assertEqual(first["answer"], "4")
        self.talk_text = "bash"
        second = self.send({"cmd": "talk", "wav": None}, timeout=30)
        self.assertEqual(second["question"], "bash", "the second take is a new question in the same conversation")
        self.assertEqual(second["tools"], ["bash"])
        self.assertEqual(len([r for r in self.fake_pi_log() if r.get("type") == "prompt"]), 2)

    def test_a_typed_question_waits_while_a_take_is_on(self):
        self.talk_mode = "hang"
        holder = {}
        worker = self.talk_in_background(holder)
        self.assertTrue(self.wait_until(lambda: any(m.get("kind") == "status" and m.get("state") == "hearing" for m in self.capture.drain())))
        typed = self.send({"cmd": "ask", "text": "2+2"}, timeout=5)
        self.assertEqual(typed["ok"], False)
        self.assertIn("take is still on", typed["error"])
        self.send({"cmd": "talk", "wav": None})
        worker.join(40)
        self.assertEqual(holder["result"]["answer"], "4")

    def test_a_take_closes_the_ask_field(self):
        self.talk_mode = "hang"
        holder = {}
        worker = self.talk_in_background(holder)
        self.assertTrue(self.wait_until(lambda: any(m.get("kind") == "status" and m.get("state") == "listening" for m in self.capture.drain())))
        self.assertTrue(any(m.get("kind") == "ask" and m.get("state") == "close" for m in self.capture.messages), "the field closes when the take starts")
        self.send({"cmd": "talk", "wav": None})
        worker.join(40)
        self.assertEqual(holder["result"]["answer"], "4")

    def test_a_refused_take_says_why_on_the_island(self):
        self.agent.talk_check = lambda env: ["the transcription model is not found: /x.gguf"]
        result = self.send({"cmd": "talk", "wav": None}, timeout=5)
        self.assertEqual(result["ok"], False)
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "status" and m.get("state") == "error" and "transcription model" in m.get("text", "") for m in ms)))


class FollowUpCase(GuideDaemonCase):
    """Shared helpers: a microphone question, the takes the daemon started, the daemon's log lines."""

    def setUp(self):
        super().setUp()
        self.logged = []
        self.agent.log = self.logged.append

    def ask_by_voice(self, text="2+2"):
        self.talk_text = text
        return self.send({"cmd": "talk", "wav": None}, timeout=30)

    def ask(self, text):
        """A typed question (the ask field, or `kde-agent ask`): it is answered and it waits for the answer."""
        return self.send({"cmd": "ask", "text": text}, timeout=20)

    def sessions_dir(self):
        return pi_command.session_dir(self.env["KDE_AGENT_HOME"])

    def prompts(self):
        return [r["message"].rsplit("Operator says: ", 1)[-1] for r in self.fake_pi_log() if r.get("type") == "prompt"]

    def follow_up_status(self):
        return self.send({"cmd": "status"})["follow_up"]

    def pill_status(self, state, followup=None):
        def match(message):
            return (message.get("kind") == "status" and message.get("state") == state
                    and (followup is None or message.get("followup") is followup))
        return self.capture.wait_for(lambda ms: any(match(m) for m in ms))


class FollowUpTests(FollowUpCase):
    """The follow-up take: after a microphone answer the daemon listens again, with no key press."""

    followup_setting = "on"

    def test_a_voice_answer_starts_a_follow_up_take_by_itself(self):
        self.followup_script = [("wait", "")]
        result = self.ask_by_voice("2+2")
        self.assertEqual(result["answer"], "4")
        self.assertTrue(self.wait_until(lambda: len(self.takes) == 2), "the daemon started the take, no key press")
        self.assertEqual([take["followup"] for take in self.takes], [False, True])
        self.assertTrue(self.pill_status("listening", followup=True), "the island is told of a follow-up take")
        self.assertTrue(self.wait_until(self.follow_up_status), "status shows the follow-up take")
        self.assertEqual(self.send({"cmd": "status"})["talk"], True)
        self.assertEqual(self.prompts(), ["2+2"], "the take asks nothing yet")
        self.assertIn("follow-up take started, pid", " ".join(self.logged))
        self.send({"cmd": "stop"})

    def test_a_spoken_new_conversation_shows_it_and_listens_for_the_first_question(self):
        self.followup_script = [("wait", "")]
        self.ask_by_voice("New conversation.")
        self.assertTrue(self.wait_until(lambda: len(self.takes) == 2), "a follow-up take listens for the first question")
        self.assertEqual([take["followup"] for take in self.takes], [False, True])
        self.assertTrue(self.pill_status("listening", followup=True))
        self.assertEqual(self.prompts(), [], "no model call for the reset")
        self.send({"cmd": "stop"})

    def test_a_follow_up_keeps_the_answer_and_shows_no_big_listening_line(self):
        self.followup_script = [("wait", "")]
        self.ask_by_voice("2+2")
        self.assertTrue(self.pill_status("listening", followup=True))
        self.capture.drain()
        done_at = max(i for i, m in enumerate(self.capture.messages) if m.get("kind") == "status" and m.get("state") == "done")
        after = self.capture.messages[done_at + 1:]
        self.assertFalse(any(m.get("kind") == "clear" for m in after), "the answer is not cleared")
        self.assertFalse(any(m.get("kind") == "status" and m.get("state") == "listening" and not m.get("followup") for m in after),
                         "no plain listening state replaces the answer")
        self.assertTrue(any(m.get("kind") == "status" and m.get("state") == "listening" and m.get("followup") is True for m in after))
        self.send({"cmd": "stop"})

    def test_a_quiet_follow_up_ends_quietly_and_no_more_takes_start(self):
        self.ask_by_voice("2+2")  # the follow-up script is empty: a silent take
        self.assertTrue(self.wait_until(lambda: len(self.takes) == 2))
        self.assertTrue(self.pill_status("idle"), "the island goes to its idle line")
        time.sleep(0.3)
        self.assertEqual(len(self.takes), 2, "nothing heard: no further take")
        self.assertFalse(any(m.get("kind") == "status" and m.get("text") == "I did not hear a question." for m in self.capture.messages))
        self.assertFalse(self.follow_up_status())
        self.assertEqual(self.prompts(), ["2+2"], "no question was asked from the silent take")
        self.assertIn("follow-up take ended: nothing heard", " ".join(self.logged))

    def test_speech_in_a_follow_up_is_asked_and_the_chain_goes_on_until_silence(self):
        self.followup_script = [("text", "bash"), ("silent", "")]
        self.ask_by_voice("2+2")
        self.assertTrue(self.wait_until(lambda: len(self.takes) == 3), "the answer to the follow-up starts a third take")
        self.assertEqual([take["followup"] for take in self.takes], [False, True, True])
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "ask" and m.get("state") == "answer" and m.get("text") == "bash" for m in ms)))
        self.assertTrue(self.wait_until(lambda: self.prompts() == ["2+2", "bash"]))
        self.assertTrue(self.wait_until(lambda: not self.follow_up_status()))
        time.sleep(0.2)
        self.assertEqual(len(self.takes), 3, "the silent take ends the chain")
        self.assertIn("follow-up take heard 4 characters", " ".join(self.logged))

    def test_kde_agent_stop_cancels_a_follow_up_without_a_question(self):
        self.followup_script = [("wait", "")]
        self.ask_by_voice("2+2")
        self.assertTrue(self.wait_until(self.follow_up_status))
        reply = self.send({"cmd": "stop"})
        self.assertEqual((reply["ok"], reply["stopped"], reply["follow_up"]), (True, False, True))
        self.assertTrue(self.wait_until(lambda: not self.follow_up_status()))
        self.assertEqual(self.prompts(), ["2+2"], "the cancelled take asked nothing")
        self.assertTrue(self.pill_status("idle"))
        self.assertIn("follow-up take cancelled: kde-agent stop", " ".join(self.logged))

    def test_the_pill_stop_cancels_a_follow_up_too(self):
        self.followup_script = [("wait", "")]
        self.ask_by_voice("2+2")
        self.assertTrue(self.wait_until(self.follow_up_status))
        send_event(self.pill_dir, {"event": "stop"})
        self.assertTrue(self.wait_until(lambda: not self.follow_up_status()))
        self.assertEqual(self.prompts(), ["2+2"])

    def test_a_typed_question_cancels_a_follow_up_and_is_asked_alone(self):
        self.followup_script = [("wait", "bash")]
        self.ask_by_voice("2+2")
        self.assertTrue(self.wait_until(self.follow_up_status))
        typed = self.ask("3+3")
        self.assertEqual((typed["ok"], typed["answer"]), (True, "you asked: 3+3"))
        self.assertFalse(self.follow_up_status(), "the typed question cancelled the take")
        time.sleep(0.2)
        self.assertEqual(self.prompts(), ["2+2", "3+3"], "the cancelled take's words were not asked")
        self.assertEqual(len(self.takes), 2, "a typed answer starts no follow-up")

    def test_a_typed_question_starts_no_follow_up(self):
        self.ask("2+2")
        time.sleep(0.2)
        self.assertEqual(self.takes, [])

    def test_a_key_press_ends_a_follow_up_and_its_words_are_asked(self):
        self.followup_script = [("hang", "bash")]
        self.ask_by_voice("2+2")
        self.assertTrue(self.wait_until(lambda: len(self.takes) == 2))
        self.assertEqual(self.send({"cmd": "talk", "wav": None}), {"ok": True, "talk": "stopping"})
        self.assertTrue(self.wait_until(lambda: self.prompts() == ["2+2", "bash"]), "the words of the take are asked")
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "ask" and m.get("state") == "answer" and m.get("text") == "bash" for m in ms)))
        self.assertTrue(self.wait_until(lambda: len(self.takes) == 3), "the answer to it is a voice answer: a follow-up follows")

    def test_a_key_press_with_nothing_said_ends_the_follow_up_quietly(self):
        self.followup_script = [("wait", "")]
        self.ask_by_voice("2+2")
        self.assertTrue(self.wait_until(lambda: len(self.takes) == 2))
        self.assertEqual(self.send({"cmd": "talk", "wav": None}), {"ok": True, "talk": "stopping"})
        self.assertTrue(self.wait_until(lambda: not self.follow_up_status()))
        time.sleep(0.2)
        self.assertEqual(self.prompts(), ["2+2"])
        self.assertEqual(len(self.takes), 2)

    def test_a_new_conversation_cancels_a_follow_up(self):
        self.followup_script = [("wait", "")]
        self.ask_by_voice("2+2")
        self.assertTrue(self.wait_until(self.follow_up_status))
        self.assertEqual(self.send({"cmd": "new"})["ok"], True)
        self.assertFalse(self.follow_up_status())
        self.assertEqual(self.prompts(), ["2+2"])

    def test_a_conversation_change_cancels_a_follow_up(self):
        self.followup_script = [("wait", "")]
        self.ask_by_voice("2+2")
        self.assertTrue(self.wait_until(self.follow_up_status))
        target = write_session(self.sessions_dir(), "1a2b3c4d-0000", ["old"], name="Old one")
        self.assertEqual(self.send({"cmd": "resume", "query": "old one"})["switched"], True)
        self.assertFalse(self.follow_up_status())
        self.assertTrue(self.wait_until(lambda: self.send({"cmd": "status"})["session"]["file"] == target))

    def test_quit_cancels_a_follow_up_and_the_daemon_stops(self):
        self.followup_script = [("wait", "")]
        self.ask_by_voice("2+2")
        self.assertTrue(self.wait_until(self.follow_up_status))
        self.assertEqual(self.send({"cmd": "quit"})["quitting"], True)
        self.assertTrue(self.daemon.join(10))
        self.assertIsNone(self.agent.talk)
        self.assertIn("follow-up take cancelled: quit", " ".join(self.logged))

    def test_talk_check_problems_start_no_follow_up_and_only_the_log_says_so(self):
        checks = []

        def check(env):
            checks.append(1)
            return [] if len(checks) == 1 else ["the voice-activity model is not found: /x.silero"]

        self.agent.talk_check = check
        self.ask_by_voice("2+2")
        self.assertTrue(self.wait_until(lambda: len(checks) == 2))
        time.sleep(0.2)
        self.assertEqual(len(self.takes), 1, "no follow-up take")
        self.assertFalse(any(m.get("kind") == "status" and m.get("state") == "error" for m in self.capture.messages), "silent on the island")
        self.assertIn("follow-up take not started: the voice-activity model is not found", " ".join(self.logged))

    def test_a_failed_answer_starts_no_follow_up(self):
        self.ask_by_voice("error")
        time.sleep(0.2)
        self.assertEqual(len(self.takes), 1)

    def test_a_wav_answer_starts_no_follow_up(self):
        wav = os.path.join(self.root, "q.wav")
        with open(wav, "wb") as handle:
            handle.write(b"RIFF")
        result = self.send({"cmd": "talk", "wav": wav}, timeout=30)
        self.assertEqual(result["answer"], "4")
        time.sleep(0.2)
        self.assertEqual(len(self.takes), 1, "a file is a check: no microphone opens after it")

    def test_the_follow_up_is_started_with_the_follow_up_flag_and_the_short_window(self):
        argv = self.agent._spawn_talk(self.env, None, True).argv
        self.assertEqual(argv[argv.index("--no-speech-ms") + 1], "6000")
        argv = self.agent._spawn_talk(self.env, None, False).argv
        self.assertEqual(argv[argv.index("--no-speech-ms") + 1], "8000")

    def test_the_chain_leaves_a_follow_up_running_when_its_take_waits(self):
        self.followup_script = [("text", "bash"), ("wait", "")]
        self.ask_by_voice("2+2")
        self.assertTrue(self.wait_until(lambda: self.prompts() == ["2+2", "bash"]))
        self.assertTrue(self.wait_until(lambda: len(self.takes) == 3))
        self.assertTrue(self.wait_until(self.follow_up_status))
        self.send({"cmd": "stop"})


class FollowUpOffTests(FollowUpCase):
    followup_setting = "no"

    def test_the_switch_off_starts_no_follow_up(self):
        result = self.ask_by_voice("2+2")
        self.assertEqual(result["answer"], "4")
        time.sleep(0.3)
        self.assertEqual(len(self.takes), 1)
        self.assertFalse(self.pill_status("listening", followup=True))
        self.assertFalse(self.follow_up_status())


class MemoryInPromptTests(GuideDaemonCase):
    def test_the_remembered_facts_go_in_front_of_the_question(self):
        with open(self.memory_path, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "next_id": 2, "facts": [{"id": "m1", "text": "picture-in-picture in the bottom right", "added": "x"}]}, handle)
        result = self.send({"cmd": "ask", "text": "2+2"}, timeout=20)
        self.assertEqual(result["answer"], "4")
        prompts = [r for r in self.fake_pi_log() if r.get("type") == "prompt"]
        self.assertEqual(len(prompts), 1)
        message = prompts[0]["message"]
        self.assertIn("Operator memory", message)
        self.assertIn("- [m1] picture-in-picture in the bottom right", message)
        self.assertTrue(message.endswith("Operator says: 2+2"))
        self.assertEqual(result["question"], "2+2", "the pill and the result keep the plain question")

    def test_without_facts_the_question_is_sent_as_it_is(self):
        self.send({"cmd": "ask", "text": "2+2"}, timeout=20)
        prompts = [r for r in self.fake_pi_log() if r.get("type") == "prompt"]
        self.assertEqual(prompts[-1]["message"], "2+2")

    def test_a_status_has_no_speech_fields(self):
        status = self.send({"cmd": "status"})
        self.assertNotIn("muted", status)
        self.assertNotIn("speech", status)
        self.assertEqual(status["memory"], self.memory_path)


class StepTests(GuideDaemonCase):
    def test_the_thinking_stream_stays_off_the_pill_and_status_steps_go_on(self):
        self.send({"cmd": "ask", "text": "thinking"}, timeout=20)
        self.assertFalse(any(m.get("kind") == "thinking" for m in self.capture.messages))

    def test_a_failed_kde_agent_call_is_labelled_even_when_its_end_has_no_args(self):
        result = self.send({"cmd": "ask", "text": "kde-fail"}, timeout=20)
        self.assertEqual(result["tools"], ["bash"])
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "step" and m.get("text") == "Opening picture-in-picture" for m in ms)))
        self.assertTrue(self.capture.wait_for(lambda ms: any(m.get("kind") == "step" and m.get("text", "").startswith("Failed: kde-agent: no card 9") for m in ms)))
        self.assertFalse(any(m.get("kind") == "step" and m.get("text") == "bash failed" for m in self.capture.messages))


class StreamLimitTests(GuideDaemonCase):
    """A progressive stream URL is long; the daemon and the overlay accept the same length."""

    def test_a_stream_of_4000_characters_is_accepted_and_4001_is_refused(self):
        from protocol import PIP_URL_CHARS
        import guide as g
        self.assertEqual(g.STREAM_URL_CHARS, PIP_URL_CHARS)
        base = "https://rr1.googlevideo.com/videoplayback?"
        ok = base + "x" * (4000 - len(base))
        too_long = base + "x" * (4001 - len(base))
        self.assertEqual(len(ok), 4000)
        result = self.send({"cmd": "pip", "action": "play", "url": ok, "title": "long"})
        self.assertEqual(result["ok"], True)
        result = self.send({"cmd": "pip", "action": "play", "url": too_long, "title": "longer"})
        self.assertEqual(result["ok"], False)

    def test_a_page_url_keeps_the_short_limit(self):
        self.assertEqual(guide_web_url("https://www.youtube.com/watch?v=" + "a" * 700), "")
        self.assertNotEqual(guide_web_url("https://example.com/" + "a" * 500), "")


def guide_web_url(value):
    import guide as g
    return g.web_url(value)


if __name__ == "__main__":
    unittest.main()
