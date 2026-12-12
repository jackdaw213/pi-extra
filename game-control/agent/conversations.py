"""The KDE agent's conversations: Pi's session files, their names, and the phrases that start a new one.

Pi keeps each conversation as one JSONL file under the session dir (`pi --session-dir`, pi_command.py).
This module reads those files (the list of `kde-agent sessions`, the match of `resume` and `terminal`),
finds the phrase that starts a new conversation, and builds the command that continues one in a
terminal. It reads files and the environment; it starts nothing and writes nothing.

A file is a conversation when it has a session header and at least one question and answer (user or
assistant message). Pi also writes system messages (the prompt and tool list at the start); they do not
count. Its name is the last session_info name (the session-name extension, or /name), else the first words
of its first question, else "untitled".
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shlex
from dataclasses import dataclass
from typing import Any, Optional

LIST_MAX = 15
NAME_CHARS = 60
SHORT_ID_CHARS = 8
IDLE_NEW_ENV = "GAME_CONTROL_IDLE_NEW_S"
IDLE_NEW_S = 600.0
TERMINAL_ENV = "GAME_CONTROL_TERMINAL_CMD"
# The KDE agent puts the operator's memory in front of the question: "<memory block>\n\nOperator says: <question>".
OPERATOR_SAYS = "Operator says: "
HOST_RUN = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bin", "host-run"))
# Words that may come before a phrase ("okay, new chat"). Only these; anything else makes it a question.
FILLER = ("okay", "ok", "hey", "hi", "hello", "so", "well", "alright", "right", "um", "uh", "yes", "please")
NEW_PHRASES = ("start a new conversation", "new conversation", "start a new chat", "new chat", "start over")


def _phrase(text: str) -> str:
    return r"\s+".join(re.escape(word) for word in text.split())


# A question that STARTS with a phrase: the lead (filler, punctuation), the phrase as a whole word, then the rest.
_NEW_CONVERSATION = re.compile(
    r"^[\W_]*(?:(?:" + "|".join(FILLER) + r")\b[\W_]*)*"
    r"(?:" + "|".join(_phrase(text) for text in NEW_PHRASES) + r")\b[\W_]*(.*)\Z",
    re.IGNORECASE | re.DOTALL,
)


def new_conversation_rest(text: str) -> Optional[str]:
    """None when the question does not start with a new-conversation phrase. Else what follows the phrase ("" if nothing).

    "Okay, new chat, what is 2+2" gives "what is 2+2". "New conversation." gives "". "What is a new chat?" gives None.
    """
    match = _NEW_CONVERSATION.match(text.strip())
    return match.group(1).strip() if match else None


def idle_new_seconds(env: dict[str, str]) -> float:
    """How long the last answer may be past before the next question starts a new conversation. 0 turns it off."""
    raw = (env.get(IDLE_NEW_ENV) or "").strip()
    if not raw:
        return IDLE_NEW_S
    try:
        return max(0.0, float(raw))
    except ValueError:
        return IDLE_NEW_S


def same_file(a: Optional[str], b: Optional[str]) -> bool:
    if not a or not b:
        return False
    return os.path.realpath(a) == os.path.realpath(b)


def open_in_process(path: str, proc: str = "/proc") -> Optional[int]:
    """The pid of another process that was started with `--session <path>` (a terminal Pi), or None.

    Two Pi processes must never write one session file. The daemon's own Pi child is started with
    --session-dir, so it is never found here. Linux only (reads /proc); without it, nothing is found.
    """
    wanted = os.path.realpath(path)
    me = os.getpid()
    try:
        entries = os.listdir(proc)
    except OSError:
        return None
    for entry in entries:
        if not entry.isdigit() or int(entry) == me:
            continue
        try:
            with open(os.path.join(proc, entry, "cmdline"), "rb") as handle:
                raw = handle.read()
        except OSError:
            continue
        words = [word.decode("utf-8", "replace") for word in raw.split(b"\0") if word]
        for index, word in enumerate(words[:-1]):
            if word == "--session" and os.path.realpath(words[index + 1]) == wanted:
                return int(entry)
    return None


def clip(text: str, limit: int) -> str:
    clean = " ".join(text.split())
    return clean if len(clean) <= limit else clean[: limit - 3].rstrip() + "..."


def question_title(text: str) -> str:
    """The first question as a name: the memory block is left out."""
    if OPERATOR_SAYS in text:
        text = text.rsplit(OPERATOR_SAYS, 1)[1]
    return clip(text, NAME_CHARS)


def _message_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [part.get("text") for part in content if isinstance(part, dict) and part.get("type") == "text"]
        return " ".join(part for part in parts if isinstance(part, str))
    return ""


@dataclass
class Session:
    """One conversation. `last` is the file's modification time (seconds since the epoch)."""

    id: str
    path: str
    name: str
    named: bool
    last: float
    messages: int

    @property
    def short(self) -> str:
        return self.id[:SHORT_ID_CHARS]


