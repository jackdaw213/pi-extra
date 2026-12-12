#!/usr/bin/env python3
"""The pill's bridge for the Pi extension: JSON lines on stdio, unix datagrams on the sockets.

Node has no unix datagram sockets, so the extension (pill.ts) runs this helper as a child:

- stdin, one JSON object per line: a pill message (kind, state, text, seconds, source). It is
  sent as one datagram to $GAME_CONTROL_PILL_DIR/pill.sock.
- stdout, one JSON object per line: {"event": "stop" | "pause" | "resume"} for each click on
  the pill, received on $GAME_CONTROL_PILL_DIR/pill-events.sock.

The bridge binds pill-events.sock. When nothing listens on pill.sock and
GAME_CONTROL_PILL_AUTOSTART=1, the bridge starts the overlay (overlay.py) in its own session, so
the overlay outlives this process, then queues the messages until the overlay answers (at most a
few seconds). Without that variable the bridge never starts an overlay: the messages are dropped
until the overlay runs (the launcher starts it on the first desktop action). It exits when stdin
closes.
"""

from __future__ import annotations

import collections
import fcntl
import json
import os
import selectors
import socket
import subprocess
import sys
import time
from typing import Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from paths import (  # noqa: E402
    ensure_private_dir,
    fix_environment,
    indicator_lock,
    pill_dir,
    pill_events_socket,
    pill_socket,
)
from protocol import MAX_DATAGRAM, PILL_EVENTS  # noqa: E402

AUTOSTART_ENV = "GAME_CONTROL_PILL_AUTOSTART"
QUEUE_LIMIT = 200
START_WAIT_S = 4.0
START_RETRY_S = 30.0
RETRY_MS = 100


def overlay_running(lock_path: str) -> bool:
    """Whether an overlay holds the single-instance lock. The probe takes it for an instant only."""
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


class Bridge:
    def __init__(self, directory: str, overlay: str, python: str, log_path: str, lock_path: str, autostart: bool = False) -> None:
        self.directory = directory
        self.autostart = autostart
        self.overlay = overlay
        self.python = python
        self.log_path = log_path
        self.lock_path = lock_path
        self.pill_path = pill_socket(directory)
        self.events_path = pill_events_socket(directory)
        self.send_sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.send_sock.setblocking(False)
        try:
            os.unlink(self.events_path)
        except FileNotFoundError:
            pass
        self.events_sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.events_sock.bind(self.events_path)
        self.events_sock.setblocking(False)
        self.queue: collections.deque[bytes] = collections.deque()
        self.started_at: Optional[float] = None
        self.last_start: float = -START_RETRY_S
        self.start_deadline: float = 0.0

    def close(self) -> None:
        self.send_sock.close()
        self.events_sock.close()
        try:
            os.unlink(self.events_path)
        except OSError:
            pass

    # -- datagrams out ------------------------------------------------------

    def _try_send(self, data: bytes) -> bool:
        """One datagram. False when nothing listens yet (ENOENT, ECONNREFUSED) or the queue is full."""
        try:
            self.send_sock.sendto(data, self.pill_path)
            return True
        except OSError:
            return False

    def send(self, data: bytes) -> None:
        """Send one pill message. While the overlay starts, keep it in order in the queue."""
        if not self.queue and self._try_send(data):
            return
        self.queue.append(data)
        while len(self.queue) > QUEUE_LIMIT:
            self.queue.popleft()
        self.start_overlay()

    def flush(self) -> None:
        while self.queue and self._try_send(self.queue[0]):
            self.queue.popleft()

    def start_overlay(self) -> None:
        """Start the overlay when asked to (GAME_CONTROL_PILL_AUTOSTART=1), unless it runs or one was
        started a moment ago (it may fail, e.g. no Wayland)."""
        if not self.autostart:
            return
        now = time.monotonic()
        if self.started_at is not None and now - self.started_at < START_WAIT_S:
            return
        if now - self.last_start < START_RETRY_S or overlay_running(self.lock_path):
            return
        self.last_start = now
        self.started_at = now
        try:
            with open(self.log_path, "ab") as log:
                os.chmod(self.log_path, 0o600)
                subprocess.Popen(
                    [self.python, self.overlay],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=log,
                    start_new_session=True,
                    close_fds=True,
                )
        except OSError as err:
            sys.stderr.write(f"pill bridge: could not start the overlay: {err}\n")

    # -- events in ----------------------------------------------------------

    def read_events(self) -> list[str]:
        names: list[str] = []
        while True:
            try:
                data = self.events_sock.recv(MAX_DATAGRAM)
            except OSError:
                break
            try:
                raw = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            name = raw.get("event") if isinstance(raw, dict) else None
            if name in PILL_EVENTS:
                names.append(name)
        return names


def run(stdin, stdout, bridge: Bridge) -> None:
    selector = selectors.DefaultSelector()
    selector.register(stdin, selectors.EVENT_READ, "stdin")
    selector.register(bridge.events_sock, selectors.EVENT_READ, "events")
    buffer = b""
    while True:
        timeout = RETRY_MS / 1000 if bridge.queue else None
        for key, _mask in selector.select(timeout):
            if key.data == "events":
                for name in bridge.read_events():
                    stdout.write(json.dumps({"event": name}) + "\n")
                    stdout.flush()
                continue
            chunk = os.read(stdin.fileno(), 65536)
            if not chunk:
                return
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                line = line.strip()
                if not line or len(line) > MAX_DATAGRAM:
                    continue
                bridge.send(line)
        bridge.flush()


def main() -> int:
    env = os.environ
    home = os.path.expanduser("~")
    fix_environment(env, home)
    directory = pill_dir(env)
    ensure_private_dir(directory)
    overlay = os.path.join(HERE, "overlay.py")
    log_path = os.path.join(directory, "overlay.log")
    lock_path = indicator_lock(env["XDG_RUNTIME_DIR"])
    autostart = env.get(AUTOSTART_ENV) == "1"
    bridge = Bridge(directory, overlay, sys.executable, log_path, lock_path, autostart=autostart)
    try:
        run(sys.stdin.buffer, sys.stdout, bridge)
    finally:
        bridge.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
