"""The guide helper: video search, result cards, stream resolution and picture-in-picture corners.

Pure functions plus one subprocess runner. The runner is passed in, so the tests use a fake yt-dlp.

- search_videos: `yt-dlp "ytsearchN:<query>" --dump-json --flat-playlist`, one video per line:
  id, title, channel, duration, thumbnail, page URL.
- validate_cards: the items the agent passes to `kde-agent cards` (or a search result), numbered 1..N.
- resolve_stream: `yt-dlp -g -f "best[height<=480][acodec!=none][vcodec!=none]" <page>`, the progressive
  stream URL that QtMultimedia plays in the overlay (overlay/pip is the player; see README).
- parse_corner: "br", "bottom right", "bottom-right" and the other three corners.
"""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any, Callable, Optional

SEARCH_TIMEOUT_S = 60.0
RESOLVE_TIMEOUT_S = 60.0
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


def resolve_stream(page: str, runner: Runner = run_command) -> str:
    """The progressive stream URL of a video page (yt-dlp -g). GuideError when there is none."""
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
                    return candidate
    raise GuideError("yt-dlp found no playable stream for that video")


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
