"""Pi's RPC events as pill messages, and the agent's own state. Pure: no sockets, no processes.

The pill messages follow the shared contract (PLAN-desktop-agent.md). The step lines are the action
labels of DESIGN-dynamic-island.md section 2 (tool_label): what the island shows while a tool runs.
The rules copy pill.ts (the terminal Pi's pill), so both show the same labels. Thinking is sent as
its own kind and the island does not show it. Done, stopped and error end the run.
"""

from __future__ import annotations

import os
import re
import shlex
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Optional

STEP_CHARS = 200
TEXT_CHARS = 2_000
RESULT_LINE_CHARS = 160
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Dialogs an extension may open. The agent has no UI, so they are answered with "cancelled".
DIALOG_METHODS = ("select", "confirm", "input", "editor")


def clip_text(text: str, limit: int) -> str:
    """The last `limit` characters, without carriage returns or control characters (as pill.ts)."""
    clean = _CONTROL.sub("", text.replace("\r", ""))
    return clean if len(clean) <= limit else clean[len(clean) - limit :]


PIP_STEPS = {
    "choose": "Opening picture-in-picture",
    "play": "Opening picture-in-picture",
    "pause": "Pausing picture-in-picture",
    "resume": "Resuming picture-in-picture",
    "close": "Closing picture-in-picture",
    "corner": "Moving picture-in-picture",
}
KDE_AGENT_STEPS = {
    "search": "Searching videos",
    "cards": "Showing cards",
    "remember": "Remembering a fact",
    "forget": "Forgetting a fact",
    "memory": "Reading memory",
    "talk": "Listening",
    "ask": "Asking the agent",
}


def kde_agent_step(command: str) -> Optional[str]:
    """A human step for a `kde-agent` call in a bash command (WP3b): "Searching videos for ...", not the raw line.

    None when the command is not a kde-agent call (or its subcommand is not one we name).
    """
    for line in command.split("\n"):
        if "kde-agent" not in line:
            continue
        try:
            words = shlex.split(line)
        except ValueError:
            words = line.split()
        names = [i for i, word in enumerate(words) if os.path.basename(word) == "kde-agent"]
        if not names:
            continue
        rest = words[names[0] + 1:]
        if not rest:
            return None
        sub, args = rest[0], rest[1:]
        if sub == "search":
            query = " ".join(w for w in args if not w.startswith("-") and not w.isdigit())
            return clip_text(f"Searching videos for {query}" if query else "Searching videos", 120)
        if sub == "pip" and args:
            return PIP_STEPS.get(args[0], "Picture-in-picture")
        return KDE_AGENT_STEPS.get(sub)
    return None


# Friendly names of the programs `host-run` starts (the step reads "Open Dolphin").
OPEN_NAMES = {
    "dolphin": "Dolphin",
    "kate": "Kate",
    "kcalc": "KCalc",
    "systemsettings": "System Settings",
    "zen-browser": "Zen Browser",
}
LABEL_CHARS = 60
BLADEBRO_PREFIX = "mcp__bladebro__"
_SEGMENT_SPLIT = re.compile(r"&&|\|\||;|\||\n")


def label_text(text: str) -> str:
    """A label: the first LABEL_CHARS characters, without control characters (its head is what reads)."""
    return _CONTROL.sub("", text.replace("\r", "")).strip()[:LABEL_CHARS]