def read_session(path: str) -> Optional[Session]:
    """The conversation in one file, or None when the file is not a Pi session."""
    try:
        stat = os.stat(path)
        handle = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return None
    sid: Optional[str] = None
    name: Optional[str] = None
    messages = 0
    first_question: Optional[str] = None
    with handle:
        for raw in handle:
            line = raw.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            kind = record.get("type")
            if kind == "session" and sid is None:
                value = record.get("id")
                sid = value if isinstance(value, str) and value else None
            elif kind == "session_info":
                value = record.get("name")
                if isinstance(value, str) and value.strip():
                    name = value.strip()
            elif kind == "message":
                message = record.get("message")
                role = message.get("role") if isinstance(message, dict) else None
                if role in ("user", "assistant"):
                    messages += 1
                if first_question is None and role == "user":
                    first_question = question_title(_message_text(message))
    if not sid:
        return None
    title = clip(name, NAME_CHARS) if name else (first_question or "untitled")
    return Session(id=sid, path=path, name=title, named=name is not None, last=stat.st_mtime, messages=messages)


def scan(directory: str, cache: dict[str, tuple[tuple[int, int], Optional[Session]]]) -> list[Session]:
    """Every conversation under the session dir, newest first. `cache` keeps files that did not change."""
    found: list[Session] = []
    seen: set[str] = set()
    for root, _dirs, files in os.walk(directory):
        for filename in files:
            if not filename.endswith(".jsonl"):
                continue
            path = os.path.join(root, filename)
            try:
                stat = os.stat(path)
            except OSError:
                continue
            seen.add(path)
            key = (stat.st_mtime_ns, stat.st_size)
            cached = cache.get(path)
            if cached is not None and cached[0] == key:
                session = cached[1]
            else:
                session = read_session(path)
                cache[path] = (key, session)
            if session is not None and session.messages > 0:
                found.append(session)
    for path in list(cache):
        if path not in seen:
            del cache[path]
    found.sort(key=lambda session: session.last, reverse=True)
    return found


@dataclass
class Match:
    """What `match` found: the one conversation, or why not (and the candidates to list)."""

    session: Optional[Session]
    error: Optional[str]
    candidates: list[Session]


def _short_list(sessions: list[Session]) -> str:
    return "; ".join(f"{session.short} {session.name}" for session in sessions)


def match(sessions: list[Session], query: str) -> Match:
    """The conversation an id prefix or some words of its name pick. Ambiguous or none: an error and the candidates."""
    text = " ".join(query.split()).lower()
    if not text:
        return Match(None, "say which conversation: an id from kde-agent sessions, or some words of its name", [])
    if " " not in text:
        by_id = [session for session in sessions if session.id.lower().startswith(text)]
        if len(by_id) == 1:
            return Match(by_id[0], None, by_id)
        if len(by_id) > 1:
            return Match(None, f"more than one conversation id starts with '{text}': {_short_list(by_id)}", by_id)
    words = re.findall(r"\w+", text)
    if not words:
        return Match(None, f"no conversation matches '{text}'", [])
    hits = [session for session in sessions if all(word in session.name.lower() for word in words)]
    if len(hits) == 1:
        return Match(hits[0], None, hits)
    if len(hits) > 1:
        return Match(None, f"more than one conversation matches '{text}': {_short_list(hits)}. Ask the operator which one.", hits)
    recent = sessions[:LIST_MAX]
    listing = f" Recent ones: {_short_list(recent)}." if recent else " There are no conversations yet."
    return Match(None, f"no conversation matches '{text}'.{listing}", recent)


def as_json(session: Session, current_path: Optional[str]) -> dict[str, Any]:
    """One conversation for the CLI (kde-agent sessions --json, and the replies of resume and terminal)."""
    stamp = datetime.datetime.fromtimestamp(session.last).astimezone().isoformat(timespec="minutes")
    return {
        "id": session.id,
        "short": session.short,
        "name": session.name,
        "named": session.named,
        "last": stamp,
        "messages": session.messages,
        "path": session.path,
        "current": same_file(session.path, current_path),
    }


def terminal_argv(env: dict[str, str], session_file: str, home: str) -> list[str]:
    """The command that opens the operator's terminal Pi on one session, in the agent's folder (see README).

    The default: game-control/bin/host-run starts Konsole in the user's session (outside the daemon's
    process tree), running the fish `pi` function there (the same sandbox as every terminal Pi). The
    GAME_CONTROL_TERMINAL_CMD env replaces it for tests; {session} and {home} in it are replaced.
    """
    template = (env.get(TERMINAL_ENV) or "").strip()
    if template:
        return [word.replace("{session}", session_file).replace("{home}", home) for word in shlex.split(template)]
    return [HOST_RUN, "konsole", "--workdir", home, "-e", "fish", "-ic", "pi --session " + shlex.quote(session_file)]
