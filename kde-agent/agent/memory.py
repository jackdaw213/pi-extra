"""The operator's memory: short facts the agent reads at ask time and changes with `kde-agent remember` / `forget`.

One JSON file. Its location is one constant (DEFAULT_MEMORY_PATH); KDE_AGENT_MEMORY overrides it.
The file holds facts only, for example "picture-in-picture in the bottom right" or "just pick the
best video". Each fact has an id (m1, m2, ...). The daemon puts the facts in front of every question.

    {"version": 1, "next_id": 3, "facts": [{"id": "m1", "text": "...", "added": "2026-12-12T18:00:00"}]}

Writes are atomic (a temporary file, then rename). A file that is not valid JSON is never overwritten:
`remember` refuses and says where it is.
"""

from __future__ import annotations

import datetime
import json
import os
import re
from typing import Any, Optional

DEFAULT_MEMORY_PATH = os.path.join(os.path.expanduser("~"), ".pi", "agent", "kde-agent", "memory.json")
MEMORY_ENV = "KDE_AGENT_MEMORY"
MAX_FACTS = 60
MAX_FACT_CHARS = 300
VERSION = 1
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class MemoryError(Exception):
    """A memory command that cannot be done. The message goes to the operator."""


def memory_path(env: Optional[dict[str, str]] = None) -> str:
    env = os.environ if env is None else env
    return env.get(MEMORY_ENV, "").strip() or DEFAULT_MEMORY_PATH


def _empty() -> dict[str, Any]:
    return {"version": VERSION, "next_id": 1, "facts": []}


def load(path: str, strict: bool = False) -> dict[str, Any]:
    """The memory. A missing file is empty. A broken file is empty too, unless `strict` (then MemoryError)."""
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except FileNotFoundError:
        return _empty()
    except (OSError, ValueError) as err:
        if strict:
            raise MemoryError(f"the memory file {path} is not readable ({err}); fix or move it first") from err
        return _empty()
    facts = raw.get("facts") if isinstance(raw, dict) else None
    if not isinstance(facts, list):
        if strict:
            raise MemoryError(f"the memory file {path} has no fact list; fix or move it first")
        return _empty()
    clean = [fact for fact in facts if isinstance(fact, dict) and isinstance(fact.get("id"), str) and isinstance(fact.get("text"), str)]
    next_id = raw.get("next_id") if isinstance(raw.get("next_id"), int) else 0
    next_id = max([next_id] + [int(fact["id"][1:]) + 1 for fact in clean if re.match(r"^m\d+$", fact["id"])] + [1])
    return {"version": VERSION, "next_id": next_id, "facts": clean}


def save(path: str, data: dict[str, Any]) -> None:
    """Write the memory atomically with mode 0600 (the folder is created with mode 0700)."""
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, mode=0o700, exist_ok=True)
    temporary = f"{path}.tmp-{os.getpid()}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(temporary, path)


def _clean(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    return " ".join(_CONTROL.sub(" ", text).split())[:MAX_FACT_CHARS]


def _same(a: str, b: str) -> bool:
    return " ".join(a.casefold().split()) == " ".join(b.casefold().split())


def remember(path: str, text: Any, now: Optional[datetime.datetime] = None) -> tuple[dict[str, Any], bool]:
    """Add one fact. Returns (the fact, True when it is new). A fact already there is not added twice."""
    fact_text = _clean(text)
    if not fact_text:
        raise MemoryError("the fact is empty")
    data = load(path, strict=True)
    for fact in data["facts"]:
        if _same(fact["text"], fact_text):
            return fact, False
    if len(data["facts"]) >= MAX_FACTS:
        raise MemoryError(f"the memory is full ({MAX_FACTS} facts): forget one first (kde-agent memory lists them)")
    stamp = (now or datetime.datetime.now()).isoformat(timespec="seconds")
    fact = {"id": f"m{data['next_id']}", "text": fact_text, "added": stamp}
    data["facts"].append(fact)
    data["next_id"] += 1
    save(path, data)
    return fact, True


def forget(path: str, key: Any) -> list[dict[str, Any]]:
    """Remove the fact with this id (m3), or the one fact whose text contains `key`. Returns what was removed."""
    wanted = _clean(key)
    if not wanted:
        raise MemoryError("say which fact: an id (m3) or some of its words")
    data = load(path, strict=True)
    by_id = [fact for fact in data["facts"] if fact["id"] == wanted.lower()]
    if by_id:
        matches = by_id
    else:
        needle = wanted.casefold()
        matches = [fact for fact in data["facts"] if needle in fact["text"].casefold()]
    if not matches:
        raise MemoryError(f"no fact matches {wanted!r}")
    if len(matches) > 1:
        listed = "; ".join(f"{fact['id']} {fact['text']}" for fact in matches)
        raise MemoryError(f"more than one fact matches {wanted!r}: {listed}. Forget one by its id.")
    removed = matches[0]
    data["facts"] = [fact for fact in data["facts"] if fact is not removed]
    save(path, data)
    return [removed]


def prompt_block(data: dict[str, Any]) -> str:
    """The facts as text for the model. "" when there are none."""
    facts = data.get("facts") or []
    if not facts:
        return ""
    lines = [
        "Operator memory. These are facts the operator told you before. Apply them without asking again.",
        "Change or forget one only when the operator says so.",
    ]
    lines += [f"- [{fact['id']}] {fact['text']}" for fact in facts]
    return "\n".join(lines)


def with_memory(question: str, data: dict[str, Any], screen: Optional[str] = None) -> str:
    """The text the model receives: the memory block and the Screen line (each when there is one), then the operator's words.

    Without either, the question is sent as it is.
    """
    parts = [part for part in (prompt_block(data), screen) if part]
    if not parts:
        return question
    parts.append(f"Operator says: {question}")
    return "\n\n".join(parts)