def _words(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def _base(path: str) -> str:
    return os.path.basename(path.rstrip("/")) or path


def host_run_label(program: str) -> str:
    """`host-run X` is "Open X", with the friendly name of a known program."""
    name = _base(program)
    return label_text(f"Open {OPEN_NAMES.get(name, name)}")


def bash_label(command: str) -> str:
    """The label of a bash command: the first segment (of `&&`, `;`, `|`) that a known command starts."""
    for segment in _SEGMENT_SPLIT.split(command):
        words = _words(segment)
        if not words:
            continue
        head = os.path.basename(words[0])
        if head == "host-run" and len(words) > 1:
            return host_run_label(words[1])
        if head == "yt-dlp" and any(word.startswith("ytsearch") for word in words[1:]):
            return "Searching videos"
        if head == "mv":
            return "Rename file"
        if head == "mkdir":
            return "Create folder"
        if head in ("find", "ls", "grep"):
            return "Looking at files"
    return "Running a command"


def site_host(url: Any) -> str:
    """The host of a web address without "www.", or "" when it has none."""
    if not isinstance(url, str) or not url:
        return ""
    try:
        host = urllib.parse.urlparse(url).hostname or ""
    except ValueError:
        return ""
    return label_text(host[4:] if host.startswith("www.") else host)


def browser_label(sub: str, args: dict) -> str:
    """Bladebro's tools: "Opening <site>", "Reading the page", "Clicking <name>"."""
    host = site_host(args.get("url"))
    if host:
        return f"Opening {host}"
    if sub == "see":
        return "Reading the page"
    if sub == "act" and str(args.get("action") or "click").lower() in ("click", "press", "tap"):
        target = next((str(args[k]) for k in ("label", "text", "name", "role", "selector", "ref") if args.get(k)), "")
        if target:
            return label_text(f"Clicking {target.strip()}")
    return "Using the browser"


def tool_label(name: str, args: Any) -> str:
    """The short action label of one tool call (design §2): what the step line says while it runs."""
    a = args if isinstance(args, dict) else {}
    if name == "bash" and isinstance(a.get("command"), str):
        return kde_agent_step(a["command"]) or bash_label(a["command"])
    if name in ("read", "edit", "write") and isinstance(a.get("path"), str) and a["path"]:
        verb = {"read": "Reading", "edit": "Editing", "write": "Writing"}[name]
        return label_text(f"{verb} {_base(a['path'])}")
    if name in ("read", "edit", "write"):
        return {"read": "Reading a file", "edit": "Editing a file", "write": "Writing a file"}[name]
    if name in ("grep", "find"):
        return "Searching files"
    if name == "desktop_script":
        label = a.get("label")
        if isinstance(label, str) and label.strip():
            return label_text(label)
        return "Using the desktop"
    if name.startswith(BLADEBRO_PREFIX):
        return browser_label(name[len(BLADEBRO_PREFIX):], a)
    return clip_text(name, STEP_CHARS)


def result_text(result: Any) -> str:
    """The text blocks of a tool result, joined. An empty string when there are none."""
    if not isinstance(result, dict):
        return ""
    blocks = result.get("content")
    if not isinstance(blocks, list):
        return ""
    parts = [str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(parts)


def tool_end_step(name: str, args: Any, result: Any, is_error: bool) -> str:
    """The step line when a tool call ends. Only a failure shows one ("" otherwise: the label stays)."""
    if not is_error:
        return ""
    first = next((line for line in result_text(result).splitlines() if line.strip()), "")
    if name == "desktop_script" or (name == "bash" and isinstance(args, dict) and isinstance(args.get("command"), str) and kde_agent_step(args["command"])):
        return clip_text(f"Failed: {first or 'failed'}", RESULT_LINE_CHARS)
    return clip_text(f"{tool_label(name, args)} failed", STEP_CHARS)


def assistant_error(messages: Any) -> Optional[str]:
    """The error text of the last assistant message when it ended with an error, else None."""
    if not isinstance(messages, list):
        return None
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "assistant":
            if message.get("stopReason") == "error":
                return str(message.get("errorMessage") or "the model returned an error")
            return None
    return None


@dataclass
class Run:
    """One question and its answer, as the agent sees it while it runs."""

    question: str
    source: str
    answer_parts: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    error: Optional[str] = None
    # The arguments of each tool call, by toolCallId, from its start event. An end event may not carry
    # them, and the end step ("Failed: ...", "desktop_script done") needs to know what ran.
    tool_args: dict = field(default_factory=dict)

    @property
    def answer(self) -> str:
        return "".join(self.answer_parts)


def pill_for_event(event: dict, run: Optional[Run], paused: bool) -> tuple[list[dict], dict]:
    """Map one Pi event to pill messages and the run's changes.

    Returns (messages, notes). `messages` are pill datagrams without `source` (the sender adds it).
    `notes` holds what the caller must record: {"tool": name} on a tool start, {"error": text} on an
    error, {"aborted": bool} at the settle. Unknown events give no messages.
    """
    kind = event.get("type")
    messages: list[dict] = []
    notes: dict = {}
    if kind == "agent_start":
        messages.append({"kind": "status", "state": "thinking"})
    elif kind == "message_update":
        update = event.get("assistantMessageEvent")
        update = update if isinstance(update, dict) else {}
        delta = update.get("delta")
        if isinstance(delta, str) and delta:
            if update.get("type") == "thinking_delta":
                messages.append({"kind": "thinking", "text": clip_text(delta, TEXT_CHARS)})
            elif update.get("type") == "text_delta":
                messages.append({"kind": "text", "text": clip_text(delta, TEXT_CHARS)})
                if run is not None:
                    run.answer_parts.append(delta)
    elif kind == "tool_execution_start":
        name = str(event.get("toolName", ""))
        notes["tool"] = name
        args = event.get("args")
        call_id = event.get("toolCallId")
        if run is not None and isinstance(call_id, str):
            run.tool_args[call_id] = args
        if not paused:
            messages.append({"kind": "status", "state": "acting"})
        messages.append({"kind": "step", "text": tool_label(name, args)})
    elif kind == "tool_execution_end":
        name = str(event.get("toolName", ""))
        is_error = event.get("isError") is True
        call_id = event.get("toolCallId")
        args = event.get("args")
        if args is None and run is not None and isinstance(call_id, str):
            args = run.tool_args.pop(call_id, None)
        elif run is not None and isinstance(call_id, str):
            run.tool_args.pop(call_id, None)
        end_text = tool_end_step(name, args, event.get("result"), is_error)
        if end_text:
            messages.append({"kind": "step", "text": end_text})
        if not paused:
            messages.append({"kind": "status", "state": "thinking"})
    elif kind == "agent_end":
        error = assistant_error(event.get("messages"))
        if error:
            notes["error"] = error
    elif kind == "auto_retry_start":
        attempt = event.get("attempt")
        messages.append({"kind": "step", "text": f"model retry {attempt}: {clip_text(str(event.get('errorMessage', '')), 120)}"})
    elif kind == "agent_settled":
        notes["aborted"] = event.get("aborted") is True
    return messages, notes


def settle_state(aborted: bool, error: Optional[str]) -> str:
    """The pill status when a run settles."""
    if error and not aborted:
        return "error"
    return "stopped" if aborted else "done"
