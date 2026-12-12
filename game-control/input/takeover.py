#!/usr/bin/env python3
"""Takeover pause for game-control: notice when the operator uses the keyboard or mouse.

Every input reaches KWin, and KWin's ext-idle-notify reports it the same way: the
operator's input and game-control's own injected input both show up as "input"
events. This watcher runs input/idlewatch (built from idlewatch.c) and keeps two
records:

- the idle events it reads from idlewatch, and
- the injection journal, where game-control writes one span per injection: the
  EIS daemon (input/eis.py) for its ops and ydotool batches, and the REPL channel
  (input/repl-channel.mjs) for each input call of a desktop_script run.

"Last user input" is worked out at query time. Every input event and every idle
event (idle time minus IDLE_TIMEOUT_S) is a candidate instant. A candidate inside
an injection span, plus INJECT_GRACE_S after it, is ours. While the state is
"active" (no idle event since the last input) the current time is a candidate too,
because continuous typing produces no events. Queries first read the journal, so a
span written before a query is always taken into account.

Usage:
  takeover.py serve  [--state-dir DIR] [--idlewatch PATH] [--idle-exit S]
  takeover.py ensure [--state-dir DIR] [--idlewatch PATH]   start the watcher unless it answers
  takeover.py check  [--state-dir DIR]                       print one answer (debugging)
  takeover.py status [--state-dir DIR]                       print the watcher's status

Files in STATE_DIR (mode 0700): takeover.sock (queries), takeover.journal (spans),
takeover.log, takeover.lock, and pill.sock (the pill, written to by this watcher).
The manual pause flag is STATE_DIR/pause: the REPL checks it, not this watcher.

Protocol on takeover.sock: one JSON object per line, one JSON reply per line.
  {"op":"ping"}                         -> {"ok":true,"pong":true,...}
  {"op":"check","wait":B,"manual":B,"pill":B}  -> {"ok":true,"state":S,"last_user":T|null,"remaining":R,...}
     remaining is seconds until the REPL may send input (0 = go). wait=true is a
     heartbeat from a REPL that is waiting; the countdown shows only while it is fresh.
     pill=true: this REPL's run shows its countdown on the island (a KDE agent run, or a
     terminal session with GAME_CONTROL_PILL=on). Other runs send no pill message.
  {"op":"status"}                       -> the check answer plus the watcher's details
  {"op":"diff","a":P,"b":P,"box":[x,y,w,h],"threshold":N}   -> {"ok":true,"ratio":R,...}
  {"op":"crop","src":P,"dst":P,"box":[x,y,w,h],"scale":S,"quality":Q}  -> {"ok":true,"dst":P,...}
     Pixel checks for desktop_script's shot and changed (input/regions.py). P must lie in
     STATE_DIR/shots; a new file is never replaced. Needs Pillow; otherwise {"ok":false}.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import fcntl
import json
import math
import os
import select
import signal
import socket
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable

import regions  # pixel checks for desktop_script (diff, crop); same folder

STATE_DIR = "/tmp/game-control"
SOCKET_NAME = "takeover.sock"
JOURNAL_NAME = "takeover.journal"
LOG_NAME = "takeover.log"
LOCK_NAME = "takeover.lock"
PILL_NAME = "pill.sock"
PAUSE_NAME = "pause"
SHOTS_NAME = "shots"  # the screenshot files of desktop_script runs (made by the extension)
IDLEWATCH_ENV = "GAME_CONTROL_IDLEWATCH"

# The named constants of the takeover pause. The REPL channel and the EIS daemon meet this
# watcher through the journal and the state folder paths, not through these values.
IDLE_TIMEOUT_S = 0.2  # idlewatch's idle timeout: no input this long means idle
INJECT_GRACE_S = 0.3  # an input event up to this long after one of our injections is ours
RESUME_S = 5.0  # the REPL resumes after this long with no operator input
WAIT_FRESH_S = 1.0  # a "wait" heartbeat older than this means the REPL is not waiting

FIRST_EVENT_GRACE_S = 0.3  # after start: no idle event yet means active, not unknown
SILENT_S = 5.0  # after start: no event at all for this long means idlewatch is silent
RESTART_S = 2.0  # wait before restarting idlewatch after it exits
TICK_S = 0.02
IDLE_EXIT_S = 3600.0  # the watcher exits after this long without a request
CLIENT_IDLE_S = 10.0
RETAIN_S = 120.0  # events and spans older than this are dropped
JOURNAL_KEEP_BYTES = 65536  # at start, read only the last part of an old journal
JOURNAL_ROTATE_BYTES = 1 << 20
ENSURE_TIMEOUT_S = 5.0
MAX_LINE_BYTES = 65536


def default_idlewatch() -> str:
    explicit = os.environ.get(IDLEWATCH_ENV, "").strip()
    if explicit:
        return explicit
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(cache, "game-control", "bin", "idlewatch")


class Paths:
    """The files of one state directory."""

    def __init__(self, state_dir: str = STATE_DIR) -> None:
        self.state_dir = os.path.abspath(state_dir)
        self.socket = os.path.join(self.state_dir, SOCKET_NAME)
        self.journal = os.path.join(self.state_dir, JOURNAL_NAME)
        self.log = os.path.join(self.state_dir, LOG_NAME)
        self.lock = os.path.join(self.state_dir, LOCK_NAME)
        self.pill = os.path.join(self.state_dir, PILL_NAME)
        self.pause = os.path.join(self.state_dir, PAUSE_NAME)
        self.shots = os.path.join(self.state_dir, SHOTS_NAME)


def _log(message: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} takeover: {message}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# Injection journal
# ---------------------------------------------------------------------------


def span_line(begin: float, end: float, source: str) -> bytes:
    """One journal line: {"k":"span","b":...,"e":...,"by":...}."""
    return (json.dumps({"k": "span", "b": round(begin, 6), "e": round(end, 6), "by": source}) + "\n").encode()


def append_span(begin: float, end: float, source: str, journal: str | None = None) -> bool:
    """Record one injection. Fails soft: returns False and never raises, so input is never blocked by it."""
    path = journal or Paths().journal
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC, 0o600)
    except OSError:
        return False
    try:
        os.write(fd, span_line(begin, end, source))
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


class Journal:
    """Reads the spans appended since the last read. Survives truncation and rotation."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.offset: int | None = None  # None: not read yet
        self.tail = b""

    def read(self) -> list[tuple[float, float, str]]:
        try:
            size = os.stat(self.path).st_size
        except OSError:
            return []
        if self.offset is None:
            self.offset = max(0, size - JOURNAL_KEEP_BYTES)
        if size < self.offset:
            self.offset, self.tail = 0, b""
        if size == self.offset:
            return []
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self.offset)
                data = fh.read(size - self.offset)
        except OSError:
            return []
        self.offset += len(data)
        lines = (self.tail + data).split(b"\n")
        self.tail = lines.pop()
        spans: list[tuple[float, float, str]] = []
        for line in lines:
            span = parse_span(line)
            if span is not None:
                spans.append(span)
        return spans

    def rotate_if_big(self) -> None:
        """Move a big journal aside once it has been read to the end. Writers reopen it per span."""
        try:
            size = os.stat(self.path).st_size
        except OSError:
            return
        if size >= JOURNAL_ROTATE_BYTES and self.offset is not None and self.offset >= size:
            with contextlib.suppress(OSError):
                os.replace(self.path, self.path + ".1")
            self.offset, self.tail = 0, b""


