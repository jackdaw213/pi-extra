"""Pi's RPC events as pill messages, and the agent's own state. Pure: no sockets, no processes.

The pill messages follow the contract in overlay/protocol.py. The step lines are the action
labels (tool_label): what the island shows while a tool runs. A tool step says "tool": true, so the
island counts it ("Step N"). The remark is the short text an assistant message writes before its tool
calls (remark_text): the island shows it under the headline.
The rules copy pill.ts (the terminal Pi's pill), so both show the same labels and remarks. Thinking is sent as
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
# A remark is at most this many characters, with "…" when it is cut (pill.ts REMARK_CHARS).
REMARK_CHARS = 140
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Dialogs an extension may open. The agent has no UI, so they are answered with "cancelled".
DIALOG_METHODS = ("select", "confirm", "input", "editor")


def clip_text(text: str, limit: int) -> str:
    """The last `limit` characters, without carriage returns or control characters (as pill.ts)."""
    clean = _CONTROL.sub("", text.replace("\r", ""))
    return clean if len(clean) <= limit else clean[len(clean) - limit :]


def _cut_at_word(text: str, limit: int) -> str:
    """The head of a text in at most `limit` characters. Cut, it ends with "…" and at a word when it can."""
    if len(text) <= limit:
        return text
    head = text[: limit - 1]
    space = head.rfind(" ")
    if space > 0:
        head = head[:space]
    return head.rstrip() + "…"


def remark_text(text: str) -> str:
    """A remark from the text an assistant message wrote before its tool calls.

    The last non-empty line, and the lines before it while the whole still fits in REMARK_CHARS. Whitespace is
    collapsed. A last line that is too long is cut at a word, with "…". The same rules as pill.ts (remarkText);
    test/remark-cases.json holds the shared cases.
    """
    lines = [" ".join(line.split()) for line in _CONTROL.sub("", text).replace("\r", "\n").split("\n")]
    lines = [line for line in lines if line]
    picked = ""
    for line in reversed(lines):
        candidate = f"{line} {picked}" if picked else line
        if len(candidate) > REMARK_CHARS:
            break
        picked = candidate
    if picked or not lines:
        return picked
    return _cut_at_word(lines[-1], REMARK_CHARS)


def remark_from_message(message: Any) -> str:
    """The remark of a finished assistant message that has text AND a tool call; "" for any other message.

    A message with no tool call is the final answer: it gives no remark. Only its text blocks count, not its thinking.
    """
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return ""
    blocks = message.get("content")
    if not isinstance(blocks, list) or not any(isinstance(b, dict) and b.get("type") == "toolCall" for b in blocks):
        return ""
    texts = [b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
    return remark_text("\n".join(texts))


PIP_STEPS = {
    "choose": "Opening picture-in-picture",
    "play": "Opening picture-in-picture",
    "pause": "Pausing picture-in-picture",
    "resume": "Resuming picture-in-picture",
    "close": "Closing picture-in-picture",
    "corner": "Moving picture-in-picture",
    "size": "Resizing picture-in-picture",
}
KDE_AGENT_STEPS = {
    "search": "Searching videos",
    "cards": "Showing cards",
    "remember": "Remembering a fact",
    "forget": "Forgetting a fact",
    "memory": "Reading memory",
    "talk": "Listening",
    "ask": "Asking the agent",
    "shot": "Taking a screenshot",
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
PATTERN_CHARS = 24
BLADEBRO_PREFIX = "mcp__bladebro__"
_SEGMENT_SPLIT = re.compile(r"&&|\|\||;|\||\n")
_IMAGE_FILE = re.compile(r"\.(png|jpe?g|webp|gif)\Z", re.IGNORECASE)
# A file in the shots folder (<pill dir>/shots): a screenshot of the screen, read as "Looking at the screen".
_SHOT_FILE = re.compile(r"(?:\A|/)shots/[^/]+\Z")
_MCP_PREFIX = re.compile(r"\Amcp__[A-Za-z0-9-]+__")
_CONTROL_RUN = re.compile(r"[\x00-\x1f\x7f]+")
_ENV_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_DURATION = re.compile(r"[0-9.]+[smhd]?")
_REDIRECT_ALONE = re.compile(r"(?:[0-9]*|&)(?:>>?|<<?|>&|<&)")
_REDIRECT_ATTACHED = re.compile(r"(?:[0-9]*|&)[<>]")
_HTTP_URL = re.compile(r"https?://", re.IGNORECASE)
# Shell words that take a value in the next word. Options are skipped; these also skip their value.
_GREP_VALUE = ("-e", "-f", "-m", "-A", "-B", "-C", "-g", "-t", "--glob", "--type", "--include", "--exclude", "--max-count", "--context", "--regexp", "--file")
_CURL_VALUE = ("-m", "--max-time", "--connect-timeout", "-o", "--output", "-H", "--header", "-d", "--data", "--data-raw", "-X", "--request", "-A", "--user-agent", "-u", "--user", "-w", "--write-out", "-b", "-c", "-e", "-F", "-T", "-x", "-O", "--retry")
_HEAD_VALUE = ("-n", "-c", "--lines", "--bytes")
_FD_VALUE = ("-e", "--extension", "-t", "--type", "-x", "--exec", "-E", "--exclude", "-d", "--max-depth")
_SSH_VALUE = ("-p", "-i", "-l", "-o", "-F", "-J", "-L", "-R", "-D", "-b", "-c", "-E", "-e", "-m", "-O", "-Q", "-S", "-W", "-w")
_SUDO_VALUE = ("-u", "-g", "-C", "-h", "-p", "-r", "-t", "-U")
_TIMEOUT_VALUE = ("-s", "--signal", "-k", "--kill-after")


def _cut(text: str, limit: int) -> str:
    """The first `limit` characters of a text, without control characters and with no trailing space."""
    clean = re.sub(" +", " ", _CONTROL_RUN.sub(" ", text)).strip()
    return clean[:limit].rstrip()


def label_text(text: str) -> str:
    """A label: the first LABEL_CHARS characters, without control characters (its head is what reads)."""
    return _cut(text, LABEL_CHARS)


def _clean(text: str) -> str:
    return re.sub(" +", " ", _CONTROL_RUN.sub(" ", text)).strip()


def _words(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def _base(path: str) -> str:
    return os.path.basename(path.rstrip("/")) or path


def _path_name(path: str) -> Optional[tuple[str, str]]:
    """A path for a label: (its base name, its parent folder "shots/"). None when it names nothing."""
    raw = path.strip()
    if raw in ("", ".", "./"):
        return None
    if re.fullmatch(r"/+", raw):
        return "/", ""
    folder = raw.endswith("/")
    trimmed = re.sub(r"/+\Z", "", raw)
    if trimmed.startswith("./"):
        trimmed = trimmed[2:]
    parts = trimmed.split("/")
    last = parts[-1]
    if last in ("", "."):
        return None
    up = parts[-2] if len(parts) >= 2 else ""
    return (last + "/" if folder else last), (up + "/" if up not in ("", ".") else "")


def _place(path: str, with_parent: bool) -> str:
    """The path's text in a label: "photo.png (shots/)" with the parent, "photo.png" without; "this folder" for none."""
    parts = _path_name(path)
    if parts is None:
        return "this folder"
    name, parent = parts
    return f"{name} ({parent})" if with_parent and parent else name


