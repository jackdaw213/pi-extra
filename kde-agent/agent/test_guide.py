"""The guide helper's pure parts (guide.py): search output, cards, stream resolution, corners.

The yt-dlp runner is a fake: no network, no program is run.
"""

import json
import unittest

import guide


class FakeYtDlp:
    """Records each call and answers with a canned (code, stdout, stderr) per matching argument."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append((argv, timeout))
        for needle, answer in self.answers:
            if any(needle in part for part in argv):
                return answer
        return (1, "", "no answer")


SEARCH_LINES = "\n".join([
    json.dumps({
        "id": "dYO9_MoU4Vw", "title": "How to Make a NETHER PORTAL", "channel": "earthtotom",
        "duration": 68, "webpage_url": "https://www.youtube.com/watch?v=dYO9_MoU4Vw",
        "thumbnails": [{"url": "https://i.ytimg.com/a.jpg", "width": 360}, {"url": "https://i.ytimg.com/b.jpg", "width": 720}],
    }),
    "this line is not JSON",
    json.dumps({"id": "mBHv5TieD-U", "title": "Nether Portal NEED To Know", "uploader": "Prowl8413", "duration": 974}),
    json.dumps({"title": "no id and no page"}),
])


class SearchTests(unittest.TestCase):
    def test_parse_keeps_the_videos_with_a_page_and_skips_the_rest(self):
        videos = guide.parse_search(SEARCH_LINES)
        self.assertEqual([v["id"] for v in videos], ["dYO9_MoU4Vw", "mBHv5TieD-U"])
        first = videos[0]
        self.assertEqual(first["duration"], "1:08")
        self.assertEqual(first["channel"], "earthtotom")
        self.assertEqual(first["thumb"], "https://i.ytimg.com/b.jpg", "the largest thumbnail wins")
        self.assertEqual(first["url"], "https://www.youtube.com/watch?v=dYO9_MoU4Vw")
        second = videos[1]
        self.assertEqual(second["channel"], "Prowl8413", "uploader is the channel when there is none")
        self.assertEqual(second["duration"], "16:14")
        self.assertEqual(second["thumb"], "https://i.ytimg.com/vi/mBHv5TieD-U/hqdefault.jpg", "YouTube's standard thumbnail")

    def test_search_runs_yt_dlp_with_the_count_and_returns_the_list(self):
        runner = FakeYtDlp([("ytsearch", (0, SEARCH_LINES, ""))])
        videos = guide.search_videos("building a nether portal", 5, runner=runner)
        self.assertEqual(len(videos), 2)
        argv, timeout = runner.calls[0]
        self.assertEqual(argv[:2], ["yt-dlp", "ytsearch5:building a nether portal"])
        self.assertIn("--flat-playlist", argv)
        self.assertIn("--dump-json", argv)
        self.assertEqual(timeout, guide.SEARCH_TIMEOUT_S)

    def test_the_count_is_clamped_to_nine(self):
        runner = FakeYtDlp([("ytsearch", (0, SEARCH_LINES, ""))])
        guide.search_videos("q", 50, runner=runner)
        self.assertIn("ytsearch9:q", runner.calls[0][0])

    def test_a_failed_search_says_why(self):
        runner = FakeYtDlp([("ytsearch", (1, "", "ERROR: network unreachable\n"))])
        with self.assertRaises(guide.GuideError) as caught:
            guide.search_videos("q", 5, runner=runner)
        self.assertIn("network unreachable", str(caught.exception))

    def test_an_empty_search_is_an_error(self):
        runner = FakeYtDlp([("ytsearch", (0, "", ""))])
        with self.assertRaisesRegex(guide.GuideError, "found nothing"):
            guide.search_videos("q", 5, runner=runner)

    def test_an_empty_query_is_refused_before_yt_dlp_runs(self):
        runner = FakeYtDlp([])
        with self.assertRaisesRegex(guide.GuideError, "needs a query"):
            guide.search_videos("   ", 5, runner=runner)
        self.assertEqual(runner.calls, [])


class StreamTests(unittest.TestCase):
    def test_the_progressive_format_is_asked_first(self):
        runner = FakeYtDlp([("best[height<=480][acodec", (0, "https://rr1.googlevideo.com/videoplayback?x=1\n", ""))])
        url = guide.resolve_stream("https://www.youtube.com/watch?v=dYO9_MoU4Vw", runner=runner)
        self.assertEqual(url, "https://rr1.googlevideo.com/videoplayback?x=1")
        argv = runner.calls[0][0]
        self.assertEqual(argv[:3], ["yt-dlp", "-g", "-f"])
        self.assertEqual(argv[3], guide.STREAM_FORMAT)
        self.assertEqual(guide.STREAM_FORMAT, "best[height<=480][acodec!=none][vcodec!=none]")

    def test_a_video_without_a_progressive_stream_falls_back_once(self):
        runner = FakeYtDlp([
            ("[acodec", (1, "", "ERROR: requested format not available")),
            ("best[height<=480]", (0, "https://example.com/v.mp4\n", "")),
        ])
        self.assertEqual(guide.resolve_stream("https://example.com/watch", runner=runner), "https://example.com/v.mp4")
        self.assertEqual(len(runner.calls), 2)

    def test_no_stream_is_an_error(self):
        runner = FakeYtDlp([("yt-dlp", (1, "", "no"))])
        with self.assertRaisesRegex(guide.GuideError, "no playable stream"):
            guide.resolve_stream("https://www.youtube.com/watch?v=x", runner=runner)

    def test_only_http_pages_are_resolved(self):
        runner = FakeYtDlp([])
        with self.assertRaises(guide.GuideError):
            guide.resolve_stream("file:///etc/passwd", runner=runner)
        self.assertEqual(runner.calls, [])


class CardTests(unittest.TestCase):
    def test_cards_are_numbered_one_to_n_and_keep_the_page(self):
        cards = guide.validate_cards({"items": [
            {"title": "A", "channel": "c1", "duration": 68, "url": "https://www.youtube.com/watch?v=aaa", "thumb": "https://i/x.jpg"},
            {"title": "B", "id": "dYO9_MoU4Vw", "duration": "12:00"},
        ]})
        self.assertEqual([c["n"] for c in cards], [1, 2])
        self.assertEqual(cards[0]["duration"], "1:08")
        self.assertEqual(cards[1]["url"], "https://www.youtube.com/watch?v=dYO9_MoU4Vw", "a YouTube id gives its page")

    def test_a_bare_list_is_accepted_and_titles_are_required(self):
        self.assertEqual(len(guide.validate_cards([{"title": "x"}])), 1)
        with self.assertRaisesRegex(guide.GuideError, "needs a title"):
            guide.validate_cards([{"title": "   "}])
        with self.assertRaisesRegex(guide.GuideError, "non-empty list"):
            guide.validate_cards([])
        with self.assertRaisesRegex(guide.GuideError, "must be an object"):
            guide.validate_cards(["not an object"])

    def test_at_most_nine_cards(self):
        cards = guide.validate_cards([{"title": f"t{i}"} for i in range(12)])
        self.assertEqual(len(cards), guide.MAX_COUNT)

    def test_text_is_one_clean_line_and_urls_must_be_web_urls(self):
        cards = guide.validate_cards([{"title": "Line one\nline two\x00", "thumb": "javascript:alert(1)", "url": "file:///x"}])
        self.assertEqual(cards[0]["title"], "Line one line two")
        self.assertEqual(cards[0]["thumb"], "")
        self.assertEqual(cards[0]["url"], "")

    def test_the_overlay_gets_no_page_urls(self):
        cards = guide.validate_cards([{"title": "A", "url": "https://www.youtube.com/watch?v=aaa", "thumb": "https://i/x.jpg", "channel": "c", "duration": "1:00"}])
        shown = guide.overlay_cards(cards)
        self.assertEqual(set(shown[0]), {"n", "title", "channel", "duration", "thumb"})


class CornerAndTextTests(unittest.TestCase):
    def test_corners_by_code_or_words(self):
        self.assertEqual(guide.parse_corner("br"), "br")
        self.assertEqual(guide.parse_corner("Bottom-Right"), "br")
        self.assertEqual(guide.parse_corner("top left"), "tl")
        self.assertEqual(guide.parse_corner("lower left"), "bl")
        self.assertEqual(guide.parse_corner("TR"), "tr")
        with self.assertRaises(guide.GuideError):
            guide.parse_corner("middle")

    def test_durations_read_as_clock_times(self):
        self.assertEqual(guide.format_duration(3725), "1:02:05")
        self.assertEqual(guide.format_duration(68), "1:08")
        self.assertEqual(guide.format_duration(None), "")
        self.assertEqual(guide.format_duration(-1), "")
        self.assertEqual(guide.format_duration(True), "")

    def test_clean_text_collapses_whitespace_and_control_characters(self):
        self.assertEqual(guide.clean_text("a\tb\x00c   d", 10), "a b c d")
        self.assertEqual(guide.clean_text("x" * 50, 5), "xxxxx")
        self.assertEqual(guide.clean_text(None, 5), "")


if __name__ == "__main__":
    unittest.main()
