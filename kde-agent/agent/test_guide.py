"""The guide helper's pure parts (guide.py): search output, cards, stream resolution, corners.

The yt-dlp runner is a fake: no network, no program is run.
"""

import io
import json
import unittest
from unittest import mock

import guide
from protocol import pip_height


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
    def setUp(self):
        # The stream probe asks the stream's server: a fake here, so no test touches the network.
        patcher = mock.patch.object(guide, "fetch_status", lambda url: 206)
        patcher.start()
        self.addCleanup(patcher.stop)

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


STREAM_URL = "https://rr3.googlevideo.com/videoplayback?itag=18&id=stream"


class FakeClock:
    """A clock that the fake sleep advances: the probe's waits take no time."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class ProbeTests(unittest.TestCase):
    """The probe of a stream URL (wait_for_stream): the answers are fakes, no request is sent."""

    def setUp(self):
        self.clock = FakeClock()

    def probe(self, answers, url=STREAM_URL):
        """Probe with the given answers in turn (the last one repeats). Returns the URLs asked."""
        asked = []

        def fetch(value):
            asked.append(value)
            return answers[min(len(asked), len(answers)) - 1]

        guide.wait_for_stream(url, fetch=fetch, sleep=self.clock.sleep, clock=self.clock)
        return asked

    def test_a_stream_that_answers_at_once_is_ready(self):
        self.assertEqual(len(self.probe([206])), 1)
        self.assertEqual(self.probe([200]), [STREAM_URL])
        self.assertEqual(self.clock.sleeps, [])

    def test_a_403_is_asked_again_each_second_until_the_stream_answers(self):
        asked = self.probe([403, 403, 206])
        self.assertEqual(len(asked), 3)
        self.assertEqual(self.clock.sleeps, [guide.PROBE_RETRY_S, guide.PROBE_RETRY_S])

    def test_a_refused_stream_gives_up_after_about_eight_seconds_and_says_so(self):
        with self.assertRaisesRegex(guide.GuideError, r"YouTube refused the video stream \(HTTP 403\)"):
            self.probe([403])
        self.assertEqual(self.clock.now, guide.PROBE_TOTAL_S)
        self.assertEqual(len(self.clock.sleeps), int(guide.PROBE_TOTAL_S))

    def test_no_answer_is_asked_again_and_then_named(self):
        self.assertEqual(len(self.probe([None, None, 206])), 3)
        with self.assertRaisesRegex(guide.GuideError, "did not answer"):
            self.probe([None])

    def test_a_server_error_is_asked_again(self):
        self.assertEqual(len(self.probe([503, 206])), 2)

    def test_another_status_is_refused_at_once(self):
        with self.assertRaisesRegex(guide.GuideError, "answered HTTP 404"):
            self.probe([404])
        self.assertEqual(self.clock.sleeps, [], "no wait for a status that will not change")

    def test_a_refusal_from_another_site_does_not_name_youtube(self):
        with self.assertRaisesRegex(guide.GuideError, r"the video site refused the video stream \(HTTP 403\)"):
            self.probe([403], url="https://video.example/watch/v.mp4")

    def test_resolve_probes_the_stream_it_found_and_returns_it(self):
        runner = FakeYtDlp([("best[height<=480][acodec", (0, STREAM_URL + "\n", ""))])
        asked = []
        url = guide.resolve_stream("https://www.youtube.com/watch?v=dYO9_MoU4Vw", runner=runner, probe=asked.append)
        self.assertEqual(url, STREAM_URL)
        self.assertEqual(asked, [STREAM_URL])

    def test_a_refused_stream_fails_the_resolve(self):
        runner = FakeYtDlp([("best[height<=480][acodec", (0, STREAM_URL + "\n", ""))])

        def refuse(url):
            raise guide.GuideError("YouTube refused the video stream (HTTP 403)")

        with self.assertRaisesRegex(guide.GuideError, "HTTP 403"):
            guide.resolve_stream("https://www.youtube.com/watch?v=dYO9_MoU4Vw", runner=runner, probe=refuse)

    def test_the_default_probe_is_the_stream_wait(self):
        runner = FakeYtDlp([("best[height<=480][acodec", (0, STREAM_URL + "\n", ""))])
        with mock.patch.object(guide, "wait_for_stream") as wait:
            guide.resolve_stream("https://www.youtube.com/watch?v=dYO9_MoU4Vw", runner=runner)
        wait.assert_called_once_with(STREAM_URL)


class FetchStatusTests(unittest.TestCase):
    """fetch_status with urlopen replaced: the request has the range and the browser agent; no network."""

    def test_the_request_asks_for_the_first_bytes_with_a_browser_agent(self):
        seen = []

        class Answer:
            status = 206

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def fake_open(request, timeout):
            seen.append((request, timeout))
            return Answer()

        with mock.patch.object(guide.urllib.request, "urlopen", fake_open):
            self.assertEqual(guide.fetch_status(STREAM_URL), 206)
        request, timeout = seen[0]
        self.assertEqual(request.get_header("Range"), "bytes=0-1023")
        self.assertIn("Mozilla", request.get_header("User-agent"))
        self.assertEqual(timeout, guide.PROBE_TIMEOUT_S)

    def test_a_refusal_is_its_status_and_a_silent_server_is_none(self):
        def refused(request, timeout):
            error = guide.urllib.error.HTTPError(request.full_url, 403, "Forbidden", None, io.BytesIO(b""))
            try:
                raise error
            finally:
                error.close()

        def silent(request, timeout):
            raise guide.urllib.error.URLError("timed out")

        with mock.patch.object(guide.urllib.request, "urlopen", refused):
            self.assertEqual(guide.fetch_status(STREAM_URL), 403)
        with mock.patch.object(guide.urllib.request, "urlopen", silent):
            self.assertIsNone(guide.fetch_status(STREAM_URL))
        with mock.patch.object(guide.urllib.request, "urlopen", lambda request, timeout: (_ for _ in ()).throw(TimeoutError())):
            self.assertIsNone(guide.fetch_status(STREAM_URL))


class PipSizeTests(unittest.TestCase):
    """The player's size: 854x480 at least, 1920x1080 at most, 16:9; the words and the steps of `pip size`."""

    def test_the_words_and_the_numbers_are_widths(self):
        self.assertEqual(guide.parse_pip_size("small"), {"width": 854})
        self.assertEqual(guide.parse_pip_size("medium"), {"width": 1280})
        self.assertEqual(guide.parse_pip_size(" Large "), {"width": 1600})
        self.assertEqual(guide.parse_pip_size("1280"), {"width": 1280})
        self.assertEqual(guide.parse_pip_size("1280px"), {"width": 1280})

    def test_a_number_outside_the_limits_is_clamped(self):
        self.assertEqual(guide.parse_pip_size("0"), {"width": 854})
        self.assertEqual(guide.parse_pip_size("5000"), {"width": 1920})

    def test_bigger_and_smaller_are_steps(self):
        self.assertEqual(guide.parse_pip_size("bigger"), {"step": "bigger"})
        self.assertEqual(guide.parse_pip_size("SMALLER"), {"step": "smaller"})

    def test_anything_else_is_refused(self):
        for bad in ("", "huge", "-5", "12.5", "1280x720", None):
            with self.subTest(value=bad), self.assertRaisesRegex(guide.GuideError, "a size is a width"):
                guide.parse_pip_size(bad)

    def test_a_step_is_a_quarter_of_the_width_within_the_limits(self):
        self.assertEqual(guide.stepped_width(854, "bigger"), 1068)
        self.assertEqual(guide.stepped_width(1068, "smaller"), 854)
        self.assertEqual(guide.stepped_width(1280, "bigger"), 1600)
        self.assertEqual(guide.stepped_width(1600, "smaller"), 1200)
        self.assertEqual(guide.stepped_width(1600, "bigger"), 1920)
        self.assertEqual(guide.stepped_width(854, "smaller"), 854)

    def test_the_default_width_comes_from_the_environment(self):
        self.assertEqual(guide.default_pip_width({}), 854)
        self.assertEqual(guide.default_pip_width({"KDE_AGENT_PIP_WIDTH": ""}), 854)
        self.assertEqual(guide.default_pip_width({"KDE_AGENT_PIP_WIDTH": "1280"}), 1280)
        self.assertEqual(guide.default_pip_width({"KDE_AGENT_PIP_WIDTH": "large"}), 1600)
        self.assertEqual(guide.default_pip_width({"KDE_AGENT_PIP_WIDTH": "1000000"}), 1920, "clamped")
        self.assertEqual(guide.default_pip_width({"KDE_AGENT_PIP_WIDTH": "junk"}), 854, "not a size: the default")

    def test_the_height_is_sixteen_to_nine(self):
        self.assertEqual([pip_height(w) for w in (854, 1068, 1280, 1600, 1920)], [480, 601, 720, 900, 1080])


if __name__ == "__main__":
    unittest.main()
