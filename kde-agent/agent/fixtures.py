"""Test support for the agent: a fake Pi agent dir, a scratch pill socket, and a daemon on a thread.

Not a test module (no test_ prefix). Used by test_agentd.py and test_cli.py. Nothing here touches
the live desktop, the live pill directory, or a model: the Pi process is fake_pi.py.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import socket
import sys
import tempfile
import threading
import time
from typing import Iterator, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE_PI = os.path.join(HERE, "fake_pi.py")
FAKE_TERMINAL = os.path.join(HERE, "fake_terminal.py")
FAKE_SPECTACLE = os.path.join(HERE, "fake_spectacle.py")

PACKAGES = {
    "pi-localllm-provider": "./index.ts",
    "pi-prefix-cache-compaction": "./src/index.ts",
    "bladebro": "./pi-extension.ts",
}


def make_agent_dir(root: str) -> str:
    """A fake Pi config dir: the packages (package.json and an empty entry), the skill, patch-guard,
    and a user mcp.json with one server (rea), as on the operator's PC."""
    agent = os.path.join(root, "agent")
    for name, entry in PACKAGES.items():
        package = os.path.join(agent, "npm", "node_modules", name)
        os.makedirs(os.path.dirname(os.path.join(package, entry.lstrip("./"))), exist_ok=True)
        with open(os.path.join(package, "package.json"), "w", encoding="utf-8") as handle:
            json.dump({"name": name, "pi": {"extensions": [entry]}}, handle)
        with open(os.path.join(package, entry.lstrip("./")), "w", encoding="utf-8") as handle:
            handle.write("// fake extension\n")
    os.makedirs(os.path.join(agent, "skills", "web-fetch-fallback"), exist_ok=True)
    with open(os.path.join(agent, "skills", "web-fetch-fallback", "SKILL.md"), "w", encoding="utf-8") as handle:
        handle.write("---\nname: web-fetch-fallback\ndescription: test\n---\n")
    os.makedirs(os.path.join(agent, "extensions"), exist_ok=True)
    with open(os.path.join(agent, "extensions", "patch-guard.ts"), "w", encoding="utf-8") as handle:
        handle.write("// fake\n")
    with open(os.path.join(agent, "mcp.json"), "w", encoding="utf-8") as handle:
        json.dump({"mcpServers": {"rea": {"type": "stdio", "command": "/bin/false"}}}, handle)
    return agent


@contextlib.contextmanager
def patched_environ(values: dict[str, str]) -> Iterator[None]:
    """Set environment variables for the block, then restore them (pi_command reads os.environ)."""
    saved = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def agent_environment(root: str, pill_dir: str, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
    """The environment of a daemon under test: fake Pi, fake agent dir, scratch pill dir, no overlay."""
    values = {
        "PI_CODING_AGENT_DIR": os.path.join(root, "agent"),
        "KDE_AGENT_PI": FAKE_PI,
        "KDE_AGENT_PILL_DIR": pill_dir,
        "KDE_AGENT_STATE_DIR": os.path.join(root, "state"),
        "KDE_AGENT_HOME": os.path.join(root, "home"),
        "KDE_AGENT_OVERLAY": "off",
        "KDE_AGENT_TAKEOVER": "off",
        "KDE_AGENT_LAUNCHER": "off",
        "FAKE_PI_LOG": os.path.join(root, "fake-pi.log"),
        # The terminal of `kde-agent terminal` is a recorder: no Konsole, no window, in a test.
        "KDE_AGENT_TERMINAL_CMD": f"{shlex.quote(sys.executable)} {shlex.quote(FAKE_TERMINAL)} --session {{session}} --home {{home}}",
        "FAKE_TERMINAL_LOG": os.path.join(root, "fake-terminal.log"),
        "XDG_RUNTIME_DIR": os.path.join(root, "runtime"),
        # The screenshot at a key press runs a fake spectacle, and its config goes to the test's cache folder.
        "KDE_AGENT_SPECTACLE": f"{shlex.quote(sys.executable)} {shlex.quote(FAKE_SPECTACLE)}",
        # Tests never reach KWin (the real desktop): the fake Spectacle takes every picture. A test that wants the KWin
        # route injects its own grabber (screen.grab(kwin=...), agentd.Agent.grabber).
        "KDE_AGENT_GRAB": "spectacle",
        "FAKE_SPECTACLE_LOG": os.path.join(root, "fake-spectacle.log"),
        "XDG_CACHE_HOME": os.path.join(root, "cache"),
    }
    values.update(extra or {})
    env = dict(os.environ)
    env.update(values)
    return env


def write_session(directory: str, sid: str, questions: list, name: Optional[str] = None, age: float = 0.0, answers: bool = True) -> str:
    """A Pi session file, as pi writes it: the header, one question (and answer) each, a name when given.

    `age` makes the file that many seconds older than now (the list is newest first by modification time).
    """
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"2026-12-13T10-00-00_{sid}.jsonl")
    stamp = "2026-12-13T10:00:00.000Z"
    entries = [{"type": "session", "version": 3, "id": sid, "timestamp": stamp, "cwd": "/home/jackdaw/.cache/kde-agent/agent-home"}]
    for index, question in enumerate(questions):
        entries.append({"type": "message", "id": f"u{index}", "parentId": None, "timestamp": stamp,
                        "message": {"role": "user", "content": [{"type": "text", "text": question}]}})
        if answers:
            entries.append({"type": "message", "id": f"a{index}", "parentId": f"u{index}", "timestamp": stamp,
                            "message": {"role": "assistant", "content": [{"type": "text", "text": "an answer"}]}})
    if name is not None:
        entries.append({"type": "session_info", "id": "n1", "parentId": None, "timestamp": stamp, "name": name})
    with open(path, "w", encoding="utf-8") as handle:
        for entry in entries:
            handle.write(json.dumps(entry) + "\n")
    if age:
        when = time.time() - age
        os.utime(path, (when, when))
    return path


def new_root() -> str:
    root = tempfile.mkdtemp(prefix="gc-agent-")
    os.chmod(root, 0o700)
    return root


class PillCapture:
    """A datagram socket bound where the overlay listens: records every pill message."""

    def __init__(self, pill_dir: str) -> None:
        self.path = os.path.join(pill_dir, "pill.sock")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        if os.path.exists(self.path):
            os.unlink(self.path)
        self.sock.bind(self.path)
        self.sock.setblocking(False)
        self.messages: list[dict] = []

    def drain(self) -> list[dict]:
        while True:
            try:
                data = self.sock.recv(65536)
            except BlockingIOError:
                break
            self.messages.append(json.loads(data.decode("utf-8")))
        return self.messages

    def wait_for(self, predicate, timeout: float = 5.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.drain()
            if predicate(self.messages):
                return True
            time.sleep(0.02)
        self.drain()
        return predicate(self.messages)

    def close(self) -> None:
        self.sock.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass


def send_event(pill_dir: str, record: dict) -> None:
    """A click or an ask, as the overlay sends it to pill-events.sock."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        sock.sendto(json.dumps(record).encode("utf-8"), os.path.join(pill_dir, "pill-events.sock"))
    finally:
        sock.close()


class DaemonThread:
    """An Agent running its select loop on a thread, with its control socket bound."""

    def __init__(self, agent) -> None:
        self.agent = agent
        self.error: Optional[BaseException] = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        try:
            self.agent.serve()
        except BaseException as err:  # noqa: BLE001 - reported by the test
            self.error = err

    def start(self) -> "DaemonThread":
        self.thread.start()
        return self

    def join(self, timeout: float = 10.0) -> bool:
        self.thread.join(timeout)
        return not self.thread.is_alive()