def _fit(make) -> str:
    """The label with the parent folder when it fits in LABEL_CHARS, else without it."""
    full = _clean(make(True))
    return full if len(full) <= LABEL_CHARS else label_text(make(False))


def _about(path: Optional[str], make, nowhere: str) -> str:
    """A label about one path: `make` gets the path's text. `nowhere` stands for a missing or empty path."""
    if path is None or _path_name(path) is None:
        return label_text(make(nowhere))
    return _fit(lambda with_parent: make(_place(path, with_parent)))


def _positionals(args: list[str], value_opts: tuple = ()) -> list[str]:
    """The words that are not options. An option's value (from `value_opts`) is skipped too."""
    out: list[str] = []
    i = 0
    while i < len(args):
        word = args[i]
        if len(word) > 1 and word.startswith("-"):
            if word in value_opts:
                i += 1
        else:
            out.append(word)
        i += 1
    return out


def _option_value(args: list[str], names: tuple) -> Optional[str]:
    """The word after the first of `names` (an option's value), or None."""
    for i, word in enumerate(args):
        if word in names:
            return args[i + 1] if i + 1 < len(args) else None
    return None


def _without_redirects(words: list[str]) -> list[str]:
    """Drops the redirections (`> out.txt`, `2>&1`): an operator alone takes its target word too."""
    out: list[str] = []
    i = 0
    while i < len(words):
        if _REDIRECT_ALONE.fullmatch(words[i]):
            i += 1
        elif not _REDIRECT_ATTACHED.match(words[i]):
            out.append(words[i])
        i += 1
    return out


