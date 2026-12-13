"""The operator's memory (memory.py): remember, forget, the prompt block, and the file rules.

Every test uses a temporary file. The real default (~/.pi/agent/kde-agent/memory.json) is never written.
"""

import datetime
import json
import os
import shutil
import stat
import tempfile
import unittest

import memory


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="gc-memory-")
        self.path = os.path.join(self.folder, "nested", "memory.json")
        self.now = datetime.datetime(2026, 12, 12, 18, 0, 0)

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_a_missing_file_is_an_empty_memory(self):
        self.assertEqual(memory.load(self.path), {"version": 1, "next_id": 1, "facts": []})
        self.assertEqual(memory.prompt_block(memory.load(self.path)), "")

    def test_remember_writes_the_file_and_numbers_the_facts(self):
        fact, added = memory.remember(self.path, "picture-in-picture in the bottom right", now=self.now)
        self.assertTrue(added)
        self.assertEqual(fact["id"], "m1")
        self.assertEqual(fact["added"], "2026-12-12T18:00:00")
        second, _ = memory.remember(self.path, "just pick the best video", now=self.now)
        self.assertEqual(second["id"], "m2")
        data = memory.load(self.path, strict=True)
        self.assertEqual([f["text"] for f in data["facts"]], ["picture-in-picture in the bottom right", "just pick the best video"])
        self.assertEqual(data["next_id"], 3)

    def test_the_file_is_private_and_its_folder_is_created(self):
        memory.remember(self.path, "a fact")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.path)).st_mode) & 0o077, 0)
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["memory.json"], "no temporary file is left")

    def test_the_same_fact_is_not_kept_twice(self):
        memory.remember(self.path, "Bottom  Right corner")
        fact, added = memory.remember(self.path, "bottom right corner")
        self.assertFalse(added)
        self.assertEqual(fact["id"], "m1")
        self.assertEqual(len(memory.load(self.path)["facts"]), 1)

    def test_an_empty_fact_is_refused(self):
        with self.assertRaisesRegex(memory.MemoryError, "empty"):
            memory.remember(self.path, "   ")

    def test_a_full_memory_refuses_a_new_fact(self):
        data = {"version": 1, "next_id": memory.MAX_FACTS + 1, "facts": [
            {"id": f"m{i}", "text": f"fact {i}", "added": "x"} for i in range(1, memory.MAX_FACTS + 1)]}
        memory.save(self.path, data)
        with self.assertRaisesRegex(memory.MemoryError, "full"):
            memory.remember(self.path, "one more")

    def test_forget_by_id_or_by_words(self):
        memory.remember(self.path, "picture-in-picture in the bottom right")
        memory.remember(self.path, "prefer the official channels")
        removed = memory.forget(self.path, "m1")
        self.assertEqual(removed[0]["text"], "picture-in-picture in the bottom right")
        removed = memory.forget(self.path, "official")
        self.assertEqual(removed[0]["id"], "m2")
        self.assertEqual(memory.load(self.path)["facts"], [])

    def test_forget_refuses_an_unknown_or_ambiguous_key(self):
        memory.remember(self.path, "video in the corner")
        memory.remember(self.path, "video in the top left")
        with self.assertRaisesRegex(memory.MemoryError, "more than one"):
            memory.forget(self.path, "video")
        with self.assertRaisesRegex(memory.MemoryError, "no fact matches"):
            memory.forget(self.path, "sound")
        self.assertEqual(len(memory.load(self.path)["facts"]), 2, "a refused forget changes nothing")

    def test_a_broken_file_is_not_overwritten(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        self.assertEqual(memory.load(self.path)["facts"], [], "reading tolerates it")
        with self.assertRaisesRegex(memory.MemoryError, "not readable"):
            memory.remember(self.path, "a fact")
        with open(self.path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{not json")

    def test_the_prompt_block_lists_the_facts_with_their_ids(self):
        memory.remember(self.path, "picture-in-picture in the bottom right")
        block = memory.prompt_block(memory.load(self.path))
        self.assertIn("Apply them without asking again", block)
        self.assertIn("- [m1] picture-in-picture in the bottom right", block)
        text = memory.with_memory("find a guide", memory.load(self.path))
        self.assertTrue(text.endswith("Operator says: find a guide"))
        self.assertEqual(memory.with_memory("find a guide", {"facts": []}), "find a guide")

    def test_the_screen_line_goes_between_the_memory_and_the_question(self):
        memory.remember(self.path, "picture-in-picture in the bottom right")
        line = "Screen: a screenshot of the focused window from the key press is at /x/press-1.jpg (3 s old)."
        text = memory.with_memory("what is this?", memory.load(self.path), line)
        self.assertLess(text.index("- [m1]"), text.index(line))
        self.assertLess(text.index(line), text.index("Operator says: what is this?"))
        self.assertEqual(memory.with_memory("what is this?", {"facts": []}, line), f"{line}\n\nOperator says: what is this?")
        self.assertEqual(memory.with_memory("what is this?", {"facts": []}, None), "what is this?", "no line: the question as it is")

    def test_the_path_is_one_constant_and_the_environment_can_override_it(self):
        self.assertTrue(memory.DEFAULT_MEMORY_PATH.endswith(os.path.join(".pi", "agent", "kde-agent", "memory.json")))
        self.assertEqual(memory.memory_path({"KDE_AGENT_MEMORY": "/tmp/m.json"}), "/tmp/m.json")
        self.assertEqual(memory.memory_path({}), memory.DEFAULT_MEMORY_PATH)

    def test_control_characters_and_long_facts_are_cut(self):
        fact, _ = memory.remember(self.path, "line one\nline two\x07" + "x" * 500)
        self.assertNotIn("\n", fact["text"])
        self.assertLessEqual(len(fact["text"]), memory.MAX_FACT_CHARS)


if __name__ == "__main__":
    unittest.main()