def parse_span(line: bytes) -> tuple[float, float, str] | None:
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.get("k") != "span":
        return None
    begin, end = obj.get("b"), obj.get("e")
    if isinstance(begin, bool) or isinstance(end, bool) or not isinstance(begin, (int, float)) or not isinstance(end, (int, float)):
        return None
    if not (math.isfinite(begin) and math.isfinite(end)) or end < begin:
        return None
    return float(begin), float(end), str(obj.get("by", ""))


# ---------------------------------------------------------------------------
# Classification (pure)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Answer:
    state: str  # "unknown" (just started), "active", "idle", "silent" (idlewatch sends nothing)
    last_user: float | None
    remaining: float  # seconds until the REPL may send input; 0 means go


def covered(instant: float, spans: Iterable[tuple[float, float, str]]) -> bool:
    """True when instant falls in an injection span, or within INJECT_GRACE_S after one."""
    return any(begin <= instant <= end + INJECT_GRACE_S for begin, end, _source in spans)


def classify(
    now: float,
    *,
    started: float,
    last_kind: str | None,
    events: Iterable[tuple[float, str]],
    spans: Iterable[tuple[float, float, str]],
) -> Answer:
    """Work out the state and the last user input at time now.

    events: (time, "input" | "idle") from idlewatch, oldest first.
    last_kind: the kind of the newest event ever, or None when idlewatch sent none.
    """
    spans = list(spans)
    events = list(events)
    if last_kind is None:
        age = now - started
        if age < FIRST_EVENT_GRACE_S:
            state = "unknown"
        elif age < SILENT_S:
            state = "active"  # no idle since start: there was input since start
        else:
            state = "silent"
    elif last_kind == "input":
        state = "active"
    else:
        state = "idle"

    candidates = [instant if kind == "input" else instant - IDLE_TIMEOUT_S for instant, kind in events]
    if state == "active":
        candidates.append(now)  # continuous input produces no events: input is still going on
    user = [instant for instant in candidates if instant <= now + 0.05 and not covered(instant, spans)]
    last_user = max(user) if user else None
    remaining = max(0.0, RESUME_S - (now - last_user)) if last_user is not None else 0.0
    return Answer(state=state, last_user=last_user, remaining=remaining)


