"""The guide's pill messages and state in the overlay (protocol.py, scene_guide.py). No Qt.

The cards strip and the picture-in-picture player are separate kinds from the pill's own; these tests
check what the overlay accepts from the agent, and when the strip hides.
"""

import json
import unittest

from protocol import PILL_KINDS, PILL_STATES, encode_pip_event, parse_pill, pip_height
from scene_guide import CARD_HEIGHT, CARD_MIN_WIDTH, CARD_WIDTH, CARDS_HIDE_AFTER_S, Cards, Pip, fit_pip_width


def datagram(record):
    return json.dumps(record).encode("utf-8")


def card(n, **extra):
    item = {"n": n, "title": f"Video {n}", "channel": "chan", "duration": "4:12", "thumb": "https://i.ytimg.com/vi/x/hq.jpg"}
    item.update(extra)
    return item


class ProtocolTests(unittest.TestCase):
    def test_the_pill_kinds_include_the_guide_and_the_voice_states(self):
        self.assertIn("cards", PILL_KINDS)
        self.assertIn("pip", PILL_KINDS)
        # kde-agent talk has its own states (listening, hearing, transcribing): the island shows them.
        for state in ("listening", "hearing", "transcribing"):
            self.assertIn(state, PILL_STATES)

    def test_cards_show_keeps_the_numbered_items(self):
        message = parse_pill(datagram({"kind": "cards", "state": "show", "items": [card(1), card(2)]}))
        self.assertEqual(message.kind, "cards")
        self.assertEqual([item["n"] for item in message.items], [1, 2])
        self.assertEqual(message.items[0]["title"], "Video 1")
        self.assertEqual(message.items[0]["thumb"], "https://i.ytimg.com/vi/x/hq.jpg")

    def test_bad_items_are_dropped_and_an_empty_show_is_refused(self):
        message = parse_pill(datagram({"kind": "cards", "state": "show", "items": [card(0), "x", card(3, thumb="javascript:x"), card(4)]}))
        self.assertEqual([item["n"] for item in message.items], [3, 4])
        self.assertEqual(message.items[0]["thumb"], "", "a thumbnail that is not http(s) is dropped")
        self.assertIsNone(parse_pill(datagram({"kind": "cards", "state": "show", "items": []})))
        self.assertIsNone(parse_pill(datagram({"kind": "cards", "state": "shuffle"})))

    def test_cards_are_capped_and_text_is_capped(self):
        many = [card(n) for n in range(1, 10)] + [card(9)]
        self.assertEqual(len(parse_pill(datagram({"kind": "cards", "state": "show", "items": many})).items), 9)
        long = card(1, title="x" * 900)
        self.assertEqual(len(parse_pill(datagram({"kind": "cards", "state": "show", "items": [long]})).items[0]["title"]), 200)

    def test_hide_carries_no_items(self):
        message = parse_pill(datagram({"kind": "cards", "state": "hide", "items": [card(1)]}))
        self.assertEqual(message.state, "hide")
        self.assertEqual(message.items, [])

    def test_pip_play_needs_a_web_stream_and_a_known_corner(self):
        message = parse_pill(datagram({"kind": "pip", "state": "play", "url": "https://rr1.googlevideo.com/v?x=1", "text": "T", "corner": "tl"}))
        self.assertEqual((message.url, message.corner, message.text), ("https://rr1.googlevideo.com/v?x=1", "tl", "T"))
        self.assertIsNone(parse_pill(datagram({"kind": "pip", "state": "play", "url": "file:///etc/passwd"})))
        self.assertIsNone(parse_pill(datagram({"kind": "pip", "state": "play"})))
        message = parse_pill(datagram({"kind": "pip", "state": "play", "url": "https://a.example/v", "corner": "middle"}))
        self.assertEqual(message.corner, "br", "an unknown corner falls back to bottom right")

    def test_pip_controls(self):
        self.assertEqual(parse_pill(datagram({"kind": "pip", "state": "pause"})).state, "pause")
        self.assertEqual(parse_pill(datagram({"kind": "pip", "state": "resume"})).state, "resume")
        self.assertEqual(parse_pill(datagram({"kind": "pip", "state": "close"})).state, "close")
        self.assertEqual(parse_pill(datagram({"kind": "pip", "state": "corner", "corner": "bl"})).corner, "bl")
        self.assertIsNone(parse_pill(datagram({"kind": "pip", "state": "corner", "corner": "centre"})))
        self.assertIsNone(parse_pill(datagram({"kind": "pip", "state": "explode"})))

    def test_the_size_message_keeps_the_width_within_854_and_1920(self):
        self.assertEqual(parse_pill(datagram({"kind": "pip", "state": "size", "width": 1280})).width, 1280)
        self.assertEqual(parse_pill(datagram({"kind": "pip", "state": "size", "width": 5000})).width, 1920)
        self.assertEqual(parse_pill(datagram({"kind": "pip", "state": "size", "width": 10})).width, 854)
        self.assertIsNone(parse_pill(datagram({"kind": "pip", "state": "size"})), "a size needs a width")
        self.assertIsNone(parse_pill(datagram({"kind": "pip", "state": "size", "width": "wide"})))

    def test_the_height_is_sixteen_to_nine(self):
        self.assertEqual([pip_height(w) for w in (854, 1280, 1600, 1920)], [480, 720, 900, 1080])

    def test_the_player_reports_go_to_the_daemon_as_one_line_each(self):
        self.assertEqual(json.loads(encode_pip_event("playing")), {"event": "pip", "state": "playing"})
        error = json.loads(encode_pip_event("error", "Could not open file", "https://rr1.googlevideo.com/v?x=1"))
        self.assertEqual(error, {"event": "pip", "state": "error", "text": "Could not open file", "url": "https://rr1.googlevideo.com/v?x=1"})
        self.assertEqual(len(json.loads(encode_pip_event("error", "x" * 900))["text"]), 200)
        with self.assertRaises(ValueError):
            encode_pip_event("paused")


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class CardsStateTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.cards = Cards(self.clock)

    def show(self, items=None):
        message = parse_pill(datagram({"kind": "cards", "state": "show", "items": items or [card(1), card(2)]}))
        self.cards.apply(message, self.clock.now)

    def test_show_then_hide_by_a_choice(self):
        self.show()
        self.assertTrue(self.cards.visible)
        self.cards.apply(parse_pill(datagram({"kind": "cards", "state": "hide"})), self.clock.now)
        self.assertFalse(self.cards.visible)

    def test_the_strip_hides_by_itself_after_sixty_seconds(self):
        self.assertEqual(CARDS_HIDE_AFTER_S, 60.0)
        self.show()
        self.clock.now += 59.9
        self.cards.tick(self.clock.now)
        self.assertTrue(self.cards.visible)
        self.clock.now += 0.2
        self.cards.tick(self.clock.now)
        self.assertFalse(self.cards.visible)

    def test_a_new_strip_restarts_the_minute(self):
        self.show()
        self.clock.now += 50
        self.show([card(1)])
        self.clock.now += 50
        self.cards.tick(self.clock.now)
        self.assertTrue(self.cards.visible)

    def test_the_strip_fits_the_output_by_shrinking_the_cards(self):
        self.show([card(n) for n in range(1, 6)])
        width, total = self.cards.layout(1920)
        self.assertEqual(width, CARD_WIDTH)
        self.assertEqual(total, 5 * CARD_WIDTH + 4 * 14)
        width, total = self.cards.layout(900)
        self.assertLessEqual(total, 900 - 16)
        self.assertGreaterEqual(width, CARD_MIN_WIDTH)
        self.assertEqual(CARD_HEIGHT, 230)

    def test_the_strip_is_empty_without_items(self):
        self.assertEqual(self.cards.layout(1920), (CARD_WIDTH, 0))


