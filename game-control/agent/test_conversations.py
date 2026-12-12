"""conversations.py: the phrases that start a new conversation, the session files, the match, the terminal command.

Pure functions and temporary files only. No process is started.
"""

import json
import os
import shutil
import tempfile
import time
import unittest

import conversations as conv
from fixtures import write_session


class NewConversationPhraseTests(unittest.TestCase):
    def test_the_phrase_alone_is_a_reset(self):
        for text in ("new conversation", "New conversation.", "start over!", "start a new conversation", "New chat", "  new   chat  "):
            with self.subTest(text=text):
                self.assertEqual(conv.new_conversation_rest(text), "")

    def test_the_rest_of_the_sentence_is_the_question(self):
        self.assertEqual(conv.new_conversation_rest("new conversation what is 2+2"), "what is 2+2")
        self.assertEqual(conv.new_conversation_rest("Start a new conversation about the nether portal"), "about the nether portal")
        self.assertEqual(conv.new_conversation_rest("start over, please check the sensor"), "please check the sensor")

    def test_filler_and_punctuation_before_the_phrase_are_ignored(self):
        self.assertEqual(conv.new_conversation_rest("Okay, new chat, what is 2+2"), "what is 2+2")
        self.assertEqual(conv.new_conversation_rest("hey... start over. what time is it"), "what time is it")
        self.assertEqual(conv.new_conversation_rest("Ok so: new conversation"), "")

    def test_a_question_that_only_contains_the_phrase_is_not_a_reset(self):
        for text in ("What is a new chat?", "Hey, the new conversation was nice", "newer conversation", "new conversations",
                     "start overview of the map", "new chatbot please", "2+2", "", "   "):
            with self.subTest(text=text):
                self.assertIsNone(conv.new_conversation_rest(text))


class IdleSecondsTests(unittest.TestCase):
    def test_the_default_is_ten_minutes(self):
        self.assertEqual(conv.idle_new_seconds({}), 600.0)

    def test_the_env_overrides_and_zero_turns_it_off(self):
        self.assertEqual(conv.idle_new_seconds({"GAME_CONTROL_IDLE_NEW_S": "90"}), 90.0)
        self.assertEqual(conv.idle_new_seconds({"GAME_CONTROL_IDLE_NEW_S": "0"}), 0.0)
        self.assertEqual(conv.idle_new_seconds({"GAME_CONTROL_IDLE_NEW_S": "-4"}), 0.0)

    def test_a_value_that_is_not_a_number_keeps_the_default(self):
        self.assertEqual(conv.idle_new_seconds({"GAME_CONTROL_IDLE_NEW_S": "soon"}), 600.0)
        self.assertEqual(conv.idle_new_seconds({"GAME_CONTROL_IDLE_NEW_S": " "}), 600.0)


class SessionFileTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gc-conv-")
        self.dir = os.path.join(self.root, "sessions")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_a_named_session_takes_its_last_name(self):
        path = write_session(self.dir, "aaaa1111-0000", ["first question"], name="Old name")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "session_info", "id": "n2", "name": "Nether portal build"}) + "\n")
        session = conv.read_session(path)
        self.assertEqual(session.name, "Nether portal build")
        self.assertTrue(session.named)
        self.assertEqual(session.messages, 2)
        self.assertEqual(session.short, "aaaa1111")

    def test_an_unnamed_session_is_named_by_its_first_question(self):
        path = write_session(self.dir, "bbbb2222", ["how do I build a portal in minecraft"])
        session = conv.read_session(path)
        self.assertEqual(session.name, "how do I build a portal in minecraft")
        self.assertFalse(session.named)

    def test_the_memory_block_is_left_out_of_the_name(self):
        memory = "Operator memory. These are facts.\n- [m1] picture in the bottom right\n\nOperator says: what is 2+2"
        path = write_session(self.dir, "cccc3333", [memory])
        self.assertEqual(conv.read_session(path).name, "what is 2+2")

    def test_a_long_name_is_clipped(self):
        path = write_session(self.dir, "dddd4444", ["word " * 40])
        name = conv.read_session(path).name
        self.assertLessEqual(len(name), conv.NAME_CHARS)
        self.assertTrue(name.endswith("..."))

    def test_pi_system_messages_do_not_count(self):
        path = write_session(self.dir, "gggg7777", ["the question"])
        with open(path, "r", encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        system = {"type": "message", "id": "s0", "parentId": None, "timestamp": "t",
                  "message": {"role": "system", "content": "", "sections": {"preamble": "You are"}}}
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join([lines[0], json.dumps(system)] + lines[1:]) + "\n")
        session = conv.read_session(path)
        self.assertEqual(session.messages, 2, "the question and the answer, not the system message")
        self.assertEqual(session.name, "the question")

    def test_a_file_with_only_the_system_message_is_no_conversation(self):
        path = os.path.join(self.dir, "hhhh8888.jsonl")
        os.makedirs(self.dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "session", "version": 3, "id": "hhhh8888", "cwd": "/x"}) + "\n")
            handle.write(json.dumps({"type": "message", "message": {"role": "system", "content": ""}}) + "\n")
        self.assertEqual(conv.read_session(path).messages, 0)
        self.assertEqual(conv.scan(self.dir, {}), [])

    def test_a_file_without_a_header_is_not_a_conversation(self):
        path = os.path.join(self.dir, "stray.jsonl")
        os.makedirs(self.dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("not json\n{\"type\": \"message\"}\n")
        self.assertIsNone(conv.read_session(path))
        self.assertIsNone(conv.read_session(os.path.join(self.dir, "missing.jsonl")))

    def test_scan_lists_newest_first_and_skips_empty_files(self):
        old = write_session(self.dir, "old00000-0000", ["old question"], age=3600)
        new = write_session(self.dir, "new00000-0000", ["new question"], age=60)
        write_session(self.dir, "empty000-0000", [])
        with open(os.path.join(self.dir, "notes.txt"), "w", encoding="utf-8") as handle:
            handle.write("not a session\n")
        rows = conv.scan(self.dir, {})
        self.assertEqual([row.path for row in rows], [new, old])

    def test_scan_finds_sessions_in_folders_and_an_absent_dir_is_empty(self):
        nested = os.path.join(self.dir, "--some-folder--")
        path = write_session(nested, "eeee5555-0000", ["q"])
        self.assertEqual([row.path for row in conv.scan(self.dir, {})], [path])
        self.assertEqual(conv.scan(os.path.join(self.root, "nothing"), {}), [])

    def test_the_cache_keeps_unchanged_files_and_drops_removed_ones(self):
        path = write_session(self.dir, "ffff6666-0000", ["q"])
        cache = {}
        first = conv.scan(self.dir, cache)[0]
        self.assertIs(conv.scan(self.dir, cache)[0], first, "an unchanged file is not read again")
        os.unlink(path)
        self.assertEqual(conv.scan(self.dir, cache), [])
        self.assertEqual(cache, {})


def sessions(*pairs):
    """Session records for match(): (id, name) pairs, newest first."""
    return [conv.Session(id=sid, path=f"/s/{sid}.jsonl", name=name, named=True, last=float(100 - index), messages=2)
            for index, (sid, name) in enumerate(pairs)]


class MatchTests(unittest.TestCase):
    def test_an_id_prefix_picks_one_conversation(self):
        rows = sessions(("1a2b3c4d-1111", "Nether portal"), ("9f8e7d6c-2222", "Redstone clock"))
        found = conv.match(rows, "9f8e")
        self.assertEqual(found.session.name, "Redstone clock")
        self.assertIsNone(found.error)

    def test_words_of_the_name_pick_one_conversation(self):
        rows = sessions(("1a2b3c4d-1111", "Nether portal build"), ("9f8e7d6c-2222", "Redstone clock"))
        self.assertEqual(conv.match(rows, "REDSTONE").session.id, "9f8e7d6c-2222")
        self.assertEqual(conv.match(rows, "nether build").session.id, "1a2b3c4d-1111")

    def test_more_than_one_name_is_an_error_that_lists_them(self):
        rows = sessions(("1a2b3c4d-1111", "Portal plan"), ("9f8e7d6c-2222", "Portal build"))
        found = conv.match(rows, "portal")
        self.assertIsNone(found.session)
        self.assertIn("more than one", found.error)
        self.assertIn("1a2b3c4d Portal plan", found.error)
        self.assertIn("9f8e7d6c Portal build", found.error)
        self.assertEqual([row.id for row in found.candidates], ["1a2b3c4d-1111", "9f8e7d6c-2222"])

    def test_an_ambiguous_id_prefix_is_an_error(self):
        rows = sessions(("1a2b3c4d-1111", "one"), ("1a2bffff-2222", "two"))
        found = conv.match(rows, "1a2b")
        self.assertIsNone(found.session)
        self.assertIn("more than one conversation id", found.error)

    def test_no_match_lists_the_recent_ones(self):
        rows = sessions(("1a2b3c4d-1111", "Nether portal"))
        found = conv.match(rows, "zebra")
        self.assertIsNone(found.session)
        self.assertIn("no conversation matches 'zebra'", found.error)
        self.assertIn("Nether portal", found.error)
        self.assertEqual(len(found.candidates), 1)

    def test_an_empty_query_asks_for_one(self):
        found = conv.match(sessions(("1a2b3c4d-1111", "x")), "   ")
        self.assertIsNone(found.session)
        self.assertIn("say which conversation", found.error)
        self.assertIsNone(conv.match([], "anything").session)
        self.assertIn("no conversations yet", conv.match([], "anything").error)


class AsJsonTests(unittest.TestCase):
    def test_the_fields_and_the_current_mark(self):
        session = conv.Session(id="1a2b3c4d-1111", path="/s/a.jsonl", name="Nether portal", named=True, last=1_700_000_000.0, messages=4)
        row = conv.as_json(session, "/s/a.jsonl")
        self.assertEqual(set(row), {"id", "short", "name", "named", "last", "messages", "path", "current"})
        self.assertEqual(row["short"], "1a2b3c4d")
        self.assertTrue(row["current"])
        self.assertFalse(conv.as_json(session, "/s/b.jsonl")["current"])
        self.assertFalse(conv.as_json(session, None)["current"])
        self.assertRegex(row["last"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d[+-]")


class OpenElsewhereTests(unittest.TestCase):
    """open_in_process: a terminal Pi is a process started with --session <path>. Linux /proc only."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gc-open-")
        self.path = os.path.join(self.root, "conv.jsonl")
        open(self.path, "w", encoding="utf-8").close()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def child(self, *args):
        import subprocess
        import sys

        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", *args])
        self.addCleanup(lambda: (proc.kill(), proc.wait()))
        return proc

    @unittest.skipUnless(os.path.isdir("/proc/self"), "needs /proc")
    def test_a_process_with_the_session_open_is_found(self):
        proc = self.child("--session", self.path)
        found = None
        end = time.monotonic() + 5
        while found is None and time.monotonic() < end:  # the child needs a moment to exec
            found = conv.open_in_process(self.path)
            time.sleep(0.02)
        self.assertEqual(found, proc.pid)

    @unittest.skipUnless(os.path.isdir("/proc/self"), "needs /proc")
    def test_the_session_dir_flag_and_other_files_are_not_a_match(self):
        self.child("--session-dir", self.root, "--session", os.path.join(self.root, "other.jsonl"))
        time.sleep(0.2)
        self.assertIsNone(conv.open_in_process(self.path))

    def test_nothing_is_found_without_proc(self):
        self.assertIsNone(conv.open_in_process(self.path, proc=os.path.join(self.root, "no-proc")))


class TerminalCommandTests(unittest.TestCase):
    def test_the_default_starts_konsole_in_the_agent_home_with_the_terminal_pi(self):
        argv = conv.terminal_argv({}, "/home/x/sessions/a.jsonl", "/home/x/agent-home")
        self.assertEqual(argv, [conv.HOST_RUN, "konsole", "--workdir", "/home/x/agent-home", "-e", "fish", "-ic", "pi --session /home/x/sessions/a.jsonl"])
        self.assertTrue(os.path.isfile(conv.HOST_RUN), "the default runs game-control/bin/host-run")

    def test_the_session_path_is_quoted_for_fish(self):
        argv = conv.terminal_argv({}, "/home/x/my sessions/a's.jsonl", "/home/x")
        self.assertEqual(argv[-1], "pi --session '/home/x/my sessions/a'\"'\"'s.jsonl'")

    def test_the_env_replaces_the_command_for_tests(self):
        env = {conv.TERMINAL_ENV: "/usr/bin/recorder --file {session} --in {home}"}
        self.assertEqual(conv.terminal_argv(env, "/s/a.jsonl", "/h"), ["/usr/bin/recorder", "--file", "/s/a.jsonl", "--in", "/h"])


if __name__ == "__main__":
    unittest.main()
