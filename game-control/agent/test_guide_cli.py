"""The guide and memory commands of kde-agent, against a real daemon process (agentd.py) and the fake Pi.

yt-dlp is replaced by a fake runner (guide.run_command is patched): no network, no video is played.
The pill directory is temporary and the overlay is off; GAME_CONTROL_DRY_RUN=1 keeps the picture-in-picture
from reaching any overlay. The memory file is temporary (GAME_CONTROL_MEMORY).
"""

import contextlib
import io
import json
import os
import shutil
import time
import unittest
from unittest import mock

import guide
import kde_agent
import memory
from fixtures import agent_environment, make_agent_dir, new_root

SEARCH = "\n".join(
    json.dumps({"id": f"vid{n:08d}", "title": f"Portal guide {n}", "channel": f"chan {n}", "duration": 60 * n,
                "webpage_url": f"https://www.youtube.com/watch?v=vid{n:08d}"})
    for n in range(1, 6)
)
STREAM = "https://rr3.googlevideo.com/videoplayback?itag=18&id=stream"


def fake_yt_dlp(argv, timeout):
    if argv[1].startswith("ytsearch"):
        return 0, SEARCH, ""
    if argv[1] == "-g":
        return 0, STREAM + "\n", ""
    return 1, "", "unexpected"