def _command_words(segment: str) -> Optional[list[str]]:
    """The command words of a segment, without what the label skips: `cd`, `echo`, environment
    assignments (VAR=1), `sudo`, `timeout N`. None when nothing is left to describe."""
    words = _without_redirects(_words(segment))
    while True:
        if not words:
            return None
        if _ENV_ASSIGN.match(words[0]):
            words = words[1:]
            continue
        head = _base(words[0])
        if head == "sudo":
            i = 1
            while i < len(words) and len(words[i]) > 1 and words[i].startswith("-"):
                i += 2 if words[i] in _SUDO_VALUE else 1
            words = words[i:]
            continue
        if head == "timeout":
            i = 1
            while i < len(words) and len(words[i]) > 1 and words[i].startswith("-"):
                i += 2 if words[i] in _TIMEOUT_VALUE else 1
            if i < len(words) and _DURATION.fullmatch(words[i]):
                i += 1
            words = words[i:]
            continue
        break
    return None if _base(words[0]) in ("cd", "echo") else words


def _host_run_label(program: str) -> str:
    """`host-run X` is "Open X", with the friendly name of a known program."""
    name = _base(program)
    return label_text(f"Open {OPEN_NAMES.get(name, name)}")


def _git_label(args: list[str]) -> str:
    sub: Optional[str] = None
    i = 0
    while i < len(args):
        if args[i] in ("-C", "-c"):
            i += 2
            continue
        if not args[i].startswith("-"):
            sub = args[i]
            break
        i += 1
    named = {
        "status": "Checking git status",
        "log": "Reading git history",
        "diff": "Comparing changes",
        "show": "Comparing changes",
        "add": "Staging changes",
        "commit": "Committing changes",
        "worktree": "Managing git worktrees",
        "merge": "Merging branches",
        "pull": "Pulling changes",
        "push": "Pushing changes",
    }
    if sub is None:
        return "Running git"
    return named.get(sub) or label_text(f"Running git {sub}")


def _search_label(args: list[str]) -> str:
    """A search: `grep PATTERN PATH` (or `-e PATTERN`). The pattern is clipped; no path says "files"."""
    flagged = _option_value(args, ("-e", "--regexp"))
    pos = _positionals(args, _GREP_VALUE)
    pattern = flagged if flagged is not None else (pos[0] if pos else None)
    path = pos[0] if flagged is not None else (pos[1] if len(pos) > 1 else None)
    if pattern is None or pattern == "":
        return "Searching files"
    shown = f'"{_cut(pattern, PATTERN_CHARS)}"'
    return _about(path, lambda where: f"Searching for {shown} in {where}", "files")


def _interpreter_label(args: list[str]) -> Optional[str]:
    """Interpreters: `node --test` and `python3 -m unittest` run the tests; a script names itself."""
    if "--test" in args:
        return "Running the tests"
    module = _option_value(args, ("-m",))
    if module is not None:
        return "Running the tests" if module in ("unittest", "pytest") else label_text(f"Running {_base(module)}")
    if "-c" in args or "-e" in args:
        return "Running a script"
    script = _positionals(args)
    if script and script[0] == "-":
        return "Running an inline script"
    return label_text(f"Running {_base(script[0])}") if script else None


