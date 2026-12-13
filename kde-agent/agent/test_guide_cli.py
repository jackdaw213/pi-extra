"""The guide and memory commands of kde-agent, against a real daemon process (agentd.py) and the fake Pi.

yt-dlp is replaced by a fake runner (guide.run_command is patched): no network, no video is played.
The pill directory is temporary and the overlay is off; KDE_AGENT_DRY_RUN=1 keeps the picture-in-picture
from reaching any overlay. The memory file is temporary (KDE_AGENT_MEMORY).
"""

import contextlib
import io
import json
import os
import shutil
import threading
import time
import unittest
from unittest import mock

import guide
import kde_agent
import memory
from fixtures import agent_environment, make_agent_dir, new_root, send_event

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


def fake_fetch(url):
    """The stream answers at once (the probe of the stream URL): no network in the tests."""
    return 206


def run_cli(env, *argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(guide, "run_command", fake_yt_dlp), \
            mock.patch.object(guide, "fetch_status", fake_fetch):
        status = kde_agent.main(list(argv), env=env)
    return status, out.getvalue(), err.getvalue()


class PipWaitTests(unittest.TestCase):
    """`pip choose` and `pip play` wait for the player's report, through the daemon (a real daemon process).

    The overlay is not started (KDE_AGENT_OVERLAY=off); a helper thread plays its part: when the daemon shows
    the video as starting, the helper sends the player's report to pill-events.sock, as the overlay does.
    """

    def setUp(self):
        self.root = new_root()
        self.pill_dir = os.path.join(self.root, "pills")
        os.makedirs(self.pill_dir, mode=0o700)
        make_agent_dir(self.root)
        self.env = agent_environment(self.root, self.pill_dir, extra={"KDE_AGENT_MEMORY": os.path.join(self.root, "memory.json")})
        self.control = os.path.join(self.pill_dir, "agent.sock")
        self.assertNotIn("KDE_AGENT_DRY_RUN", self.env)
        status, _out, err = run_cli(self.env, "search", "--show", "portal")
        self.assertEqual(status, 0, err)

    def tearDown(self):
        if os.path.exists(self.control):
            kde_agent.request(self.control, {"cmd": "quit"}, timeout=5)
            end = time.monotonic() + 5
            while os.path.exists(self.control) and time.monotonic() < end:
                time.sleep(0.05)
        shutil.rmtree(self.root, ignore_errors=True)

    def player_answers(self, record):
        """A helper thread: once the daemon shows the video as starting, the player's report is sent."""

        def run():
            end = time.monotonic() + 10
            while time.monotonic() < end:
                state = (kde_agent.request(self.control, {"cmd": "status"}, timeout=5) or {}).get("pip") or {}
                if state.get("status") == "starting":
                    send_event(self.pill_dir, dict({"event": "pip"}, **record))
                    return
                time.sleep(0.02)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        return worker

    def test_choose_waits_for_the_player_and_says_it_plays(self):
        helper = self.player_answers({"state": "playing", "url": STREAM})
        status, out, err = run_cli(self.env, "pip", "choose", "2", "--corner", "bl")
        helper.join(5)
        self.assertEqual(status, 0, err)
        self.assertEqual(out.strip(), "kde-agent: playing Portal guide 2 in the bl corner")
        self.assertEqual(kde_agent.request(self.control, {"cmd": "status"}, timeout=5)["pip"]["status"], "playing")

    def test_a_player_error_is_printed_and_fails_the_command(self):
        helper = self.player_answers({"state": "error", "text": "Could not open file", "url": STREAM})
        status, out, err = run_cli(self.env, "pip", "choose", "2")
        helper.join(5)
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.strip(), "kde-agent: the video did not play: Could not open file")

    def test_no_answer_in_time_fails_the_command(self):
        with mock.patch.object(kde_agent, "PIP_WAIT_S", 1.0):
            status, out, err = run_cli(self.env, "pip", "choose", "2")
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(err.strip(), "kde-agent: the player gave no answer in 1 s")

    def test_pip_play_waits_too(self):
        helper = self.player_answers({"state": "playing", "url": STREAM})
        status, out, err = run_cli(self.env, "pip", "play", "https://www.youtube.com/watch?v=vid00000003", "--title", "Third")
        helper.join(5)
        self.assertEqual(status, 0, err)
        self.assertEqual(out.strip(), "kde-agent: playing Third in the br corner")

    def test_a_chain_of_choose_and_corner_runs_in_order(self):
        helper = self.player_answers({"state": "playing", "url": STREAM})
        status, _out, err = run_cli(self.env, "pip", "choose", "2")
        helper.join(5)
        self.assertEqual(status, 0, err)
        self.assertEqual(run_cli(self.env, "pip", "corner", "tr")[0], 0)
        self.assertEqual(kde_agent.request(self.control, {"cmd": "status"}, timeout=5)["pip"]["corner"], "tr")


class GuideCliTests(unittest.TestCase):
    def setUp(self):
        self.root = new_root()
        self.pill_dir = os.path.join(self.root, "pills")
        os.makedirs(self.pill_dir, mode=0o700)
        make_agent_dir(self.root)
        self.memory_path = os.path.join(self.root, "memory", "memory.json")
        self.env = agent_environment(self.root, self.pill_dir, extra={"KDE_AGENT_DRY_RUN": "1", "KDE_AGENT_MEMORY": self.memory_path})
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

    def test_pip_size_words_and_steps_change_the_width_the_daemon_keeps(self):
        status, out, _err = run_cli(self.env, "pip", "size", "bigger")
        self.assertEqual(status, 0)
        self.assertIn("picture-in-picture size 1068 x 601", out)
        self.assertEqual(run_cli(self.env, "pip", "size", "large")[1].strip(), "kde-agent: picture-in-picture size 1600 x 900")
        self.assertEqual(run_cli(self.env, "pip", "size", "5000")[1].strip(), "kde-agent: picture-in-picture size 1920 x 1080")
        self.assertEqual(run_cli(self.env, "pip", "size", "small")[1].strip(), "kde-agent: picture-in-picture size 854 x 480")
        self.assertEqual(run_cli(self.env, "pip", "size", "smaller")[1].strip(), "kde-agent: picture-in-picture size 854 x 480")
        self.assertEqual(self.status()["pip_width"], 854)

    def test_a_bad_size_is_refused_before_the_daemon_is_asked(self):
        status, _out, err = run_cli(self.env, "pip", "size", "huge")
        self.assertEqual(status, 1)
        self.assertIn("a size is a width in pixels", err)
        self.assertFalse(os.path.exists(self.control), "a refused size does not start the daemon")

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
        self.assertEqual(memory.memory_path({"KDE_AGENT_MEMORY": self.memory_path}), self.memory_path)


if __name__ == "__main__":
    unittest.main()