class PipStateTests(unittest.TestCase):
    def play(self, pip, url="https://rr1.googlevideo.com/v?x=1", corner="br", text="Title"):
        pip.apply(parse_pill(datagram({"kind": "pip", "state": "play", "url": url, "text": text, "corner": corner})))

    def test_play_sets_the_stream_corner_and_title(self):
        pip = Pip()
        self.assertFalse(pip.active)
        self.play(pip, corner="tl")
        self.assertTrue(pip.active)
        self.assertEqual(pip.frame(), {
            "source": "https://rr1.googlevideo.com/v?x=1", "paused": False, "corner": "tl", "title": "Title",
            "playId": 1, "videoWidth": 854, "videoHeight": 480,
        })

    def test_pause_resume_corner_and_close(self):
        pip = Pip()
        self.play(pip)
        pip.apply(parse_pill(datagram({"kind": "pip", "state": "pause"})))
        self.assertTrue(pip.frame()["paused"])
        pip.apply(parse_pill(datagram({"kind": "pip", "state": "resume"})))
        self.assertFalse(pip.frame()["paused"])
        pip.apply(parse_pill(datagram({"kind": "pip", "state": "corner", "corner": "bl"})))
        self.assertEqual(pip.frame()["corner"], "bl")
        pip.apply(parse_pill(datagram({"kind": "pip", "state": "close"})))
        self.assertFalse(pip.active)
        self.assertEqual(pip.frame()["source"], "")

    def test_controls_without_a_video_do_nothing(self):
        pip = Pip()
        pip.apply(parse_pill(datagram({"kind": "pip", "state": "pause"})))
        self.assertFalse(pip.active)
        self.assertFalse(pip.paused)

    def test_a_new_play_starts_unpaused(self):
        pip = Pip()
        self.play(pip)
        pip.apply(parse_pill(datagram({"kind": "pip", "state": "pause"})))
        self.play(pip, url="https://rr1.googlevideo.com/v?x=2")
        self.assertFalse(pip.paused)
        self.assertTrue(pip.frame()["source"].endswith("x=2"))

    def test_the_default_size_is_854_by_480_and_a_size_message_changes_it(self):
        pip = Pip()
        self.assertEqual((pip.frame()["videoWidth"], pip.frame()["videoHeight"]), (854, 480))
        pip.apply(parse_pill(datagram({"kind": "pip", "state": "size", "width": 1280})))
        self.assertEqual((pip.frame()["videoWidth"], pip.frame()["videoHeight"]), (1280, 720))

    def test_the_size_is_kept_for_the_next_video(self):
        pip = Pip()
        pip.apply(parse_pill(datagram({"kind": "pip", "state": "size", "width": 1600})))
        self.play(pip, url="https://rr1.googlevideo.com/v?x=3")
        self.assertEqual(pip.frame()["videoWidth"], 1600)

    def test_the_size_is_fitted_to_the_output_with_two_margins(self):
        self.assertEqual(fit_pip_width(1920, 1920), 1872, "1920 less 2 x 24 px")
        self.assertEqual(fit_pip_width(854, 1920), 854)
        self.assertEqual(fit_pip_width(1280, 1280), 1232)
        self.assertEqual(fit_pip_width(854, None), 854, "no output: no limit")
        self.assertEqual(fit_pip_width(854, 1000), 854)
        # An output too narrow for the minimum: the picture still fits the screen.
        self.assertEqual(fit_pip_width(854, 800), 752)
        self.assertEqual(fit_pip_width(854, 880), 832)
        pip = Pip()
        self.play(pip)
        self.assertEqual(pip.frame(output_width=1920)["videoWidth"], 854)
        narrow = pip.frame(output_width=800)
        self.assertEqual((narrow["videoWidth"], narrow["videoHeight"]), (752, 423))

    def test_each_play_counts_so_the_same_stream_starts_again(self):
        pip = Pip()
        self.play(pip)
        self.play(pip)
        self.assertEqual(pip.plays, 2)
        self.assertEqual(pip.frame()["playId"], 2)


if __name__ == "__main__":
    unittest.main()