def takeover_message(seconds: int) -> dict[str, Any]:
    return {
        "kind": "takeover",
        "seconds": seconds,
        "text": f"No input detected \u2014 resuming in {seconds} s",
        "source": "takeover",
    }


ACTING_MESSAGE: dict[str, Any] = {"kind": "status", "state": "acting"}


class PillTracker:
    """The countdown on the pill. Pure: the caller gives the time-dependent inputs."""

    def __init__(self) -> None:
        self.counting = False
        self.seconds: int | None = None

    def step(self, *, remaining: float, waiting: bool, manual: bool) -> list[dict[str, Any]]:
        if waiting and not manual and remaining > 0:
            seconds = max(1, math.ceil(remaining))
            out = [takeover_message(seconds)] if seconds != self.seconds else []
            self.counting, self.seconds = True, seconds
            return out
        if self.counting:
            self.counting, self.seconds = False, None
            return [dict(ACTING_MESSAGE)]
        return []


class PillSender:
    """Datagrams to the pill socket. A missing pill is fine."""

    def __init__(self, path: str) -> None:
        self.path = path

    def send(self, message: dict[str, Any]) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            sock.sendto(json.dumps(message).encode(), self.path)
        except OSError:
            pass
        finally:
            sock.close()


# ---------------------------------------------------------------------------
# The watcher
# ---------------------------------------------------------------------------


