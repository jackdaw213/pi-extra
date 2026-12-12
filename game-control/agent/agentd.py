#!/usr/bin/env python3
"""agentd: the KDE agent's daemon. One Pi RPC process, one conversation, the pill and the CLI.

What it does:

- Starts `pi-bolt --mode rpc` (pi_command.py) on the first question and keeps it. The conversation
  lasts until `new` (a new session) or until the daemon stops. One question runs at a time: the
  model is one local server, so a second question while one runs is refused, never queued.
- Feeds the status pill (pill.sock) from Pi's events, as the terminal Pi's pill does (mapping.py).
  It also opens the ask panel with the question and the answer.
- Takes asks and clicks from the pill (pill-events.sock): ask, ask_hide, stop, pause, resume.
- Takes commands from the CLI (kde-agent, on agent.sock, one JSON line per request):
  ask, toggle, stop, new, status, ping, quit.

Files in the pill directory (GAME_CONTROL_PILL_DIR, default /tmp/game-control, mode 0700):
agent.sock (commands), pill-events.sock (clicks), pill.sock (the overlay listens here, not us),
agentd.lock (one daemon), agentd.log (stderr, the Pi child's stderr in pi.log).

Single-threaded: one select loop drives the control socket, the pill events, and the Pi pipes.
"""

from __future__ import annotations

import fcntl
import json
import os
import select
import signal
import socket
import sys
import time
from typing import Any, Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import pi_command  # noqa: E402
from mapping import DIALOG_METHODS, Run, pill_for_event, settle_state  # noqa: E402
from pill import PillTransport  # noqa: E402
from rpc import RpcProcess  # noqa: E402

OVERLAY_DIR = os.path.normpath(os.path.join(HERE, "..", "overlay"))
if OVERLAY_DIR not in sys.path:
    sys.path.insert(0, OVERLAY_DIR)
from paths import ensure_private_dir, fix_environment  # noqa: E402

DEFAULT_PILL_DIR = "/tmp/game-control"
AGENT_SOCKET_NAME = "agent.sock"
LOCK_NAME = "agentd.lock"
PI_LOG_NAME = "pi.log"
DAEMON_LOG_NAME = "agentd.log"
PILL_CONTROL_LIMIT = 64 * 1024
REQUEST_TIMEOUT_S = 2.0
ABORT_WAIT_S = 15.0
QUIT_WAIT_S = 5.0
LOOP_MAX_S = 0.25
ANSWER_CHARS = 20_000

STATE_DIR_ENV = "GAME_CONTROL_STATE_DIR"
PILL_DIR_ENV = "GAME_CONTROL_PILL_DIR"
OVERLAY_ENV = "GAME_CONTROL_OVERLAY"


def pill_directory(env: dict[str, str]) -> str:
    return env.get(PILL_DIR_ENV) or DEFAULT_PILL_DIR


def pause_flag_path(env: dict[str, str]) -> str:
    """The takeover flag file that desktop_script reads (desktop-script.ts PAUSE_FLAG_DIR)."""
    return os.path.join(env.get(STATE_DIR_ENV) or DEFAULT_PILL_DIR, "pause")


