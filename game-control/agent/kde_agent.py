#!/usr/bin/env python3
"""kde-agent: the command line of the KDE agent (bin/kde-agent runs this file).

    kde-agent toggle            show or hide the ask field on the pill (bind this to a shortcut)
    kde-agent ask "question"    ask the agent; prints the answer (--json for all fields)
    kde-agent stop              stop the running answer (the pill's Stop button does the same)
    kde-agent new               start a new conversation
    kde-agent status            the daemon's state, as JSON
    kde-agent start             start the daemon if it is not running
    kde-agent quit              stop the daemon (and the Pi process it keeps)
    kde-agent print-command     the pi-bolt command line the daemon starts, one argument per line
    kde-agent daemon            run the daemon in this terminal (agentd.py)

The daemon starts on the first command that needs it. Its files are in GAME_CONTROL_PILL_DIR.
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

import pi_command  # noqa: E402
from agentd import AGENT_SOCKET_NAME, DAEMON_LOG_NAME, DEFAULT_PILL_DIR, PILL_DIR_ENV, pill_directory  # noqa: E402

START_WAIT_S = 15.0
CONNECT_TIMEOUT_S = 3.0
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
    parser = argparse.ArgumentParser(prog="kde-agent", description="The KDE desktop agent: ask, toggle the ask field, stop.")
    sub = parser.add_subparsers(dest="command", required=True)
    ask = sub.add_parser("ask", help="ask the agent and print the answer")
    ask.add_argument("--json", action="store_true", help="print all fields as JSON")
    ask.add_argument("--timeout", type=float, default=None, help="give up after this many seconds (the answer keeps running)")
    ask.add_argument("question", nargs="+", help="the question, or - to read it from stdin")
    for name in ("toggle", "stop", "new", "status", "start", "quit", "print-command", "daemon"):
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


if __name__ == "__main__":
    sys.exit(main())