class Watcher:
    """idlewatch, the journal, the state and the pill. Single-threaded: the serve loop drives it."""

    def __init__(
        self,
        paths: Paths,
        *,
        idlewatch: str,
        clock: Callable[[], float] = time.time,
        pill: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.paths = paths
        self.idlewatch = idlewatch
        self.clock = clock
        self.pill_tracker = PillTracker()
        self.pill = pill or PillSender(paths.pill).send
        self.journal = Journal(paths.journal)
        self.events: collections.deque[tuple[float, str]] = collections.deque()
        self.spans: list[tuple[float, float, str]] = []
        self.last_kind: str | None = None
        self.started = clock()
        self.proc: subprocess.Popen[bytes] | None = None
        self.buf = b""
        self.idle_error: str | None = None
        self.next_start = 0.0
        self.wait_at: float | None = None
        self.wait_manual = False
        self.wait_pill = False

    # -- idlewatch ----------------------------------------------------------

    def start_idlewatch(self, now: float) -> None:
        if not (os.path.isfile(self.idlewatch) and os.access(self.idlewatch, os.X_OK)):
            self.idle_error = f"idlewatch is not built ({self.idlewatch}); index.ts builds it when pi loads"
            self.next_start = now + RESTART_S
            return
        try:
            proc = subprocess.Popen(
                [self.idlewatch, str(int(round(IDLE_TIMEOUT_S * 1000)))],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except OSError as exc:
            self.idle_error = f"idlewatch did not start: {exc}"
            self.next_start = now + RESTART_S
            return
        assert proc.stdout is not None
        os.set_blocking(proc.stdout.fileno(), False)
        self.proc, self.buf, self.idle_error = proc, b"", None
        self.started, self.last_kind = now, None

    def stop_idlewatch(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        with contextlib.suppress(OSError):
            proc.terminate()
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(Exception):
                proc.wait(timeout=1.0)
        if proc.stdout is not None:
            proc.stdout.close()

    @staticmethod
    def wait_for_exit(proc: subprocess.Popen[bytes]) -> int | None:
        """The exit status of a process whose output ended: it is about to exit, so wait a moment."""
        try:
            return proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            return None

    def poll_idlewatch(self, now: float) -> None:
        if self.proc is None or self.proc.stdout is None:
            if now >= self.next_start:
                self.start_idlewatch(now)
            return
        try:
            data = os.read(self.proc.stdout.fileno(), 65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            code = self.wait_for_exit(self.proc)
            self.stop_idlewatch()
            self.idle_error = f"idlewatch exited (status {code}); restarting"
            self.next_start = now + RESTART_S
            return
        self.buf += data
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            self.add_event_line(line, now)
        if len(self.buf) > MAX_LINE_BYTES:
            self.buf = b""

    def add_event_line(self, line: bytes, now: float) -> None:
        parts = line.decode("utf-8", "replace").split()
        if len(parts) != 2 or parts[1] not in ("input", "idle"):
            return
        try:
            instant = float(parts[0])
        except ValueError:
            return
        self.events.append((instant, parts[1]))
        self.last_kind = parts[1]

    # -- journal and retention ----------------------------------------------

    def refresh(self, now: float) -> None:
        self.spans.extend(self.journal.read())
        self.journal.rotate_if_big()
        horizon = now - RETAIN_S
        while self.events and self.events[0][0] < horizon:
            self.events.popleft()
        self.spans = [span for span in self.spans if span[1] >= horizon]

    # -- answers ------------------------------------------------------------

    def answer(self, now: float) -> dict[str, Any]:
        if self.idle_error is not None:
            return {"ok": False, "error": self.idle_error, "state": "unavailable", "last_user": None, "remaining": 0.0, "now": now}
        result = classify(now, started=self.started, last_kind=self.last_kind, events=self.events, spans=self.spans)
        if result.state == "silent":
            return {
                "ok": False,
                "error": "idlewatch sent no input events since it started (no idle notification from the compositor)",
                "state": "silent",
                "last_user": None,
                "remaining": 0.0,
                "now": now,
            }
        return {
            "ok": True,
            "state": result.state,
            "last_user": None if result.last_user is None else round(result.last_user, 3),
            "remaining": round(result.remaining, 3),
            "now": now,
        }

    def handle(self, request: Any, now: float) -> dict[str, Any]:
        if not isinstance(request, dict):
            return {"ok": False, "error": "a request is a JSON object with an 'op' field"}
        op = request.get("op")
        if op == "ping":
            return {"ok": True, "pong": True, "pid": os.getpid(), "idlewatch": "running" if self.proc is not None else (self.idle_error or "starting")}
        if op == "check":
            self.poll_idlewatch(now)
            self.refresh(now)
            if request.get("wait"):
                self.wait_at = now
                self.wait_manual = bool(request.get("manual"))
                self.wait_pill = request.get("pill") is True
            return self.answer(now)
        if op == "status":
            self.poll_idlewatch(now)
            self.refresh(now)
            return {**self.answer(now), "pid": os.getpid(), "idlewatch": self.idlewatch, "spans": len(self.spans), "events": len(self.events)}
        if op in regions.IMAGE_OPS:
            return regions.handle(request, self.paths.shots)
        return {"ok": False, "error": f"unknown op {op!r}; ops: ping, check, status, diff, crop"}

    def tick(self, now: float) -> None:
        self.poll_idlewatch(now)
        self.refresh(now)
        waiting = self.wait_at is not None and now - self.wait_at < WAIT_FRESH_S
        current = self.answer(now)
        remaining = current["remaining"] if current.get("ok") else 0.0
        # A run that does not show on the island (a terminal session's, by default) gets no countdown.
        for message in self.pill_tracker.step(remaining=remaining, waiting=waiting and self.wait_pill, manual=self.wait_manual):
            self.pill(message)


# ---------------------------------------------------------------------------
# Socket server and daemon
# ---------------------------------------------------------------------------


def ensure_private_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        raise OSError(f"{path} is not a directory")
    if st.st_uid != os.getuid():
        raise OSError(f"{path} is not owned by this user")
    if stat.S_IMODE(st.st_mode) != 0o700:
        os.chmod(path, 0o700)


def acquire_lock(path: str) -> int:
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise OSError("another takeover watcher is running (lock held)") from None
    return fd


def bind_listener(path: str) -> socket.socket:
    """Bind the query socket, mode 0600. Call only while holding the lock: a stale file is replaced."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISSOCK(st.st_mode):
            raise OSError(f"{path} exists and is not a socket")
        os.unlink(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_umask = os.umask(0o177)
    try:
        sock.bind(path)
    finally:
        os.umask(old_umask)
    os.chmod(path, 0o600)
    sock.listen(8)
    sock.setblocking(False)
    return sock


def request(path: str, payload: dict[str, Any], timeout: float = 2.0) -> dict[str, Any]:
    """One request, one reply. Raises OSError (not running) or ValueError (bad reply)."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall(json.dumps(payload).encode() + b"\n")
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    finally:
        sock.close()
    reply = json.loads(buf.split(b"\n", 1)[0] or b"null")
    if not isinstance(reply, dict):
        raise ValueError("reply is not a JSON object")
    return reply


def serve(paths: Paths, *, idlewatch: str, idle_exit_s: float = IDLE_EXIT_S, clock: Callable[[], float] = time.time) -> int:
    try:
        ensure_private_dir(paths.state_dir)
        lock_fd = acquire_lock(paths.lock)
    except OSError as exc:
        _log(str(exc))
        return 3
    watcher = Watcher(paths, idlewatch=idlewatch, clock=clock)
    listener: socket.socket | None = None
    clients: dict[socket.socket, tuple[bytearray, float]] = {}
    stop = False

    def on_signal(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    try:
        try:
            listener = bind_listener(paths.socket)
        except OSError as exc:
            _log(str(exc))
            return 2
        watcher.start_idlewatch(clock())
        _log(f"ready on {paths.socket}; idlewatch {idlewatch}")
        last_request = clock()
        while not stop:
            watch: list[Any] = [listener, *clients]
            ready, _, _ = select.select(watch, [], [], TICK_S)
            now = clock()
            for item in ready:
                if item is listener:
                    try:
                        conn, _addr = listener.accept()
                    except BlockingIOError:
                        continue
                    conn.setblocking(False)
                    clients[conn] = (bytearray(), now)
                    continue
                buf, _last = clients[item]
                try:
                    data = item.recv(65536)
                except BlockingIOError:
                    continue
                except OSError:
                    data = b""
                if not data:
                    del clients[item]
                    item.close()
                    continue
                buf += data
                clients[item] = (buf, now)
                last_request = now
                while b"\n" in buf:
                    line, rest = bytes(buf).split(b"\n", 1)
                    buf[:] = rest
                    reply = _reply(watcher, line, now)
                    with contextlib.suppress(OSError):
                        item.sendall(json.dumps(reply, ensure_ascii=True).encode() + b"\n")
                if len(buf) > MAX_LINE_BYTES:
                    del clients[item]
                    item.close()
            watcher.tick(now)
            for conn, (_buf, last) in list(clients.items()):
                if now - last > CLIENT_IDLE_S:
                    del clients[conn]
                    conn.close()
            if now - last_request > idle_exit_s:
                _log("idle: no request for the idle limit, exiting")
                break
        return 0
    finally:
        watcher.stop_idlewatch()
        for conn in list(clients):
            with contextlib.suppress(OSError):
                conn.close()
        if listener is not None:
            listener.close()
            with contextlib.suppress(OSError):
                os.unlink(paths.socket)
        os.close(lock_fd)


def _reply(watcher: Watcher, line: bytes, now: float) -> dict[str, Any]:
    if not line.strip():
        return {"ok": False, "error": "empty request"}
    try:
        payload = json.loads(line)
    except ValueError as exc:
        return {"ok": False, "error": f"not JSON: {exc}"}
    try:
        return watcher.handle(payload, now)
    except Exception as exc:  # keep serving; the watcher must not die on one bad request
        _log(f"internal error: {type(exc).__name__}: {exc}")
        return {"ok": False, "error": f"internal error: {type(exc).__name__}"}


def ensure(paths: Paths, *, idlewatch: str, timeout: float = ENSURE_TIMEOUT_S) -> dict[str, Any]:
    """Start the watcher unless it answers. Returns {"ok": bool, ...}; never raises."""
    try:
        reply = request(paths.socket, {"op": "ping"}, timeout=0.5)
        if reply.get("ok"):
            return {"ok": True, "started": False, "idlewatch": reply.get("idlewatch")}
    except (OSError, ValueError):
        pass
    try:
        ensure_private_dir(paths.state_dir)
        log_fd = os.open(paths.log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    except OSError as exc:
        return {"ok": False, "error": f"cannot write {paths.state_dir}: {exc}"}
    try:
        proc = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "serve", "--state-dir", paths.state_dir, "--idlewatch", idlewatch],
            stdin=subprocess.DEVNULL,
            stdout=log_fd,
            stderr=log_fd,
            cwd="/",
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        return {"ok": False, "error": f"cannot start the watcher: {exc}"}
    finally:
        os.close(log_fd)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            reply = request(paths.socket, {"op": "ping"}, timeout=0.5)
            if reply.get("ok"):
                return {"ok": True, "started": True, "idlewatch": reply.get("idlewatch")}
        except (OSError, ValueError):
            pass
        # Exit status 3 means another watcher holds the lock and is starting: keep waiting for it.
        if proc.poll() not in (None, 0, 3):
            break
        time.sleep(0.05)
    return {"ok": False, "error": f"the takeover watcher did not start: {_log_tail(paths.log)}"}


def _log_tail(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()[-3:]
    except OSError:
        return "(no log)"
    return "".join(lines).strip() or "(empty log)"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Takeover pause watcher for game-control.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("serve", "ensure", "check", "status"):
        p = sub.add_parser(name)
        p.add_argument("--state-dir", default=STATE_DIR)
        p.add_argument("--idlewatch", default=None)
        if name == "serve":
            p.add_argument("--idle-exit", type=float, default=IDLE_EXIT_S, help="seconds; 0 = never")
    args = parser.parse_args(argv)
    paths = Paths(args.state_dir)
    idlewatch = args.idlewatch or default_idlewatch()
    if args.cmd == "serve":
        return serve(paths, idlewatch=idlewatch, idle_exit_s=args.idle_exit or float("inf"))
    if args.cmd == "ensure":
        result = ensure(paths, idlewatch=idlewatch)
        print(json.dumps(result))
        return 0 if result.get("ok") else 1
    try:
        reply = request(paths.socket, {"op": "check" if args.cmd == "check" else "status"})
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": f"no watcher at {paths.socket}: {exc}"}))
        return 1
    print(json.dumps(reply))
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
