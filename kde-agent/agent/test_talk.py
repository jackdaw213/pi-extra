"""Voice input's Python side (talk.py): the settings it reads, the engine command line, the event reader.

The engine is fake_talk.py (a real process that prints events). No microphone, no model, no node.
"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest

import talk
from fixtures import new_root

FAKE_TALK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_talk.py")


def write_pi_voice(root, model_path, preferred=("en", "vi")):
    agent = os.path.join(root, "agent")
    os.makedirs(agent, exist_ok=True)
    with open(os.path.join(agent, "pi-voice.json"), "w", encoding="utf-8") as handle:
        json.dump({"version": 1, "transcriptionLanguage": "auto", "preferredLanguages": list(preferred),
                   "model": {"source": "catalog", "id": "cohere-transcribe-2.0-nano", "path": model_path}}, handle)
    npm = os.path.join(root, "npm", "node_modules")
    pkg = os.path.join(npm, "@earendil-works", "pi-voice")
    os.makedirs(os.path.join(pkg, "catalog"), exist_ok=True)
    os.makedirs(os.path.join(pkg, "models"), exist_ok=True)
    os.makedirs(os.path.join(npm, "transcribe-cpp"), exist_ok=True)
    with open(os.path.join(pkg, "models", "silero-vad-v6.2-F32.gguf"), "wb") as handle:
        handle.write(b"vad")
    with open(os.path.join(pkg, "catalog", "catalog.json"), "w", encoding="utf-8") as handle:
        json.dump({
            "models": [{"id": "cohere-transcribe-2.0-nano", "repository": "handy-computer/cohere-transcribe-2.0-nano-gguf",
                        "revision": "e964315c", "filename": "cohere-transcribe-2.0-nano-Q8_0.gguf",
                        "capabilities": {"languageDetection": False}}],
            "languageDetector": {"repository": "handy-computer/lang-id-voxlingua107-ecapa-gguf", "revision": "41cf2603",
                                 "filename": "lang-id-voxlingua107-ecapa-Q8_0.gguf"},
        }, handle)
    return npm


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.root = new_root()
        self.model = os.path.join(self.root, "cohere.gguf")
        with open(self.model, "wb") as handle:
            handle.write(b"gguf")
        self.npm = write_pi_voice(self.root, self.model)
        self.env = {"PI_CODING_AGENT_DIR": os.path.join(self.root, "agent"), "KDE_AGENT_NPM_ROOT": self.npm,
                    "HF_HUB_CACHE": os.path.join(self.root, "hub"), "KDE_AGENT_NODE": sys.executable}

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_the_model_and_languages_come_from_pi_voice(self):
        settings = talk.stt_settings(self.env)
        self.assertEqual(settings.model, self.model)
        self.assertEqual(settings.languages, ["en", "vi"])
        self.assertEqual(settings.language, "auto")
        self.assertFalse(settings.native_detect, "the catalog says the nano model has no native detection")
        self.assertTrue(settings.langid.endswith(os.path.join("snapshots", "41cf2603", "lang-id-voxlingua107-ecapa-Q8_0.gguf")))
        self.assertTrue(settings.vad.endswith("silero-vad-v6.2-F32.gguf"))

    def test_the_command_line_names_every_input_and_the_wav_when_given(self):
        argv = talk.talk_argv(self.env, wav="/tmp/q.wav")
        self.assertEqual(argv[1], talk.ENGINE)
        for flag, value in (("--npm-root", self.npm), ("--model", self.model), ("--languages", "en,vi"), ("--language", "auto"), ("--wav", "/tmp/q.wav")):
            self.assertEqual(argv[argv.index(flag) + 1], value)
        self.assertNotIn("--native-detect", argv)
        self.assertNotIn("--wav", talk.talk_argv(self.env))

    def test_a_follow_up_take_has_the_short_no_speech_window(self):
        argv = talk.talk_argv(self.env, followup=True)
        self.assertEqual(argv[argv.index("--no-speech-ms") + 1], "6000")
        self.assertEqual(argv[argv.index("--no-speech-ms") + 1], str(talk.FOLLOWUP_MS))
        normal = talk.talk_argv(self.env)
        self.assertEqual(normal[normal.index("--no-speech-ms") + 1], "8000", "a press keeps the normal window")

    def test_the_follow_up_window_is_set_by_the_environment(self):
        env = dict(self.env, KDE_AGENT_FOLLOWUP_MS="4500", KDE_AGENT_TALK_NO_SPEECH_MS="9000")
        argv = talk.talk_argv(env, followup=True)
        self.assertEqual(argv[argv.index("--no-speech-ms") + 1], "4500")
        normal = talk.talk_argv(env)
        self.assertEqual(normal[normal.index("--no-speech-ms") + 1], "9000")

    def test_the_follow_up_switch_is_on_by_default_and_off_for_the_four_words(self):
        self.assertTrue(talk.followup_on({}), "on when the variable is not set")
        self.assertTrue(talk.followup_on({"KDE_AGENT_FOLLOWUP": ""}))
        self.assertTrue(talk.followup_on({"KDE_AGENT_FOLLOWUP": "on"}))
        self.assertTrue(talk.followup_on({"KDE_AGENT_FOLLOWUP": "1"}))
        for value in ("off", "OFF", " 0 ", "false", "No"):
            self.assertFalse(talk.followup_on({"KDE_AGENT_FOLLOWUP": value}), value)

    def test_a_take_ends_after_two_seconds_of_quiet_by_default(self):
        # 1 s cut sentences in half at a short pause (operator, 2026-12-13).
        for followup in (False, True):
            argv = talk.talk_argv(self.env, followup=followup)
            self.assertEqual(argv[argv.index("--silence-ms") + 1], "2000")

    def test_the_model_override_and_the_timing_overrides_win(self):
        env = dict(self.env, KDE_AGENT_STT_MODEL="/x/other.gguf", KDE_AGENT_TALK_SILENCE_MS="700", KDE_AGENT_STT_THREADS="2")
        argv = talk.talk_argv(env)
        self.assertEqual(argv[argv.index("--model") + 1], "/x/other.gguf")
        self.assertEqual(argv[argv.index("--silence-ms") + 1], "700")
        self.assertEqual(argv[argv.index("--threads") + 1], "2")

    def test_missing_files_are_named(self):
        self.assertEqual(talk.missing_stt_files(talk.stt_settings(self.env)), [])
        os.unlink(self.model)
        problems = talk.missing_stt_files(talk.stt_settings(self.env))
        self.assertTrue(any("transcription model" in p for p in problems))

    def test_without_pi_voice_settings_the_default_model_path_is_used(self):
        env = dict(self.env, PI_CODING_AGENT_DIR=os.path.join(self.root, "empty"))
        settings = talk.stt_settings(env)
        self.assertIn("models--handy-computer--cohere-transcribe-2.0-nano-gguf", settings.model)


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.root = new_root()
        self.log = os.path.join(self.root, "talk.log")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def session(self, mode, text="2+2"):
        env = dict(os.environ, FAKE_TALK_MODE=mode, FAKE_TALK_TEXT=text)
        return talk.TalkSession([sys.executable, FAKE_TALK], env, self.log)

    def read_until(self, session, names, timeout=10.0):
        events = []
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            events += session.read_events()
            if any(e.get("event") in names for e in events):
                return events
            time.sleep(0.02)
        return events

    def test_events_arrive_in_order_without_blocking(self):
        session = self.session("text")
        session.start(time.monotonic())
        events = self.read_until(session, {"done", "error"})
        self.assertEqual([e["event"] for e in events], ["loading", "listening", "speech", "transcribing", "done"])
        self.assertEqual(events[-1]["text"], "2+2")
        session.close()

    def test_an_error_event_is_an_event_not_an_exception(self):
        session = self.session("error")
        session.start(time.monotonic())
        events = self.read_until(session, {"error"})
        self.assertEqual(events[-1], {"event": "error", "error": "the microphone is busy"})
        session.close()

    def test_stop_sends_sigusr1_and_the_take_ends_with_its_text(self):
        session = self.session("hang", text="2+2")
        session.start(time.monotonic())
        self.read_until(session, {"speech"})
        self.assertTrue(session.stop())
        self.assertFalse(session.stop(), "a second stop is not sent again")
        events = self.read_until(session, {"done"})
        self.assertEqual(events[-1]["text"], "2+2")
        self.assertEqual(events[-1]["end"], "stopped")
        session.close()

    def test_a_stop_before_the_first_event_is_held_and_sent_with_it(self):
        # A quick second press: the engine has not installed its signal handler yet. The stop waits for its first event.
        session = self.session("hang", text="2+2")
        session.start(time.monotonic())
        self.assertFalse(session.ready)
        self.assertTrue(session.stop())
        self.assertFalse(session.stop(), "a second stop is not sent again")
        events = self.read_until(session, {"done"})
        self.assertEqual(events[-1]["text"], "2+2")
        self.assertEqual(events[-1]["end"], "stopped")
        self.assertTrue(session.ready)
        session.close()

    def test_the_engine_gets_its_argv_and_the_log_keeps_its_errors(self):
        argv_log = os.path.join(self.root, "argv.log")
        env = dict(os.environ, FAKE_TALK_MODE="text", FAKE_TALK_LOG=argv_log)
        session = talk.TalkSession([sys.executable, FAKE_TALK, "--wav", "/tmp/a b.wav"], env, self.log)
        session.start(time.monotonic())
        self.read_until(session, {"done"})
        session.close()
        with open(argv_log, encoding="utf-8") as handle:
            self.assertEqual(json.loads(handle.readline()), ["--wav", "/tmp/a b.wav"])
        self.assertTrue(os.path.exists(self.log))

    def test_a_process_that_is_gone_is_not_running(self):
        session = self.session("text")
        session.start(time.monotonic())
        self.read_until(session, {"done"})
        session.close()
        self.assertFalse(session.running())
        self.assertFalse(session.stop())


if __name__ == "__main__":
    unittest.main()
