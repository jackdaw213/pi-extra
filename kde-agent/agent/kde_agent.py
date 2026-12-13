#!/usr/bin/env python3
"""kde-agent: the command line of the KDE agent (bin/kde-agent runs this file).

    kde-agent talk [--wav F]    the shortcut (bind only this one): one spoken question. Idle: listen at once,
                                the take ends at the pause. Recording: end the take now (keep it). Answering:
                                nothing new starts, the island says so. After an answer: a follow-up question.
    kde-agent toggle            show or hide the ask field (for scripts; no shortcut needs it)
    kde-agent shot [--monitor]  a screenshot now of the focused window (--monitor: the monitor under the cursor);
                                prints the file's path (no daemon needed)
    kde-agent ask "question"    ask the agent; prints the answer (--json for all fields)
    kde-agent search "query" [-n 5] [--show]   find videos (yt-dlp); --show puts them on the pill as cards
    kde-agent cards [--clear] [JSON|-]         show cards (the agent's list), or hide them
    kde-agent pip choose N [--corner C]        play card N in the corner (default bottom right)
    kde-agent pip play URL [--title T] [--corner C]
    kde-agent pip pause|resume|close           control the picture-in-picture
    kde-agent pip corner C                     move it: tl, tr, bl, br (or top left, bottom right, ...)
    kde-agent pip size W|small|medium|large|bigger|smaller   its width (854..1920; 16:9)
    kde-agent remember "fact"   keep a fact for later questions (the operator's memory)
    kde-agent forget KEY        forget a fact by its id (m3) or some of its words
    kde-agent memory            list the remembered facts
    kde-agent stop              stop the running answer (the pill's Stop does the same)
    kde-agent new               start a new conversation (a question that starts with "new conversation" does too)
    kde-agent sessions [--json] the recent conversations, newest first (at most 15); * is the current one
    kde-agent resume ID|WORDS   go back to an earlier conversation: an id prefix from sessions, or words of its name
                                (after the current answer ends; an ambiguous name lists the candidates)
    kde-agent terminal [ID|WORDS]  continue a conversation in a Konsole terminal (default: the current one)
    kde-agent status            the daemon's state, as JSON
    kde-agent start             start the daemon if it is not running
    kde-agent quit              stop the daemon (and the Pi process it keeps)
    kde-agent print-command     the pi-bolt command line the daemon starts, one argument per line
    kde-agent daemon            run the daemon in this terminal (agentd.py)

Conversations are kept as Pi sessions (agent_home/sessions). The daemon starts a new one when a question
starts with "new conversation", "new chat" or "start over" (the rest of the sentence is asked), and after
10 minutes without an answer (KDE_AGENT_IDLE_NEW_S, 0 = off).

The daemon starts on the first command that needs it. Its files are in KDE_AGENT_PILL_DIR.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from typing import Any, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import guide  # noqa: E402
import memory  # noqa: E402
import pi_command  # noqa: E402
import screen  # noqa: E402
from agentd import (  # noqa: E402
    AGENT_SOCKET_NAME,
    DAEMON_LOG_NAME,
    DEFAULT_PILL_DIR,
    DRY_RUN_ENV,
    PILL_DIR_ENV,
    PIP_NO_VIDEO_ERROR,
    PIP_STATE_ERROR,
    PIP_STATE_PLAYING,
    pill_directory,
)

START_WAIT_S = 15.0
CONNECT_TIMEOUT_S = 3.0
# `pip choose` and `pip play` wait this long for the player to report "playing" (polled every PIP_POLL_S).
PIP_WAIT_S = 15.0
PIP_POLL_S = 0.5
DAEMON_SCRIPT = os.path.join(HERE, "agentd.py")


def control_path(env: dict[str, str]) -> str:
    return os.path.join(pill_directory(env), AGENT_SOCKET_NAME)


def request(path: str, payload: dict[str, Any], timeout: Optional[float] = None) -> Optional[dict[str, Any]]:
    """One request. None when no daemon answers on the socket."""
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except OSError:
        return None
    try:
        sock.settimeout(CONNECT_TIMEOUT_S)
        sock.connect(path)
        sock.settimeout(timeout)
        sock.sendall(json.dumps(payload).encode("utf-8") + b"\n")
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    except (OSError, socket.timeout):
        return None
    finally:
        sock.close()
    try:
        value = json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def start_daemon(env: dict[str, str]) -> bool:
    """Start the daemon detached, and wait until its control socket answers."""
    directory = pill_directory(env)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    log_path = os.path.join(directory, DAEMON_LOG_NAME)
    with open(log_path, "ab") as log:
        os.chmod(log_path, 0o600)
        subprocess.Popen(
            [sys.executable, DAEMON_SCRIPT],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            close_fds=True,
            env=env,
        )
    deadline = time.monotonic() + START_WAIT_S
    while time.monotonic() < deadline:
        if request(control_path(env), {"cmd": "ping"}, timeout=2.0):
            return True
        time.sleep(0.1)
    return False


# What the commands that do not start the daemon report when it is not running.
NOT_RUNNING = {
    "status": {"ok": True, "running": False},
    "stop": {"ok": True, "stopped": False},
    "new": {"ok": True, "cancelled": False, "note": "the daemon is not running: nothing to reset"},
    "quit": {"ok": True, "quitting": False, "note": "the daemon is not running"},
}


def call(env: dict[str, str], payload: dict[str, Any], timeout: Optional[float] = None, start: bool = True) -> dict[str, Any]:
    """Send to the daemon. With `start`, a daemon that is not running is started first."""
    path = control_path(env)
    answer = request(path, payload, timeout=timeout)
    if answer is not None:
        return answer
    if not start:
        return NOT_RUNNING.get(str(payload.get("cmd")), {"ok": False, "error": "the daemon is not running"})
    if not start_daemon(env):
        return {"ok": False, "error": f"the daemon did not start; see {os.path.join(pill_directory(env), DAEMON_LOG_NAME)}"}
    answer = request(path, payload, timeout=timeout)
    return answer if answer is not None else {"ok": False, "error": "no answer from the daemon"}


def read_question(words: list[str]) -> str:
    if words == ["-"]:
        return sys.stdin.read()
    return " ".join(words)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kde-agent",
        description="The KDE desktop agent: ask, talk, guide, remember.",
        epilog="Bind only `kde-agent talk` to a shortcut. `toggle` and the other commands are for scripts.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    ask = sub.add_parser("ask", help="ask the agent and print the answer")
    ask.add_argument("--json", action="store_true", help="print all fields as JSON")
    ask.add_argument("--timeout", type=float, default=None, help="give up after this many seconds (the answer keeps running)")
    ask.add_argument("question", nargs="+", help="the question, or - to read it from stdin")
    talk_parser = sub.add_parser(
        "talk",
        help="the shortcut: listen for one spoken question (press again to end the take), transcribe it and ask",
        description="The one shortcut. Idle: start listening at once. Recording: a press ends the take now and keeps it. "
        "Answering: nothing new starts; the island says so. After an answer: a press asks a follow-up.",
    )
    talk_parser.add_argument("--json", action="store_true", help="print all fields as JSON")
    talk_parser.add_argument("--wav", metavar="FILE", help="use this audio file instead of the microphone (tests, checks)")
    search = sub.add_parser("search", help="search YouTube for videos")
    search.add_argument("-n", "--count", type=int, default=guide.DEFAULT_COUNT, help=f"how many (1 to {guide.MAX_COUNT})")
    search.add_argument("--show", action="store_true", help="show them on the pill as numbered cards")
    search.add_argument("--json", action="store_true", help="print the list as JSON")
    search.add_argument("query", nargs="+", help="what to search for")
    cards = sub.add_parser("cards", help="show cards on the pill, or hide them")
    cards.add_argument("--clear", action="store_true", help="hide the cards")
    cards.add_argument("items", nargs="?", help="a JSON list of items (or - to read it from stdin)")
    pip = sub.add_parser("pip", help="the picture-in-picture video")
    pip_sub = pip.add_subparsers(dest="pip_command", required=True)
    choose = pip_sub.add_parser("choose", help="play card N of the cards on the pill")
    choose.add_argument("number", type=int)
    choose.add_argument("--corner", help="tl, tr, bl or br (default: the current corner, else bottom right)")
    play = pip_sub.add_parser("play", help="play a video page or stream URL")
    play.add_argument("url")
    play.add_argument("--title", default="")
    play.add_argument("--corner", help="tl, tr, bl or br")
    for name in ("pause", "resume", "close"):
        pip_sub.add_parser(name)
    corner = pip_sub.add_parser("corner", help="move the picture-in-picture to another corner")
    corner.add_argument("where", help="tl, tr, bl, br, or words such as bottom right")
    size = pip_sub.add_parser("size", help="the picture-in-picture's width")
    size.add_argument("value", help="a width in pixels (854 to 1920), small (854), medium (1280), large (1600), bigger or smaller (25 %%)")
    remember = sub.add_parser("remember", help="keep a fact for the next questions")
    remember.add_argument("text", nargs="+")
    forget = sub.add_parser("forget", help="forget a fact by its id or some of its words")
    forget.add_argument("key", nargs="+")
    sub.add_parser("memory", help="list the remembered facts")
    sub.add_parser("toggle", help="show or hide the ask field (for scripts; the shortcut is talk)")
    shot_parser = sub.add_parser("shot", help="take a screenshot of the focused window now and print its file's path")
    shot_parser.add_argument("--monitor", action="store_true", help="the monitor under the cursor, not the focused window")
    sessions_parser = sub.add_parser("sessions", help="the recent conversations, newest first (at most 15)")
    sessions_parser.add_argument("--json", action="store_true", help="print the list as JSON")
    resume_parser = sub.add_parser(
        "resume",
        help="go back to an earlier conversation (after the current answer ends)",
        description="Go back to an earlier conversation. Give an id prefix from `kde-agent sessions`, or some words of its name. "
        "During an answer the switch waits until the answer has ended. More than one match: the error lists them.",
    )
    resume_parser.add_argument("query", nargs="+", help="an id prefix, or words of the conversation's name")
    terminal_parser = sub.add_parser(
        "terminal",
        help="continue a conversation in a Konsole terminal (default: the current one)",
        description="Open the conversation in the operator's terminal Pi (Konsole). The daemon then starts a new "
        "conversation of its own, so the two never write the same file. During an answer it waits until the answer has ended.",
    )
    terminal_parser.add_argument("query", nargs="*", help="an id prefix or words of the name (default: the current conversation)")
    sub.add_parser("new", help='start a new conversation (a question that starts with "new conversation" does too)')
    for name in ("stop", "status", "start", "quit", "print-command", "daemon"):
        sub.add_parser(name)
    return parser


def main(argv: Optional[list[str]] = None, env: Optional[dict[str, str]] = None) -> int:
    args = build_parser().parse_args(argv if argv is not None else sys.argv[1:])
    env = dict(os.environ) if env is None else env
    command = args.command
    if command == "print-command":
        paths = pi_command.default_paths()
        print("\n".join(pi_command.pi_argv(paths)))
        return 0
    if command == "daemon":
        import agentd

        return agentd.main()
    if command == "ask":
        question = read_question(args.question).strip()
        if not question:
            sys.stderr.write("kde-agent: the question is empty\n")
            return 2
        result = call(env, {"cmd": "ask", "text": question}, timeout=args.timeout)
        return report_ask(result, args.json)
    if command == "talk":
        payload = {"cmd": "talk", "wav": os.path.abspath(args.wav) if args.wav else None}
        result = call(env, payload, timeout=None)
        if result.get("talk") in ("stopping", "already stopping"):
            print(f"kde-agent: {result['talk']} the take")
            return 0
        if result.get("question") and not args.json:
            print(f"kde-agent: heard: {result['question']}", file=sys.stderr)
        return report_ask(result, args.json)
    if command == "search":
        return cmd_search(env, args)
    if command == "cards":
        return cmd_cards(env, args)
    if command == "pip":
        return cmd_pip(env, args)
    if command == "sessions":
        return cmd_sessions(env, args)
    if command == "resume":
        return cmd_resume(env, args)
    if command == "terminal":
        return cmd_terminal(env, args)
    if command == "remember":
        return cmd_remember(env, args)
    if command == "forget":
        return cmd_forget(env, args)
    if command == "memory":
        return cmd_memory(env)
    if command == "shot":
        return cmd_shot(env, args)
    payload = {"cmd": {"toggle": "toggle", "stop": "stop", "new": "new", "status": "status", "start": "ping", "quit": "quit"}[command]}
    result = call(env, payload, timeout=10.0, start=command in ("toggle", "start"))
    if command == "start" and result.get("ok") is True:
        print(f"kde-agent: running (pid {result.get('pid')})")
        return 0
    if command == "toggle" and result.get("ok") is True:
        print(f"kde-agent: ask field {result.get('field')}")
        return 0
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result.get("ok") is True else 1


def report_failure(result: dict[str, Any]) -> int:
    sys.stderr.write(f"kde-agent: {result.get('error') or 'failed'}\n")
    return 1


def report_ask(result: dict[str, Any], as_json: bool) -> int:
    if as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif result.get("answer"):
        print(result["answer"])
    if not as_json and result.get("tools"):
        print("tools: " + ", ".join(result["tools"]), file=sys.stderr)
    if result.get("error"):
        sys.stderr.write(f"kde-agent: {result['error']}\n")
    elif not result.get("ok"):
        sys.stderr.write(f"kde-agent: {result.get('error') or 'the answer did not finish'}\n")
    return 0 if result.get("ok") is True else 1


# -- guide: search, cards, picture-in-picture ----------------------------------

def cmd_search(env: dict[str, str], args) -> int:
    query = " ".join(args.query)
    try:
        videos = guide.search_videos(query, args.count, runner=guide.run_command)
    except guide.GuideError as err:
        sys.stderr.write(f"kde-agent: {err}\n")
        return 1
    listing = [
        {"n": index, "title": video["title"], "channel": video["channel"], "duration": video["duration"], "url": video["url"], "thumb": video["thumb"]}
        for index, video in enumerate(videos, start=1)
    ]
    if args.show:
        result = call(env, {"cmd": "cards", "items": listing}, timeout=10.0)
        if result.get("ok") is not True:
            return report_failure(result)
        for card in listing:
            print(f"{card['n']}. {card['title']} ({card['channel']}, {card['duration']})")
        print(f"kde-agent: {len(listing)} cards are on the pill. The operator picks one with kde-agent pip choose N.")
        return 0
    print(json.dumps(listing, indent=2, ensure_ascii=False))
    return 0


def cmd_cards(env: dict[str, str], args) -> int:
    if args.clear:
        result = call(env, {"cmd": "cards", "action": "hide"}, timeout=10.0)
        return 0 if result.get("ok") is True else report_failure(result)
    if args.items is None:
        sys.stderr.write("kde-agent: cards need a JSON list of items (or --clear)\n")
        return 2
    text = sys.stdin.read() if args.items == "-" else args.items
    try:
        items = guide.validate_cards(json.loads(text))
    except (ValueError, guide.GuideError) as err:
        sys.stderr.write(f"kde-agent: {err}\n")
        return 2
    result = call(env, {"cmd": "cards", "items": items}, timeout=10.0)
    if result.get("ok") is True:
        print(f"kde-agent: {result.get('count')} cards on the pill")
        return 0
    return report_failure(result)


def wait_for_play(env: dict[str, str], stream: str) -> tuple[str, dict[str, Any]]:
    """Poll the daemon's picture-in-picture state until the player reports on this stream.

    Returns ("playing" | "error" | "gone" | "timeout", the state). "gone": the picture-in-picture was closed
    or replaced, or the daemon is not running. The daemon's status is read (no change to it).
    """
    end = time.monotonic() + PIP_WAIT_S
    while True:
        pip = call(env, {"cmd": "status"}, timeout=5.0, start=False).get("pip")
        if not isinstance(pip, dict) or pip.get("url") != stream:
            return "gone", {}
        if pip.get("status") in (PIP_STATE_PLAYING, PIP_STATE_ERROR):
            return str(pip["status"]), pip
        if time.monotonic() >= end:
            return "timeout", pip
        time.sleep(PIP_POLL_S)


def cmd_pip(env: dict[str, str], args) -> int:
    action = args.pip_command
    waits = False
    try:
        if action in ("choose", "play"):
            corner = guide.parse_corner(args.corner) if args.corner else None
            if action == "choose":
                cards = call(env, {"cmd": "cards_get"}, timeout=10.0)
                items = cards.get("items") if isinstance(cards.get("items"), list) else []
                card = next((item for item in items if item.get("n") == args.number), None)
                if card is None:
                    shown = len(items)
                    sys.stderr.write(f"kde-agent: no card {args.number}" + (f" (the pill shows {shown})" if shown else " (no cards are showing)") + "\n")
                    return 1
                page, title = card.get("url", ""), card.get("title", "")
            else:
                page, title = args.url, args.title
            stream = guide.resolve_stream(page, runner=guide.run_command)
            payload = {"cmd": "pip", "action": "play", "url": stream, "source_url": page, "title": title}
            if corner:
                payload["corner"] = corner
            waits = env.get(DRY_RUN_ENV) != "1"
        elif action == "corner":
            payload = {"cmd": "pip", "action": "corner", "corner": guide.parse_corner(args.where)}
        elif action == "size":
            payload = {"cmd": "pip", "action": "size", **guide.parse_pip_size(args.value)}
        else:
            payload = {"cmd": "pip", "action": action}
    except guide.GuideError as err:
        sys.stderr.write(f"kde-agent: {err}\n")
        return 1
    result = call(env, payload, timeout=10.0)
    if result.get("ok") is not True:
        return report_failure(result)
    state = result.get("pip") or {}
    if action not in ("choose", "play"):
        if action == "size":
            print(f"kde-agent: picture-in-picture size {result.get('width')} x {result.get('height')}")
        else:
            print(f"kde-agent: picture-in-picture {action}")
        return 0
    if not waits:
        print(f"kde-agent: playing {state.get('source_url') or state.get('url')} in the {state.get('corner')} corner")
        return 0
    outcome, state = wait_for_play(env, payload["url"])
    if outcome == "playing":
        print(f"kde-agent: playing {state.get('title') or state.get('source_url') or state.get('url')} in the {state.get('corner')} corner")
        return 0
    if outcome == "error":
        sys.stderr.write(f"kde-agent: the video did not play: {state.get('error') or PIP_NO_VIDEO_ERROR}\n")
        return 1
    if outcome == "timeout":
        sys.stderr.write(f"kde-agent: the player gave no answer in {PIP_WAIT_S:.0f} s\n")
        return 1
    sys.stderr.write("kde-agent: the picture-in-picture was closed or replaced before it played\n")
    return 1


# -- conversations: sessions, resume, terminal ----------------------------------

def cmd_sessions(env: dict[str, str], args) -> int:
    result = call(env, {"cmd": "sessions"}, timeout=10.0)
    if result.get("ok") is not True:
        return report_failure(result)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    rows = result.get("sessions") or []
    if not rows:
        print("kde-agent: no conversations yet")
        return 0
    print("kde-agent: recent conversations, newest first (* is the current one):")
    for row in rows:
        mark = "*" if row.get("current") else " "
        when = str(row.get("last", ""))[:16].replace("T", " ")
        print(f"{mark} {row.get('short')}  {when}  {row.get('messages')} messages  {row.get('name')}")
    return 0


def cmd_resume(env: dict[str, str], args) -> int:
    result = call(env, {"cmd": "resume", "query": " ".join(args.query)}, timeout=10.0)
    if result.get("ok") is not True:
        return report_failure(result)
    session = result.get("session") or {}
    label = f"\"{session.get('name')}\" ({session.get('short')})"
    if result.get("deferred"):
        print(f"kde-agent: after this answer, the conversation changes to {label}.")
    elif result.get("switched") is False:
        print(f"kde-agent: already in the conversation {label}.")
    else:
        print(f"kde-agent: back in the conversation {label}.")
    return 0


def cmd_terminal(env: dict[str, str], args) -> int:
    payload: dict[str, Any] = {"cmd": "terminal"}
    query = " ".join(args.query).strip()
    if query:
        payload["query"] = query
    result = call(env, payload, timeout=10.0)
    if result.get("ok") is not True:
        return report_failure(result)
    if result.get("deferred"):
        print("kde-agent: it opens in the terminal when this answer ends.")
    else:
        print(f"kde-agent: opening \"{result.get('name')}\" in the terminal.")
    return 0


# -- screenshots -----------------------------------------------------------------

def cmd_shot(env: dict[str, str], args) -> int:
    """A screenshot now, in this process (no daemon): the grab, then a JPEG in the shots folder. The path goes to stdout; a failure exits 1 with the reason."""
    folder = screen.shots_folder(pill_directory(env))
    try:
        path = screen.capture(folder, "monitor" if args.monitor else "window", env=env)
    except screen.ScreenError as err:
        sys.stderr.write(f"kde-agent: {err}\n")
        return 1
    print(path)
    return 0


# -- memory ----------------------------------------------------------------------

def cmd_remember(env: dict[str, str], args) -> int:
    try:
        fact, added = memory.remember(memory.memory_path(env), " ".join(args.text))
    except memory.MemoryError as err:
        sys.stderr.write(f"kde-agent: {err}\n")
        return 1
    print(f"kde-agent: {'remembered' if added else 'already remembered'} {fact['id']}: {fact['text']}")
    return 0


def cmd_forget(env: dict[str, str], args) -> int:
    try:
        removed = memory.forget(memory.memory_path(env), " ".join(args.key))
    except memory.MemoryError as err:
        sys.stderr.write(f"kde-agent: {err}\n")
        return 1
    for fact in removed:
        print(f"kde-agent: forgot {fact['id']}: {fact['text']}")
    return 0


def cmd_memory(env: dict[str, str]) -> int:
    try:
        data = memory.load(memory.memory_path(env), strict=True)
    except memory.MemoryError as err:
        sys.stderr.write(f"kde-agent: {err}\n")
        return 1
    if not data["facts"]:
        print("kde-agent: no facts remembered")
        return 0
    for fact in data["facts"]:
        print(f"{fact['id']}  {fact['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
