"""The guide helper: video search, result cards, stream resolution and picture-in-picture corners.

Pure functions plus one subprocess runner. The runner is passed in, so the tests use a fake yt-dlp.

- search_videos: `yt-dlp "ytsearchN:<query>" --dump-json --flat-playlist`, one video per line:
  id, title, channel, duration, thumbnail, page URL.
- validate_cards: the items the agent passes to `kde-agent cards` (or a search result), numbered 1..N.
- resolve_stream: `yt-dlp -g -f "best[height<=480][acodec!=none][vcodec!=none]" <page>`, the progressive
  stream URL that QtMultimedia plays in the overlay (overlay/pip is the player; see README). The URL is
  probed first (wait_for_stream): YouTube refuses a new URL with HTTP 403 for a second or two.
- parse_corner: "br", "bottom right", "bottom-right" and the other three corners.
- parse_pip_size, stepped_width, default_pip_width: the player's width (854..1920, 16:9).
"""

from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
OVERLAY_DIR = os.path.normpath(os.path.join(HERE, "..", "overlay"))
if OVERLAY_DIR not in sys.path:
    sys.path.insert(0, OVERLAY_DIR)
from protocol import PIP_DEFAULT_WIDTH, clamp_pip_width  # noqa: E402

SEARCH_TIMEOUT_S = 60.0
RESOLVE_TIMEOUT_S = 60.0
# The probe of a stream URL: one request for its first bytes, 5 s at most each. A 403 (or no answer) is
# asked again every second, for about 8 s in all. 200 and 206 mean the stream answers.
PROBE_TIMEOUT_S = 5.0
PROBE_TOTAL_S = 8.0
PROBE_RETRY_S = 1.0
PROBE_OK = (200, 206)
PROBE_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
# The picture-in-picture's size words (kde-agent pip size small|medium|large) and the step of bigger|smaller.
PIP_SIZE_WORDS = {"small": 854, "medium": 1280, "large": 1600}
PIP_STEP_WORDS = ("bigger", "smaller")
PIP_STEP = 0.25
PIP_WIDTH_ENV = "KDE_AGENT_PIP_WIDTH"
DEFAULT_COUNT = 5
MAX_COUNT = 9
STREAM_FORMAT = "best[height<=480][acodec!=none][vcodec!=none]"
STREAM_FALLBACK_FORMAT = "best[height<=480]"
TITLE_CHARS = 200
CHANNEL_CHARS = 120
URL_CHARS = 600
# A progressive stream URL from yt-dlp is long (googlevideo query strings). Same limit as the overlay's
# protocol.PIP_URL_CHARS: a stream that the daemon accepts is one the overlay accepts.
STREAM_URL_CHARS = 4_000
CORNERS = ("tl", "tr", "bl", "br")
CORNER_WORDS = {
    "top left": "tl", "top-left": "tl", "upper left": "tl", "left top": "tl",
    "top right": "tr", "top-right": "tr", "upper right": "tr", "right top": "tr",
    "bottom left": "bl", "bottom-left": "bl", "lower left": "bl", "left bottom": "bl",
    "bottom right": "br", "bottom-right": "br", "lower right": "br", "right bottom": "br",
}
_YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

Runner = Callable[[list[str], float], tuple[int, str, str]]
# One request for a stream's first bytes: the HTTP status, or None when nothing answered.
StatusFetcher = Callable[[str], Optional[int]]
# Checks a stream URL before the player gets it: returns when it answers, raises GuideError when it does not.
Prober = Callable[[str], None]


class GuideError(Exception):
    """A search, a resolve or a card that cannot be used. The message is shown to the operator."""


def run_command(argv: list[str], timeout: float) -> tuple[int, str, str]:
    """Run one program and return (exit code, stdout, stderr). A missing program is an error."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as err:
        raise GuideError(f"{argv[0]} is not installed") from err
    except subprocess.TimeoutExpired as err:
        raise GuideError(f"{argv[0]} did not answer within {int(timeout)} s") from err
    return done.returncode, done.stdout, done.stderr


def fetch_status(url: str) -> Optional[int]:
    """One request for the first 1 KiB of a stream: its HTTP status, or None when nothing answered in time."""
    request = urllib.request.Request(url, headers={"Range": "bytes=0-1023", "User-Agent": PROBE_USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT_S) as response:
            return int(response.status)
    except urllib.error.HTTPError as err:
        return err.code
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        return None


def _names_youtube(url: str) -> bool:
    host = re.sub(r"^[a-z]+://", "", url).split("/", 1)[0].lower()
    return "youtube" in host or "googlevideo" in host or "ytimg" in host


def wait_for_stream(
    url: str,
    fetch: Optional[StatusFetcher] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Wait until the stream URL answers (HTTP 200 or 206). GuideError when it is still refused.

    A 403, a 5xx or no answer is asked again each PROBE_RETRY_S, for about PROBE_TOTAL_S. Any other
    status is refused at once: the URL is not a stream. `fetch`, `sleep` and `clock` are injectable.
    """
    ask = fetch if fetch is not None else fetch_status
    start = clock()
    while True:
        status = ask(url)
        if status in PROBE_OK:
            return
        if status is not None and status != 403 and not 500 <= status < 600:
            raise GuideError(f"the video site answered HTTP {status} for the stream")
        if clock() - start >= PROBE_TOTAL_S:
            break
        sleep(PROBE_RETRY_S)
    site = "YouTube" if _names_youtube(url) else "the video site"
    if status is None:
        raise GuideError("the video stream did not answer")
    raise GuideError(f"{site} refused the video stream (HTTP {status})")


