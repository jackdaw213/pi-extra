"""The agent's side of the pill sockets: datagrams out to pill.sock, clicks in from pill-events.sock.

The daemon owns the pill in agent mode (the Pi extension does not start its own pill bridge then,
see index.ts). So this module does what overlay/pill_bridge.py does for terminal Pi, in Python:

- Out: one JSON datagram per message. While nothing listens (no overlay yet), messages wait in a
  queue, and the overlay starts once (KDE_AGENT_OVERLAY is not "off"). The queue is bounded.
- In: the daemon binds pill-events.sock. Clicks and asks arrive there as datagrams.
"""

from __future__ import annotations

import collections
import json
import os
import socket
import subprocess
import sys
import time
from typing import Any, Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
OVERLAY_DIR = os.path.normpath(os.path.join(HERE, "..", "overlay"))
if OVERLAY_DIR not in sys.path:
    sys.path.insert(0, OVERLAY_DIR)

from paths import indicator_lock, pill_events_socket, pill_socket  # noqa: E402

OVERLAY_PY = os.path.join(OVERLAY_DIR, "overlay.py")
QUEUE_LIMIT = 200
START_WAIT_S = 4.0
START_RETRY_S = 30.0
MAX_DATAGRAM = 16_384
EVENT_NAMES = ("stop", "pause", "resume", "ask", "ask_hide", "ask_open", "pip")

Starter = Callable[[], None]


def overlay_running(lock_path: str) -> bool:
    """Whether an overlay holds the single-instance lock (the probe takes it for an instant)."""
    import fcntl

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


class PillTransport:
    """The datagram sockets of the pill, the outgoing queue, and the overlay autostart."""

    def __init__(self, directory: str, runtime: str, autostart: bool, log_path: str, starter: Optional[Starter] = None) -> None:
        self.directory = directory
        self.pill_path = pill_socket(directory)
        self.events_path = pill_events_socket(directory)
        self.autostart = autostart
        self.log_path = log_path
        self.lock_path = indicator_lock(runtime)
        self.queue: collections.deque[bytes] = collections.deque()
        self.queued_since: Optional[float] = None
        self.started_at: Optional[float] = None
        self.last_start = -START_RETRY_S
        self.starter = starter or self._start_overlay
        self.send_sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.send_sock.setblocking(False)
        try:
            os.unlink(self.events_path)  # a stale socket of a dead daemon
        except FileNotFoundError:
            pass
        self.events_sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.events_sock.bind(self.events_path)
        os.chmod(self.events_path, 0o600)
        self.events_sock.setblocking(False)

    def close(self) -> None:
        self.send_sock.close()
        self.events_sock.close()
        try:
            os.unlink(self.events_path)
        except OSError:
            pass

    # -- out ---------------------------------------------------------------

    def _try_send(self, data: bytes) -> bool:
        try:
            self.send_sock.sendto(data, self.pill_path)
            return True
        except OSError:
            return False

    def send(self, message: dict) -> None:
        """One pill message. Keeps order: while the queue has messages, new ones wait behind them."""
        data = json.dumps(message, separators=(",", ":")).encode("utf-8")
        if len(data) > MAX_DATAGRAM:
            data = json.dumps({"kind": message.get("kind", "text"), "text": "(message too long)"}).encode("utf-8")
        if not self.queue and self._try_send(data):
            return
        if not self.autostart:
            return  # no overlay will come: the message is dropped, as the bridge does
        if not self.queue:
            self.queued_since = time.monotonic()
        self.queue.append(data)
        while len(self.queue) > QUEUE_LIMIT:
            self.queue.popleft()
        self.start_overlay()

    def flush(self) -> None:
        """Send the queued messages that the overlay now takes. Give up on the rest after the start window."""
        while self.queue and self._try_send(self.queue[0]):
            self.queue.popleft()
        if self.queue and self.queued_since is not None and time.monotonic() - self.queued_since > START_WAIT_S:
            self.queue.clear()  # the overlay did not come up: stale messages are not shown later
            self.queued_since = None

    def start_overlay(self) -> None:
        if not self.autostart:
            return
        now = time.monotonic()
        if self.started_at is not None and now - self.started_at < START_WAIT_S:
            return
        if now - self.last_start < START_RETRY_S or overlay_running(self.lock_path):
            return
        self.last_start = now
        self.started_at = now
        self.starter()

    def _start_overlay(self) -> None:
        try:
            with open(self.log_path, "ab") as log:
                os.chmod(self.log_path, 0o600)
                subprocess.Popen(
                    [sys.executable, OVERLAY_PY],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=log,
                    start_new_session=True,
                    close_fds=True,
                )
        except OSError as err:
            sys.stderr.write(f"agentd: could not start the overlay: {err}\n")

    # -- in ----------------------------------------------------------------

    def read_events(self) -> list[dict[str, Any]]:
        """The clicks and asks received now. Anything that is not a known event is dropped."""
        events: list[dict[str, Any]] = []
        while True:
            try:
                data = self.events_sock.recv(MAX_DATAGRAM)
            except OSError:
                break
            try:
                raw = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(raw, dict) and raw.get("event") in EVENT_NAMES:
                events.append(raw)
        return events