def _named_command(words: list[str]) -> Optional[str]:
    """The label of one command (its first word is the program), or None when no rule names it."""
    prog = _base(words[0])
    args = words[1:]
    pos = _positionals(args)
    first = pos[0] if pos else None
    if prog == "host-run" and len(words) > 1:
        return _host_run_label(words[1])
    if prog == "yt-dlp" and any(word.startswith("ytsearch") for word in args):
        return "Searching videos"
    if prog == "ls":
        return _about(first, lambda where: f"Listing files in {where}", "this folder")
    if prog in ("cat", "less", "more"):
        return _about(first, lambda where: f"Reading {where}", "a file")
    if prog in ("head", "tail"):
        if any(word.startswith("--pid") for word in args) or "/dev/null" in args:
            return "Waiting for a process"
        head_pos = _positionals(args, _HEAD_VALUE)
        return _about(head_pos[0] if head_pos else None, lambda where: f"Reading {where}", "a file")
    if prog in ("grep", "rg"):
        return _search_label(args)
    if prog == "find":
        dir_arg = args[0] if args and not args[0].startswith("-") else None
        return _about(dir_arg, lambda where: f"Finding files in {where}", "this folder")
    if prog == "fd":
        fd_pos = _positionals(args, _FD_VALUE)
        return _about(fd_pos[-1] if len(fd_pos) >= 2 else None, lambda where: f"Finding files in {where}", "this folder")
    if prog in ("mv", "cp"):
        if len(pos) < 2:
            return None
        dest = pos[-1]
        if len(pos) > 2:
            moving = "Moving" if prog == "mv" else "Copying"
            return _fit(lambda with_parent: f"{moving} files to {_place(dest, with_parent)}")
        verb = "Renaming" if prog == "mv" else "Copying"
        return _fit(lambda with_parent: f"{verb} {_place(pos[0], with_parent)} to {_place(dest, with_parent)}")
    if prog == "rm":
        if not pos:
            return None
        if len(pos) == 1:
            return _fit(lambda with_parent: f"Deleting {_place(pos[0], with_parent)}")
        return label_text(f"Deleting {len(pos)} items")
    if prog == "mkdir":
        return _fit(lambda with_parent: f"Creating folder {_place(first, with_parent)}") if first is not None else None
    if prog == "touch":
        return _fit(lambda with_parent: f"Creating file {_place(first, with_parent)}") if first is not None else None
    if prog == "git":
        return _git_label(args)
    if prog == "npm":
        sub = pos[0] if pos else None
        nxt = pos[1] if len(pos) > 1 else ""
        if sub in ("test", "t") or (sub == "run" and nxt.startswith("test")):
            return "Running the tests"
        if sub in ("install", "i", "ci"):
            return "Installing packages"
        return None
    if prog == "pytest":
        return "Running the tests"
    if prog in ("node", "python3", "python", "bash", "sh", "zsh"):
        return _interpreter_label(args)
    if prog in ("curl", "wget"):
        url = next((word for word in args if _HTTP_URL.match(word)), None) or next((word for word in _positionals(args, _CURL_VALUE) if re.search(r"[.:/]", word)), None)
        target = f"https://{url}" if url and "://" not in url else url
        host = site_host(target or "")
        return label_text(f"Fetching {host}") if host else "Fetching a page"
    if prog == "ssh":
        target = _positionals(args, _SSH_VALUE)
        return label_text(f"Connecting to {target[0].split('@')[-1]}") if target else "Connecting to a server"
    if prog == "sleep":
        return "Waiting"
    if prog == "systemctl":
        return "Checking services"
    if prog == "journalctl":
        return "Reading system logs"
    if prog in ("pgrep", "ps"):
        return "Checking processes"
    if prog in ("df", "du"):
        return "Checking disk space"
    return None


def bash_label(command: str) -> str:
    """The label of a bash command: the first segment (of `&&`, `;`, `|`) that is not skipped.

    It says what the command does and on what. A command no rule names runs "<program> <arg>".
    """
    for segment in _SEGMENT_SPLIT.split(command):
        words = _command_words(segment)
        if words is None:
            continue
        named = _named_command(words)
        if named is not None:
            return named
        first = [word for word in _positionals(words[1:]) if not re.fullmatch(r"[0-9.]+", word) and word != "-"]
        prog = _base(words[0])
        return label_text(f"Running {prog} {_base(first[0])}" if first else f"Running {prog}")
    return "Running a command"


def _text(value: Any) -> str:
    """A string argument, trimmed; "" for anything else."""
    return value.strip() if isinstance(value, str) else ""


def _first_text(value: Any) -> str:
    """The first non-empty string of a list argument, or ""."""
    if not isinstance(value, list):
        return ""
    return next((t for t in (_text(v) for v in value) if t != ""), "")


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
    action = args.get("action")
    action = action.lower() if isinstance(action, str) and action else "click"
    if sub == "act" and action in ("click", "press", "tap"):
        target = next((str(args[k]) for k in ("label", "text", "name", "role", "selector", "ref") if args.get(k)), "")
        if target:
            return label_text(f"Clicking {target.strip()}")
    return "Using the browser"