def run_cli(env, *argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(guide, "run_command", fake_yt_dlp):
        status = kde_agent.main(list(argv), env=env)
    return status, out.getvalue(), err.getvalue()


class GuideCliTests(unittest.TestCase):
    def setUp(self):
        self.root = new_root()
        self.pill_dir = os.path.join(self.root, "pills")
        os.makedirs(self.pill_dir, mode=0o700)
        make_agent_dir(self.root)
        self.memory_path = os.path.join(self.root, "memory", "memory.json")
        self.env = agent_environment(self.root, self.pill_dir, extra={"GAME_CONTROL_DRY_RUN": "1", "GAME_CONTROL_MEMORY": self.memory_path})
        self.control = os.path.join(self.pill_dir, "agent.sock")

    def tearDown(self):
        if os.path.exists(self.control):
            kde_agent.request(self.control, {"cmd": "quit"}, timeout=5)
            end = time.monotonic() + 5
            while os.path.exists(self.control) and time.monotonic() < end:
                time.sleep(0.05)
        shutil.rmtree(self.root, ignore_errors=True)

    def status(self):
        return kde_agent.request(self.control, {"cmd": "status"}, timeout=5)

    def test_search_with_show_puts_numbered_cards_on_the_daemon(self):
        status, out, err = run_cli(self.env, "search", "--show", "building", "a", "nether", "portal")
        self.assertEqual(status, 0, err)
        self.assertIn("1. Portal guide 1 (chan 1, 1:00)", out)
        self.assertIn("5 cards are on the pill", out)
        cards = kde_agent.request(self.control, {"cmd": "cards_get"}, timeout=5)["items"]
        self.assertEqual([c["n"] for c in cards], [1, 2, 3, 4, 5])
        self.assertEqual(cards[1]["url"], "https://www.youtube.com/watch?v=vid00000002")

    def test_search_without_show_prints_the_list_and_shows_nothing(self):
        status, out, _err = run_cli(self.env, "search", "portal")
        self.assertEqual(status, 0)
        listing = json.loads(out)
        self.assertEqual(len(listing), 5)
        self.assertEqual(listing[0]["n"], 1)
        self.assertFalse(os.path.exists(self.control), "a plain search does not start the daemon")

    def test_pip_choose_plays_the_card_url_and_hides_the_cards(self):
        run_cli(self.env, "search", "--show", "portal")
        status, out, err = run_cli(self.env, "pip", "choose", "2", "--corner", "bottom left")
        self.assertEqual(status, 0, err)
        self.assertIn("bl corner", out)
        state = self.status()["pip"]
        self.assertEqual(state["source_url"], "https://www.youtube.com/watch?v=vid00000002")
        self.assertEqual(state["url"], STREAM)
        self.assertEqual(state["corner"], "bl")
        self.assertEqual(state["title"], "Portal guide 2")
        self.assertEqual(self.status()["cards"], [], "a choice is made: the cards go")

    def test_pip_choose_an_unknown_card_is_refused(self):
        run_cli(self.env, "search", "--show", "portal")
        status, _out, err = run_cli(self.env, "pip", "choose", "9")
        self.assertEqual(status, 1)
        self.assertIn("no card 9", err)
        self.assertIsNone(self.status()["pip"])

    def test_pip_controls_and_corner_words(self):
        run_cli(self.env, "pip", "play", "https://www.youtube.com/watch?v=vid00000003", "--title", "Third")
        self.assertEqual(run_cli(self.env, "pip", "pause")[0], 0)
        self.assertTrue(self.status()["pip"]["paused"])
        self.assertEqual(run_cli(self.env, "pip", "resume")[0], 0)
        self.assertEqual(run_cli(self.env, "pip", "corner", "top right")[0], 0)
        self.assertEqual(self.status()["pip"]["corner"], "tr")
        self.assertEqual(run_cli(self.env, "pip", "close")[0], 0)
        self.assertIsNone(self.status()["pip"])
        status, _out, err = run_cli(self.env, "pip", "pause")
        self.assertEqual(status, 1)
        self.assertIn("no picture-in-picture", err)

    def test_a_bad_corner_is_refused_before_the_daemon_is_asked(self):
        status, _out, err = run_cli(self.env, "pip", "corner", "middle")
        self.assertEqual(status, 1)
        self.assertIn("a corner is one of", err)

    def test_cards_from_json_are_validated_by_the_command(self):
        status, _out, err = run_cli(self.env, "cards", '[{"channel": "no title"}]')
        self.assertEqual(status, 2)
        self.assertIn("needs a title", err)
        status, out, _err = run_cli(self.env, "cards", json.dumps([{"title": "One", "url": "https://www.youtube.com/watch?v=vid00000001"}]))
        self.assertEqual(status, 0)
        self.assertIn("1 cards on the pill", out)
        self.assertEqual(run_cli(self.env, "cards", "--clear")[0], 0)
        self.assertEqual(self.status()["cards"], [])

    def test_remember_forget_and_memory_work_without_the_daemon(self):
        self.assertIn("no facts", run_cli(self.env, "memory")[1])
        status, out, _ = run_cli(self.env, "remember", "picture-in-picture", "in", "the", "bottom", "right")
        self.assertEqual(status, 0)
        self.assertIn("remembered m1: picture-in-picture in the bottom right", out)
        self.assertIn("already remembered m1", run_cli(self.env, "remember", "picture-in-picture in the bottom right")[1])
        run_cli(self.env, "remember", "just pick the best video")
        listing = run_cli(self.env, "memory")[1]
        self.assertIn("m2  just pick the best video", listing)
        status, out, _ = run_cli(self.env, "forget", "m1")
        self.assertEqual(status, 0)
        self.assertIn("forgot m1", out)
        status, _out, err = run_cli(self.env, "forget", "video")
        self.assertEqual(status, 0, err)
        with open(self.memory_path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["facts"], [])
        self.assertFalse(os.path.exists(self.control), "remember and forget do not start the daemon")

    def test_a_broken_memory_file_is_reported_not_overwritten(self):
        os.makedirs(os.path.dirname(self.memory_path), exist_ok=True)
        with open(self.memory_path, "w", encoding="utf-8") as handle:
            handle.write("{broken")
        status, _out, err = run_cli(self.env, "remember", "a fact")
        self.assertEqual(status, 1)
        self.assertIn("not readable", err)
        with open(self.memory_path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{broken")

    def test_the_memory_file_location_is_the_environment_constant(self):
        self.assertEqual(memory.memory_path({"GAME_CONTROL_MEMORY": self.memory_path}), self.memory_path)


if __name__ == "__main__":
    unittest.main()