def clean_text(value: Any, limit: int) -> str:
    """A text field as one line, without control characters, at most `limit` characters."""
    if not isinstance(value, str):
        return ""
    return " ".join(_CONTROL.sub(" ", value).split())[:limit]


def web_url(value: Any, limit: int = URL_CHARS) -> str:
    """The URL when it is http(s), has no spaces and is at most `limit` characters, else ""."""
    if not isinstance(value, str) or len(value) > limit:
        return ""
    if not value.startswith(("http://", "https://")) or any(c.isspace() for c in value):
        return ""
    return value


def format_duration(seconds: Any) -> str:
    """Seconds as h:mm:ss or m:ss. "" when unknown."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds < 0:
        return ""
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _thumbnail(raw: dict, video_id: str) -> str:
    """The largest thumbnail of a search result, else YouTube's standard one for the id."""
    best, best_size = "", -1
    thumbnails = raw.get("thumbnails")
    if isinstance(thumbnails, list):
        for entry in thumbnails:
            if not isinstance(entry, dict):
                continue
            url = web_url(entry.get("url"))
            size = entry.get("width") if isinstance(entry.get("width"), int) else 0
            if url and size >= best_size:
                best, best_size = url, size
    if best:
        return best
    if _YOUTUBE_ID.match(video_id):
        return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    return ""


def normalize_video(raw: Any) -> Optional[dict]:
    """One yt-dlp search line as a video: id, title, channel, duration, thumb, url. None without a page."""
    if not isinstance(raw, dict):
        return None
    video_id = clean_text(raw.get("id"), 64)
    page = web_url(raw.get("webpage_url")) or web_url(raw.get("url"))
    if not page and _YOUTUBE_ID.match(video_id):
        page = f"https://www.youtube.com/watch?v={video_id}"
    if not page:
        return None
    duration = raw.get("duration")
    seconds = int(duration) if isinstance(duration, (int, float)) and not isinstance(duration, bool) else None
    return {
        "id": video_id,
        "title": clean_text(raw.get("title"), TITLE_CHARS) or "(no title)",
        "channel": clean_text(raw.get("channel") or raw.get("uploader"), CHANNEL_CHARS),
        "duration": format_duration(seconds) or clean_text(raw.get("duration_string"), 32),
        "thumb": _thumbnail(raw, video_id),
        "url": page,
        "source": "YouTube",
    }


def search_command(query: str, count: int) -> list[str]:
    return [
        "yt-dlp",
        f"ytsearch{count}:{query}",
        "--dump-json",
        "--flat-playlist",
        "--no-warnings",
        "--skip-download",
    ]


def parse_search(output: str) -> list[dict]:
    """The videos of yt-dlp's output, one JSON object per line. Lines that are not objects are skipped."""
    videos: list[dict] = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        video = normalize_video(raw)
        if video is not None:
            videos.append(video)
    return videos


def search_videos(query: str, count: int = DEFAULT_COUNT, runner: Runner = run_command) -> list[dict]:
    """Up to `count` videos for `query`. GuideError when the search fails or finds nothing."""
    text = clean_text(query, 300)
    if not text:
        raise GuideError("the search needs a query")
    count = min(max(int(count), 1), MAX_COUNT)
    code, out, err = runner(search_command(text, count), SEARCH_TIMEOUT_S)
    if code != 0:
        detail = " ".join(err.split())[-300:] or f"exit code {code}"
        raise GuideError(f"the video search failed: {detail}")
    videos = parse_search(out)[:count]
    if not videos:
        raise GuideError(f"the video search found nothing for {text!r}")
    return videos


def stream_url(value: Any) -> str:
    """The stream URL the player gets: http(s), no spaces, at most STREAM_URL_CHARS."""
    return web_url(value, STREAM_URL_CHARS)