class Conn:
    """One CLI connection: one request line, one reply line, then closed."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock

    def reply(self, value: dict[str, Any]) -> None:
        data = json.dumps(value, ensure_ascii=False).encode("utf-8") + b"\n"
        try:
            self.sock.sendall(data)
        except OSError:
            pass
        self.close()

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def read_request(sock: socket.socket) -> Optional[dict[str, Any]]:
    """One JSON object terminated by LF, or None when the client sent nothing usable."""
    sock.settimeout(REQUEST_TIMEOUT_S)
    buf = b""
    try:
        while b"\n" not in buf and len(buf) < PILL_CONTROL_LIMIT:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
    except OSError:
        return None
    line = buf.split(b"\n", 1)[0].strip()
    try:
        value = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


class Agent:
    """The daemon's state and its handlers. The loop in `serve` calls them; tests call them directly."""

    def __init__(
        self,
        env: dict[str, str],
        transport: PillTransport,
        paths: Optional[pi_command.AgentPaths] = None,
        rpc_factory: Optional[Callable[[list[str], str, dict[str, str], str], RpcProcess]] = None,
        log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.env = env
        self.pill = transport
        self.paths = paths or pi_command.default_paths()
        self.directory = pill_directory(env)
        self.pi_log = os.path.join(self.directory, PI_LOG_NAME)
        self.rpc_factory = rpc_factory or self._spawn_rpc
        self.log = log or (lambda text: sys.stderr.write(f"agentd: {text}\n"))
        self.rpc: Optional[RpcProcess] = None
        self.run: Optional[Run] = None
        self.run_waiters: list[Conn] = []
        self.paused = False
        self.field_open = False
        self.quit_requested = False
        self.quit_started = False
        self.next_id = 1
        self.pending: dict[str, Callable[[dict[str, Any]], None]] = {}
        self.abort_deadline: Optional[float] = None
        self.quit_deadline: Optional[float] = None
        self.listener: Optional[socket.socket] = None

    # -- Pi child ------------------------------------------------------------

    def _spawn_rpc(self, argv: list[str], cwd: str, env: dict[str, str], stderr_path: str) -> RpcProcess:
        return RpcProcess(argv, cwd, env, stderr_path)

    def ensure_pi(self) -> Optional[str]:
        """Start the Pi child when it is not running. Returns an error text, or None when it runs."""
        if self.rpc is not None and self.rpc.alive():
            return None
        if self.rpc is not None:
            self._forget_rpc()
        missing = pi_command.missing_files(self.paths)
        if missing:
            return "the agent files are missing: " + "; ".join(missing)
        try:
            home = pi_command.prepare_agent_home(self.paths)
        except OSError as err:
            return f"the agent folder is not usable: {err}"
        argv = pi_command.pi_argv(self.paths)
        env = dict(self.env)
        env["GAME_CONTROL_AGENT"] = "1"
        try:
            self.rpc = self.rpc_factory(argv, home, env, self.pi_log)
        except OSError as err:
            return f"pi-bolt did not start: {err}"
        self.log(f"pi started, pid {self.rpc.pid}")
        return None

    def _forget_rpc(self) -> None:
        rpc = self.rpc
        self.rpc = None
        if rpc is None:
            return
        for callback in list(self.pending.values()):
            callback({"success": False, "error": "the agent process stopped"})
        self.pending.clear()
        self.abort_deadline = None
        rpc.kill()
        rpc.wait(1.0)
        rpc.release()

    def send_command(self, record: dict[str, Any], on_response: Optional[Callable[[dict[str, Any]], None]] = None) -> str:
        rid = f"d{self.next_id}"
        self.next_id += 1
        record = dict(record, id=rid)
        if on_response is not None:
            self.pending[rid] = on_response
        assert self.rpc is not None
        self.rpc.queue(record)
        self.rpc.flush()
        return rid

    # -- pill ----------------------------------------------------------------

    def pill_send(self, kind: str, **fields: Any) -> None:
        message: dict[str, Any] = {"kind": kind, "source": "agent"}
        message.update({k: v for k, v in fields.items() if v is not None})
        self.pill.send(message)

    def note(self, text: str) -> None:
        self.pill_send("step", text=text)

    # -- asks ----------------------------------------------------------------

    def start_ask(self, text: str, reply: Optional[Conn], source: str) -> None:
        question = text.strip()
        if not question:
            if reply:
                reply.reply({"ok": False, "error": "the question is empty"})
            return
        if self.run is not None:
            message = "the agent is still answering: wait, or run kde-agent stop"
            if reply:
                reply.reply({"ok": False, "error": message})
            else:
                self.note(message)
            return
        error = self.ensure_pi()
        if error:
            self.pill_send("status", state="error", text=error)
            if reply:
                reply.reply({"ok": False, "error": error})
            return
        self.run = Run(question=question, source=source)
        if reply is not None:
            self.run_waiters.append(reply)
        self.pill_send("clear")
        self.pill_send("ask", state="answer", text=question)
        self.pill_send("status", state="thinking")
        self.send_command({"type": "prompt", "message": question}, self._on_prompt_response)

    def _on_prompt_response(self, response: dict[str, Any]) -> None:
        if response.get("success") is True:
            return
        error = str(response.get("error") or "pi refused the question")
        self.finish_run(aborted=False, error=error)

    def finish_run(self, aborted: bool, error: Optional[str]) -> None:
        run = self.run
        if run is None:
            return
        self.run = None
        self.abort_deadline = None
        state = settle_state(aborted, error)
        self.pill_send("status", state=state, text=error or "")
        self.pill_send("ask", state="answer", text=run.question)
        answer = run.answer[-ANSWER_CHARS:]
        result = {
            "ok": error is None and not aborted,
            "question": run.question,
            "answer": answer,
            "tools": run.tools,
            "aborted": aborted,
            "error": error,
        }
        waiters, self.run_waiters = self.run_waiters, []
        for conn in waiters:
            conn.reply(result)
        self.log(f"run settled: {state}, tools {run.tools}")

    def stop_run(self) -> bool:
        """Abort the running turn. False when nothing runs."""
        if self.run is None or self.rpc is None:
            return False
        self.send_command({"type": "abort"})
        self.abort_deadline = time.monotonic() + ABORT_WAIT_S
        return True

    def set_pause(self, paused: bool) -> None:
        self.paused = paused
        path = pause_flag_path(self.env)
        try:
            if paused:
                os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write("agent\n")
            else:
                os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as err:
            self.log(f"pause flag {path}: {err}")
        if self.run is not None:
            self.pill_send("status", state="paused" if paused else "thinking")

    # -- Pi records ----------------------------------------------------------

    def handle_record(self, record: dict[str, Any]) -> None:
        kind = record.get("type")
        if kind == "response":
            rid = record.get("id")
            callback = self.pending.pop(rid, None) if isinstance(rid, str) else None
            if callback is not None:
                callback(record)
            return
        if kind == "extension_ui_request":
            if record.get("method") in DIALOG_METHODS and self.rpc is not None:
                # No UI here: a dialog is answered with "cancelled", so the run does not wait for it.
                self.rpc.queue({"type": "extension_ui_response", "id": record.get("id"), "cancelled": True})
                self.rpc.flush()
            return
        if kind == "extension_error":
            self.log(f"extension error in {record.get('extensionPath')}: {record.get('error')}")
            return
        messages, notes = pill_for_event(record, self.run, self.paused)
        for message in messages:
            self.pill_send(message["kind"], **{k: v for k, v in message.items() if k != "kind"})
        if self.run is not None and "tool" in notes and notes["tool"] and notes["tool"] not in self.run.tools:
            self.run.tools.append(notes["tool"])
        if self.run is not None and "error" in notes:
            self.run.error = notes["error"]
        if "aborted" in notes:
            run = self.run
            error = run.error if run is not None else None
            self.finish_run(aborted=bool(notes["aborted"]), error=error)

    def rpc_gone(self) -> None:
        """The Pi child exited or closed its output."""
        code = self.rpc.wait(1.0) if self.rpc is not None else None  # its stdout closed: it is exiting
        self.log(f"pi exited (code {code})")
        if self.run is not None:
            self.finish_run(aborted=False, error=f"the agent process stopped (exit code {code}); details in {self.pi_log}")
        self._forget_rpc()

    # -- pill clicks ---------------------------------------------------------

    def handle_pill_event(self, event: dict[str, Any]) -> None:
        name = event.get("event")
        if name == "stop":
            self.set_pause(False)
            self.stop_run()
        elif name == "pause":
            self.set_pause(True)
        elif name == "resume":
            self.set_pause(False)
        elif name == "ask":
            self.field_open = False
            text = event.get("text")
            self.start_ask(text if isinstance(text, str) else "", None, source="pill")
        elif name == "ask_hide":
            self.field_open = False

    # -- CLI -----------------------------------------------------------------

    def handle_control(self, request: dict[str, Any], conn: Conn) -> None:
        cmd = request.get("cmd")
        if cmd == "ping":
            conn.reply({"ok": True, "pid": os.getpid()})
        elif cmd == "status":
            conn.reply(self.status())
        elif cmd == "toggle":
            self.field_open = not self.field_open
            self.pill_send("ask", state="open" if self.field_open else "close")
            conn.reply({"ok": True, "field": "open" if self.field_open else "closed"})
        elif cmd == "ask":
            text = request.get("text")
            self.start_ask(text if isinstance(text, str) else "", conn, source="cli")
        elif cmd == "stop":
            stopped = self.stop_run()
            if stopped:
                self.set_pause(False)
            conn.reply({"ok": True, "stopped": stopped})
        elif cmd == "new":
            self.new_session(conn)
        elif cmd == "quit":
            self.begin_quit()
            conn.reply({"ok": True, "quitting": True})
        else:
            conn.reply({"ok": False, "error": f"unknown command: {cmd!r}"})

    def new_session(self, conn: Conn) -> None:
        if self.run is not None:
            conn.reply({"ok": False, "error": "the agent is still answering: run kde-agent stop first"})
            return
        error = self.ensure_pi()
        if error:
            conn.reply({"ok": False, "error": error})
            return

        def done(response: dict[str, Any]) -> None:
            if response.get("success") is True:
                data = response.get("data") if isinstance(response.get("data"), dict) else {}
                self.pill_send("clear")
                conn.reply({"ok": True, "cancelled": bool(data.get("cancelled"))})
            else:
                conn.reply({"ok": False, "error": str(response.get("error") or "new session failed")})

        self.send_command({"type": "new_session"}, done)

    def status(self) -> dict[str, Any]:
        running = self.rpc is not None and self.rpc.alive()
        return {
            "ok": True,
            "pid": os.getpid(),
            "pi_running": running,
            "pi_pid": self.rpc.pid if running and self.rpc else None,
            "busy": self.run is not None,
            "question": self.run.question if self.run is not None else None,
            "field_open": self.field_open,
            "paused": self.paused,
            "pill_dir": self.directory,
            "pill_queue": len(self.pill.queue),
        }

    def begin_quit(self) -> None:
        """Stop the run, close Pi's input (it shuts down), and end the loop when Pi has gone."""
        if self.quit_started:
            return
        self.quit_started = True
        self.quit_requested = True
        if self.run is not None:
            self.stop_run()
        if self.rpc is not None:
            self.rpc.close()
            self.quit_deadline = time.monotonic() + QUIT_WAIT_S

    # -- timers --------------------------------------------------------------

    def tick(self, now: float) -> None:
        if self.abort_deadline is not None and now >= self.abort_deadline and self.run is not None:
            # Pi did not settle after the abort: finish the run here and restart the child next time.
            self.log("abort did not settle; the agent process is restarted on the next question")
            self.finish_run(aborted=True, error=None)
            self._forget_rpc()
        if self.quit_deadline is not None and now >= self.quit_deadline:
            self.quit_deadline = None
            if self.rpc is not None:
                self.rpc.kill()

    # -- the loop ------------------------------------------------------------

    def loop_once(self, timeout: float) -> bool:
        """One pass of the select loop. False when the daemon should stop."""
        assert self.listener is not None
        if self.quit_requested:
            self.begin_quit()
        readable = [self.listener, self.pill.events_sock]
        writable: list[int] = []
        if self.rpc is not None:
            readable.append(self.rpc.stdout_fd)
            if self.rpc.wants_write():
                writable.append(self.rpc.stdin_fd)
        try:
            r, w, _ = select.select(readable, writable, [], timeout)
        except InterruptedError:
            r, w = [], []
        if self.listener in r:
            self.guarded(self.accept_control)
        if self.pill.events_sock in r:
            for event in self.pill.read_events():
                self.guarded(self.handle_pill_event, event)
        if self.rpc is not None and self.rpc.stdout_fd in r:
            for record in self.rpc.read():
                self.guarded(self.handle_record, record)
            if self.rpc is not None and self.rpc.eof:
                self.guarded(self.rpc_gone)
        if self.rpc is not None and self.rpc.stdin_fd in w:
            self.rpc.flush()
        self.pill.flush()
        self.guarded(self.tick, time.monotonic())
        return not (self.quit_requested and self.rpc is None)

    def guarded(self, handler: Callable[..., Any], *args: Any) -> None:
        """Run one handler. A bug in it is logged; the daemon keeps running."""
        try:
            handler(*args)
        except Exception as err:  # noqa: BLE001 - keep the daemon alive, report the bug
            self.log(f"error in {getattr(handler, '__name__', 'handler')}: {err!r}")

    def accept_control(self) -> None:
        try:
            sock, _ = self.listener.accept()
        except OSError:
            return
        request = read_request(sock)
        conn = Conn(sock)
        if request is None:
            conn.reply({"ok": False, "error": "no request"})
            return
        self.handle_control(request, conn)

    def serve(self) -> int:
        """Bind the control socket and run until quit. Returns the exit status."""
        if self.listener is None:
            self.listener = bind_control(self.directory)
        self.log(f"listening on {os.path.join(self.directory, AGENT_SOCKET_NAME)}")
        try:
            while self.loop_once(LOOP_MAX_S):
                pass
        finally:
            if self.rpc is not None:
                self.rpc.close()
                if self.rpc.wait(QUIT_WAIT_S) is None:
                    self.rpc.kill()
                self._forget_rpc()
            self.listener.close()
            try:
                os.unlink(os.path.join(self.directory, AGENT_SOCKET_NAME))
            except OSError:
                pass
            self.pill.close()
        return 0


def bind_control(directory: str) -> socket.socket:
    path = os.path.join(directory, AGENT_SOCKET_NAME)
    try:
        os.unlink(path)  # we hold the daemon lock: a socket left here is stale
    except FileNotFoundError:
        pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(path)
    os.chmod(path, 0o600)
    sock.listen(8)
    return sock


def take_daemon_lock(directory: str) -> Optional[int]:
    """The single-daemon lock. None when another daemon holds it."""
    fd = os.open(os.path.join(directory, LOCK_NAME), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def main() -> int:
    env = dict(os.environ)
    runtime = fix_environment(env, os.path.expanduser("~"))
    directory = pill_directory(env)
    ensure_private_dir(directory)
    lock_fd = take_daemon_lock(directory)
    if lock_fd is None:
        sys.stderr.write("agentd: another daemon runs in this pill directory\n")
        return 0
    transport = PillTransport(
        directory,
        runtime=runtime,
        autostart=env.get(OVERLAY_ENV) != "off",
        log_path=os.path.join(directory, "overlay.log"),
    )
    agent = Agent(env, transport)
    # The handlers only set the flag: the loop does the work (a signal can arrive mid-handler).
    signal.signal(signal.SIGTERM, lambda _signum, _frame: setattr(agent, "quit_requested", True))
    signal.signal(signal.SIGHUP, lambda _signum, _frame: setattr(agent, "quit_requested", True))
    agent.log(f"started, pill dir {directory}, pid {os.getpid()}")
    try:
        return agent.serve()
    finally:
        os.close(lock_fd)


if __name__ == "__main__":
    sys.exit(main())