def _humanize(name: str) -> str:
    """A tool name nobody wrote a rule for, as words: "get_subagent_result" is "Get subagent result"."""
    words = re.sub(r"[_\-\s]+", " ", re.sub(r"([a-z])([A-Z])", r"\1 \2", name)).strip().lower()
    if not words:
        return "Using a tool"
    return label_text(words[:1].upper() + words[1:])


def tool_label(name: str, args: Any) -> str:
    """The short action label of one tool call (design §2): what the step line says while it runs."""
    a = args if isinstance(args, dict) else {}
    if name == "bash":
        command = a.get("command")
        if isinstance(command, str):
            return kde_agent_step(command) or bash_label(command)
        return "Running a command"
    if name.startswith(BLADEBRO_PREFIX):
        return browser_label(name[len(BLADEBRO_PREFIX):], a)
    # The server prefix of an MCP tool (mcp__pi__todo) is not part of its name.
    bare = _MCP_PREFIX.sub("", name)
    if bare in ("read", "edit", "write"):
        path = _text(a.get("path"))
        if path == "":
            return {"read": "Reading a file", "edit": "Editing a file", "write": "Writing a file"}[bare]
        if bare == "read" and _SHOT_FILE.search(path):
            return "Looking at the screen"
        if _IMAGE_FILE.search(path):
            return _about(path, lambda where: f"Looking at image {where}", "an image")
        verb = {"read": "Reading", "edit": "Editing", "write": "Writing"}[bare]
        return _about(path, lambda where: f"{verb} {where}", "a file")
    if bare == "grep":
        pattern = _text(a.get("pattern"))
        if pattern == "":
            return "Searching files"
        return _about(_text(a.get("path")), lambda where: f'Searching for "{_cut(pattern, PATTERN_CHARS)}" in {where}', "files")
    if bare == "find":
        pattern = _text(a.get("pattern"))
        path = _text(a.get("path"))
        if pattern == "":
            return _about(path, lambda where: f"Finding files in {where}", "this folder")
        return _about(path, lambda where: f'Finding files "{_cut(pattern, PATTERN_CHARS)}" in {where}', "this folder")
    if bare == "ls":
        return _about(_text(a.get("path")), lambda where: f"Listing {where}", "files")
    if bare == "screenshot":
        return "Looking at the screen"
    if bare == "desktop_script":
        what = _text(a.get("label"))
        if what != "":
            return label_text(what)
        window = _first_text(a.get("windows"))
        return label_text(f"Working in {window}") if window != "" else "Using the desktop"
    if bare == "Agent":
        description = _text(a.get("description"))
        return label_text(f"Starting helper: {description}") if description != "" else "Starting a helper"
    if bare == "get_subagent_result":
        agent = _text(a.get("agent_id"))
        return label_text(f"Waiting for helper {_cut(agent, PATTERN_CHARS)}") if agent != "" else "Waiting for a helper"
    if bare == "steer_subagent":
        return "Steering a helper"
    if bare == "list_subagents":
        return "Checking helpers"
    if bare == "SubagentWorkflow":
        return "Running a workflow"
    if bare == "codemode":
        return "Running a tool script"
    if bare == "todo":
        return "Updating the task list"
    if bare == "ask_user_question":
        return "Asking you a question"
    if bare == "web_search":
        query = _text(a.get("query")) or _first_text(a.get("queries"))
        return label_text(f"Searching the web: {query}") if query != "" else "Searching the web"
    if bare in ("fetch_content", "web_extract"):
        host = site_host(_text(a.get("url")) or _first_text(a.get("urls")))
        return label_text(f"Reading {host}") if host != "" else "Reading a page"
    return _humanize(bare)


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
    # True when the question came from the microphone (kde-agent talk, not a file): its answer may be followed by a take.
    mic: bool = False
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
        messages.append({"kind": "step", "text": tool_label(name, args), "tool": True})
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
    elif kind == "message_end":
        # The text before a tool call is a remark. The final answer (no tool call) is not: it waits for done.
        remark = remark_from_message(event.get("message"))
        if remark:
            messages.append({"kind": "remark", "text": remark})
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