def resolve_stream(page: str, runner: Runner = run_command, probe: Optional[Prober] = None) -> str:
    """The progressive stream URL of a video page (yt-dlp -g), checked by `probe` (wait_for_stream).

    GuideError when yt-dlp finds no stream, or when the stream is still refused after the probe's wait.
    """
    url = web_url(page)
    if not url:
        raise GuideError("a video needs an http(s) page URL")
    for fmt in (STREAM_FORMAT, STREAM_FALLBACK_FORMAT):
        argv = ["yt-dlp", "-g", "-f", fmt, "--no-playlist", "--no-warnings", url]
        code, out, _err = runner(argv, RESOLVE_TIMEOUT_S)
        if code == 0:
            for line in out.splitlines():
                candidate = stream_url(line.strip())
                if candidate:
                    (probe or wait_for_stream)(candidate)
                    return candidate
    raise GuideError("yt-dlp found no playable stream for that video")


def parse_pip_size(value: Any) -> dict:
    """The size request of `kde-agent pip size`: {"width": W} or {"step": "bigger" | "smaller"}.

    A width is a number of pixels (clamped to 854..1920 by the daemon), or a word: small, medium, large.
    GuideError for anything else.
    """
    key = " ".join(value.strip().lower().split()) if isinstance(value, str) else ""
    if key in PIP_STEP_WORDS:
        return {"step": key}
    if key in PIP_SIZE_WORDS:
        return {"width": PIP_SIZE_WORDS[key]}
    digits = key[:-2] if key.endswith("px") else key
    if re.fullmatch(r"[0-9]+", digits):
        return {"width": clamp_pip_width(int(digits))}
    raise GuideError("a size is a width in pixels (854 to 1920), small, medium, large, bigger or smaller")


def stepped_width(current: int, step: str) -> int:
    """The width one step bigger or smaller: 25 % of the current width, kept in 854..1920."""
    factor = 1 + PIP_STEP if step == "bigger" else 1 - PIP_STEP
    return clamp_pip_width(int(current * factor + 0.5))


def default_pip_width(env: dict[str, str]) -> int:
    """KDE_AGENT_PIP_WIDTH: a width or a size word. Anything else, or nothing, is the default (854)."""
    value = (env.get(PIP_WIDTH_ENV) or "").strip()
    if not value:
        return PIP_DEFAULT_WIDTH
    try:
        request = parse_pip_size(value)
    except GuideError:
        return PIP_DEFAULT_WIDTH
    return request.get("width", PIP_DEFAULT_WIDTH)


def validate_cards(raw: Any) -> list[dict]:
    """The cards the agent gives: a list, or {"items": [...]}. Each needs a title. Numbered 1..N.

    An item may carry `url` (the page; needed to play it), `thumb`, `channel`, `duration` (text or
    seconds) and `id`. At most MAX_COUNT cards; more are cut. GuideError for a bad list.
    """
    items = raw.get("items") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not items:
        raise GuideError("cards need a non-empty list of items")
    cards: list[dict] = []
    for entry in items[:MAX_COUNT]:
        if not isinstance(entry, dict):
            raise GuideError("each card must be an object")
        title = clean_text(entry.get("title"), TITLE_CHARS)
        if not title:
            raise GuideError("each card needs a title")
        duration = entry.get("duration")
        if isinstance(duration, (int, float)) and not isinstance(duration, bool):
            duration = format_duration(duration)
        cards.append({
            "n": len(cards) + 1,
            "id": clean_text(entry.get("id"), 64),
            "title": title,
            "channel": clean_text(entry.get("channel") or entry.get("uploader"), CHANNEL_CHARS),
            "duration": clean_text(duration, 32),
            "thumb": web_url(entry.get("thumb")),
            "url": web_url(entry.get("url")) or (f"https://www.youtube.com/watch?v={entry['id']}" if _YOUTUBE_ID.match(str(entry.get("id", ""))) else ""),
        })
    return cards


def overlay_cards(cards: list[dict]) -> list[dict]:
    """The card fields the overlay shows (no page URL: the overlay never needs it)."""
    return [{key: card[key] for key in ("n", "title", "channel", "duration", "thumb")} for card in cards]


def parse_corner(text: Any) -> str:
    """A corner code (tl, tr, bl, br) from a code or words. GuideError for anything else."""
    if not isinstance(text, str):
        raise GuideError("a corner is one of tl, tr, bl, br")
    key = " ".join(text.lower().replace("-", " ").replace("_", " ").split())
    if key in CORNERS:
        return key
    if key.replace(" ", "") in CORNERS:
        return key.replace(" ", "")
    if key in CORNER_WORDS:
        return CORNER_WORDS[key]
    raise GuideError("a corner is one of: top left, top right, bottom left, bottom right")
