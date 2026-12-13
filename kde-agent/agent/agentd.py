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
  talk (the one shortcut), ask, toggle (for scripts), stop, new, status, ping, quit, and the
  conversations: sessions, resume, terminal (conversations.py).
- Keeps the conversations (one Pi session file each, under agent_home/sessions). A question that
  starts with "new conversation" (or "new chat", "start over") starts a new one, and the rest of the
  sentence is the first question. After 10 minutes without an answer (KDE_AGENT_IDLE_NEW_S), the
  next question starts a new one too. A resume or terminal request from the model waits until its
  answer has settled, then the switch happens.

Files in the pill directory (KDE_AGENT_PILL_DIR, default /tmp/kde-agent, mode 0700):
agent.sock (commands), pill-events.sock (clicks), pill.sock (the overlay listens here, not us),
agentd.lock (one daemon), agentd.log (stderr, the Pi child's stderr in pi.log).

Guide and voice (WP3b): cards and picture-in-picture are kept here and forwarded to the overlay;
`talk` runs one voice question (talk.py); the operator's memory (memory.py) is put in front of every
question. Answers are text only. The pill gets short action steps (step datagrams), not the thinking
stream.

The picture-in-picture state (`pip` in `status`): "starting" after a play, then "playing" or "error"
(with the error text) when the overlay's player reports (pill-events.sock, event "pip"). The player's
width is kept across videos (KDE_AGENT_PIP_WIDTH; `pip size` changes it).

Follow-up takes: after an answer to a microphone question ends normally, the daemon listens again by
itself (a follow-up take, KDE_AGENT_FOLLOWUP_MS of no-speech window). Heard speech is asked and
chains to the next follow-up. Silence ends the chain. A key press ends the take and keeps the words;
`stop`, `new`, `quit`, a conversation change and a typed question cancel it without a question.

Screenshots (screen.py): a key press (a talk take starts, or a follow-up take), an ask field that opens and
`kde-agent toggle` that opens it grab the active monitor into memory (a thread; nothing is sent to the model).
The picture is kept for 60 s at most. The model's screenshot tool takes it once, or takes a new one. A question
asked while the press picture is held names it in its prompt (the "Screen:" line).

Single-threaded: one select loop drives the control socket, the pill events, the Pi pipes, the talk
engine's output and the screenshot jobs. A screenshot job runs in a thread and wakes the loop when it ends.
"""

from __future__ import annotations

import base64
import fcntl
import json
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import conversations  # noqa: E402
import guide  # noqa: E402
import memory  # noqa: E402
import pi_command  # noqa: E402
import screen  # noqa: E402
import talk  # noqa: E402
from mapping import DIALOG_METHODS, Run, pill_for_event, settle_state  # noqa: E402
from pill import PillTransport  # noqa: E402
from rpc import RpcProcess  # noqa: E402

OVERLAY_DIR = os.path.normpath(os.path.join(HERE, "..", "overlay"))
if OVERLAY_DIR not in sys.path:
    sys.path.insert(0, OVERLAY_DIR)
from paths import ensure_private_dir, fix_environment  # noqa: E402
from protocol import PIP_EVENT_TEXT_CHARS, clamp_pip_width, pip_height  # noqa: E402

DEFAULT_PILL_DIR = "/tmp/kde-agent"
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
BIN_DIR = os.path.normpath(os.path.join(HERE, "bin"))
TALK_WAIT_S = 120.0
TALK_KILL_S = 10.0
# The island's hints (one line each). The pill shows them as a step, so the operator sees why nothing started.
STILL_WORKING = "Still working. Click Stop to cancel."
STILL_LISTENING = "Still listening. Press talk again to end the take."

STATE_DIR_ENV = "KDE_AGENT_STATE_DIR"
PILL_DIR_ENV = "KDE_AGENT_PILL_DIR"
OVERLAY_ENV = "KDE_AGENT_OVERLAY"
DRY_RUN_ENV = "KDE_AGENT_DRY_RUN"
PIP_CORNER_ENV = "KDE_AGENT_PIP_CORNER"
PIP_STATE_STARTING = "starting"
PIP_STATE_PLAYING = "playing"
PIP_STATE_ERROR = "error"
PIP_NO_VIDEO_ERROR = "the video did not open"
PRESS_SHOT_ENV = "KDE_AGENT_PRESS_SHOT"
# The socket of this daemon, for the pi child's screenshot tool (index.ts, screenshot.ts).
AGENT_SOCKET_ENV = "KDE_AGENT_SOCKET"
TALK_LOG_NAME = "talk.log"
TERMINAL_LOG_NAME = "terminal.log"
# A question waits this long for the press picture still being grabbed (the select loop goes on meanwhile).
PRESS_WAIT_S = 3.0
# The press picture is kept in memory this long at most. The model's first screenshot request takes it.
PRESS_FRESH_S = 60.0
# A screenshot job that does not finish in this time is dropped. screen.py's KWin call (5 s) and its Spectacle
# fallback (10 s) both come before it.
SHOT_KILL_S = 25.0
# A session command (new, switch, get_state) that Pi does not answer within this time: the child is restarted.
CONTROL_WAIT_S = 15.0
NEW_CONVERSATION_NOTE = "New conversation."
NEW_CONVERSATION_TITLE = "New conversation"
NEW_CONVERSATION_READY = "Started a new conversation. Ask your question."
IDLE_NEW_NOTE = "New conversation after a pause."
CHANGING_NOTE = "The conversation is changing: wait a moment."


def pill_directory(env: dict[str, str]) -> str:
    return env.get(PILL_DIR_ENV) or DEFAULT_PILL_DIR


def pause_flag_path(env: dict[str, str]) -> str:
    """The takeover flag file that desktop_script reads (desktop-script.ts PAUSE_FLAG_DIR)."""
    return os.path.join(env.get(STATE_DIR_ENV) or DEFAULT_PILL_DIR, "pause")


def press_shots_on(env: dict[str, str]) -> bool:
    """A screenshot at a key press or an open field. KDE_AGENT_PRESS_SHOT=off (0, false, no) turns it off."""
    return (env.get(PRESS_SHOT_ENV) or "").strip().lower() not in ("off", "0", "false", "no")


class GrabJob:
    """One screenshot in a worker thread: the select loop goes on while it runs and picks up the result when it ends.

    kind: "press" (the monitor, kept in memory), "new" (a model request: grabbed and encoded) or "send" (the press
    picture in memory, encoded for a model request). `meta` holds the reply's fields for "new" and "send".
    """

    def __init__(
        self,
        kind: str,
        work: Callable[[], Any],
        wake: Callable[[], None],
        mode: str,
        conn: Optional[Conn] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> None:
        self.kind = kind
        self.mode = mode
        self.conn = conn
        self.meta = meta or {}
        # The moment of the press (or of the request): epoch for the log, monotonic for the age and the limit.
        self.wall = time.time()
        self.mono = time.monotonic()
        self.kill_at = self.mono + SHOT_KILL_S
        self.result: Any = None
        self.error: Optional[str] = None
        self.finished = threading.Event()
        self._work = work
        self._wake = wake
        # Not a daemon thread: when the process exits, Python waits for a grab in progress to end (its timeouts bound
        # the wait), so a Spectacle picture in its temporary folder is removed.
        self.thread = threading.Thread(target=self._run, name=f"agentd-{kind}")

    def start(self) -> "GrabJob":
        self.thread.start()
        return self

    def _run(self) -> None:
        try:
            self.result = self._work()
        except screen.ScreenError as err:
            self.error = str(err)
        except Exception as err:  # noqa: BLE001 - a bug in a grab must not end the daemon
            self.error = f"the screenshot failed: {err!r}"
        self.finished.set()
        self._wake()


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
        talk_factory: Optional[Callable[[dict[str, str], Optional[str], bool], talk.TalkSession]] = None,
        talk_check: Optional[Callable[[dict[str, str]], list[str]]] = None,
        grabber: Optional[Callable[[str], screen.Grab]] = None,
    ) -> None:
        self.env = env
        self.pill = transport
        self.paths = paths or pi_command.default_paths()
        self.directory = pill_directory(env)
        self.pi_log = os.path.join(self.directory, PI_LOG_NAME)
        self.rpc_factory = rpc_factory or self._spawn_rpc
        self.log = log or (lambda text: sys.stderr.write(f"agentd: {text}\n"))
        self.dry_run = env.get(DRY_RUN_ENV) == "1"
        self.memory_file = memory.memory_path(env)
        self.talk_factory = talk_factory or self._spawn_talk
        self.talk_check = talk_check or (lambda env: talk.missing_stt_files(talk.stt_settings(env)))
        self.talk: Optional[talk.TalkSession] = None
        self.talk_conn: Optional[Conn] = None
        # The take on the air: a follow-up (after an answer, no key press) and whether it is a microphone take.
        self.talk_followup = False
        self.talk_mic = False
        self.followup_enabled = talk.followup_on(env)
        self.talk_deadline: Optional[float] = None
        self.talk_kill_deadline: Optional[float] = None
        self.cards: list[dict] = []
        self.pip: Optional[dict[str, Any]] = None
        # The player's width, kept across videos (KDE_AGENT_PIP_WIDTH is the start value).
        self.pip_width = guide.default_pip_width(env)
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
        # Conversations. session_file is the file Pi writes (get_state); None until Pi has made one.
        # session_epoch counts the switches, so an answer to an older get_state is ignored.
        self.session_file: Optional[str] = None
        self.session_name: Optional[str] = None
        self.session_epoch = 0
        self.session_busy = False
        self.state_waiting = False
        self.control_deadline: Optional[float] = None
        self.deferred: Optional[dict[str, Any]] = None
        # The end of the conversation's last answer; None until one has ended in it (a new or resumed one).
        self.last_answer_end: Optional[float] = None
        self.idle_new_s = conversations.idle_new_seconds(env)
        self.session_cache: dict = {}
        self.launched: list[Any] = []  # the terminal launchers: reaped in tick
        # Screenshots (screen.py): the grab in progress (one at a time), the press picture held in memory, and the
        # model's requests waiting for a picture (served in order). The wake pipe ends the loop's wait when a grab ends.
        self.press_shots_on = press_shots_on(env)
        self.grabber: Callable[[str], screen.Grab] = grabber or (lambda mode: screen.grab(mode, env=self.env))
        self.grab: Optional[GrabJob] = None
        self.press_shot: Optional[dict[str, Any]] = None  # {"grab", "mode", "wall", "mono"}
        self.shot_queue: list[tuple[Conn, str]] = []
        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)
        # A question whose prompt waits for the screenshot in progress: {"question", "until"} (monotonic time).
        self.held_question: Optional[dict[str, Any]] = None

    # -- Pi child ------------------------------------------------------------

    def _spawn_rpc(self, argv: list[str], cwd: str, env: dict[str, str], stderr_path: str) -> RpcProcess:
        return RpcProcess(argv, cwd, env, stderr_path)

    def _spawn_talk(self, env: dict[str, str], wav: Optional[str], followup: bool = False) -> talk.TalkSession:
        return talk.TalkSession(talk.talk_argv(env, wav, followup), env, os.path.join(self.directory, TALK_LOG_NAME))

    def ensure_pi(self) -> Optional[str]:
        """Start the Pi child when it is not running. Returns an error text, or None when it runs."""
        if self.rpc is not None and self.rpc.alive():
            return None
        if self.quit_started:
            return "the daemon is stopping"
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
        env["KDE_AGENT_MODE"] = "1"
        env[AGENT_SOCKET_ENV] = os.path.join(self.directory, AGENT_SOCKET_NAME)
        # The agent's bash runs `kde-agent` (cards, pip, remember): its folder goes first on PATH.
        env["PATH"] = os.pathsep.join(part for part in (BIN_DIR, self.env.get("PATH", "")) if part)
        try:
            self.rpc = self.rpc_factory(argv, home, env, self.pi_log)
        except OSError as err:
            return f"pi-bolt did not start: {err}"
        # A new Pi process starts a new conversation (pi has no --continue here).
        self.session_file = None
        self.session_name = None
        self.last_answer_end = None
        self.log(f"pi started, pid {self.rpc.pid}")
        return None

    def _forget_rpc(self) -> None:
        rpc = self.rpc
        self.rpc = None
        if rpc is None:
            return
        # The child is gone before the waiting callbacks run: a callback may start a new one.
        pending, self.pending = self.pending, {}
        self.abort_deadline = None
        rpc.kill()
        rpc.wait(1.0)
        rpc.release()
        for callback in pending.values():
            callback({"success": False, "error": "the agent process stopped"})

    def send_command(self, record: dict[str, Any], on_response: Optional[Callable[[dict[str, Any]], None]] = None) -> str:
        rid = f"d{self.next_id}"
        self.next_id += 1
        if self.rpc is None or self.quit_started:
            # Pi's input is closed (or closing): nothing is written to it; the caller gets a failure.
            if on_response is not None:
                on_response({"success": False, "error": "the agent process is not running"})
            return rid
        record = dict(record, id=rid)
        if on_response is not None:
            self.pending[rid] = on_response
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

    def pip_send(self, state: str, **fields: Any) -> None:
        """A picture-in-picture message for the overlay (play, pause, resume, close, corner, size). A dry run only records the state."""
        if self.dry_run:
            self.log(f"dry-run: picture-in-picture {state} {json.dumps(fields, ensure_ascii=False)}")
            return
        self.pill_send("pip", state=state, **fields)

    def prompt_for(self, question: str, now: Optional[float] = None) -> str:
        """The question with the operator's memory and the Screen line in front of it (read now, so an edit applies at once)."""
        screen_line = self.screen_line(now)
        try:
            data = memory.load(self.memory_file)
        except OSError as err:
            self.log(f"memory not read: {err}")
            data = {"facts": []}
        return memory.with_memory(question, data, screen_line)

    def screen_line(self, now: Optional[float] = None) -> Optional[str]:
        """The Screen line: a press picture is held in memory (fresh, not fetched yet). None when none is."""
        age = self.press_age(now)
        return screen.press_line(age) if age is not None else None

    # -- asks ----------------------------------------------------------------

    def start_ask(self, text: str, reply: Optional[Conn], source: str, mic: bool = False) -> None:
        question = text.strip()
        if not question:
            if reply:
                reply.reply({"ok": False, "error": "the question is empty"})
            return
        if self.talk is not None and self.talk_followup:
            # A question asked while a follow-up take listens ends that take. Nothing from it is asked.
            self.cancel_followup("a question was asked")
        if self.talk is not None:
            # A typed question while the microphone records: the take is the question, so this one waits.
            if reply:
                reply.reply({"ok": False, "error": "the take is still on: wait, or run kde-agent talk to end it"})
            else:
                self.note(STILL_LISTENING)
            return
        if self.run is not None:
            message = "the agent is still answering: wait, or run kde-agent stop"
            if reply:
                reply.reply({"ok": False, "error": message})
            else:
                self.note(message)
            return
        if self.session_busy or self.deferred is not None:
            if reply:
                reply.reply({"ok": False, "error": CHANGING_NOTE})
            else:
                self.note(CHANGING_NOTE)
            return
        rest = conversations.new_conversation_rest(question)
        if rest is not None:
            self.begin_conversation(rest, reply, source, NEW_CONVERSATION_NOTE, mic)
            return
        if self.idle_expired(time.monotonic()):
            self.begin_conversation(question, reply, source, IDLE_NEW_NOTE, mic)
            return
        self.begin_question(question, reply, source, mic)

    def begin_question(self, question: str, reply: Optional[Conn], source: str, mic: bool = False) -> None:
        """Send one question to Pi as a run. The caller has checked that no run or change is in the way."""
        error = self.ensure_pi()
        if error:
            self.pill_send("status", state="error", text=error)
            if reply:
                reply.reply({"ok": False, "error": error})
            return
        self.run = Run(question=question, source=source, mic=mic)
        if reply is not None:
            self.run_waiters.append(reply)
        self.pill_send("clear")
        self.pill_send("ask", state="answer", text=question)
        self.pill_send("status", state="thinking")
        self.send_question(question)

    def send_question(self, question: str) -> None:
        """Send the question to Pi now, or hold it while the key press's screenshot is taken (up to PRESS_WAIT_S)."""
        if self.press_running():
            self.held_question = {"question": question, "until": time.monotonic() + PRESS_WAIT_S}
            return
        self._send_prompt(question)

    def _send_prompt(self, question: str) -> None:
        self.send_command({"type": "prompt", "message": self.prompt_for(question)}, self._on_prompt_response)

    def begin_conversation(self, rest: str, reply: Optional[Conn], source: str, note: str, mic: bool = False) -> None:
        """A new conversation, then (when there is one) its first question. `rest` is "" for the reset alone."""

        def started(error: Optional[str]) -> None:
            if error:
                self.fail_conversation(error, reply)
                return
            if not rest:
                self.show_new_conversation(mic)
                if reply is not None:
                    reply.reply({"ok": True, "question": "", "answer": NEW_CONVERSATION_NOTE, "tools": [], "aborted": False, "error": None})
                return
            self.begin_question(rest, reply, source, mic)
            # After the question's own clear: a clear wipes the island's steps.
            self.note(note)

        self.begin_new_session(started)

    def show_new_conversation(self, mic: bool) -> None:
        """The phrase alone: the island shows a short answer that says so (a step alone left it hidden after the
        clear). A spoken reset then listens for the first question, like a follow-up take."""
        self.pill_send("clear")
        self.pill_send("ask", state="answer", text=NEW_CONVERSATION_TITLE)
        self.pill_send("text", text=NEW_CONVERSATION_READY)
        self.pill_send("status", state="done")
        if mic:
            self.start_followup()

    def idle_expired(self, now: float) -> bool:
        """True when the conversation had an answer, and the last one ended more than the idle time ago.

        A resumed conversation counts from its first answer after the resume, not from the old one."""
        return (
            self.idle_new_s > 0
            and self.last_answer_end is not None
            and now - self.last_answer_end > self.idle_new_s
            and self.rpc is not None
            and self.rpc.alive()
        )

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
        self.held_question = None
        self.abort_deadline = None
        self.last_answer_end = time.monotonic()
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
        if run.mic and state == "done":
            self.start_followup()
        # A queued resume or terminal waits for this: the state read first (the session file is current then).
        self.refresh_state()

    def stop_run(self) -> bool:
        """Abort the running turn. False when nothing runs."""
        if self.run is None or self.rpc is None:
            return False
        if self.held_question is not None:
            # The question has not gone to Pi yet (it waits for the screenshot): there is nothing to abort.
            self.held_question = None
            self.finish_run(aborted=True, error=None)
            return True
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
        # The pill shows steps (what the agent does), not its thinking stream (WP3b).
        messages = [message for message in messages if message.get("kind") != "thinking"]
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
        run = self.run
        self._forget_rpc()
        if run is not None:
            self.finish_run(aborted=False, error=f"the agent process stopped (exit code {code}); details in {self.pi_log}")
        else:
            self.refresh_state()

    # -- pill clicks ---------------------------------------------------------

    def handle_pill_event(self, event: dict[str, Any]) -> None:
        name = event.get("event")
        if name == "stop":
            self.set_pause(False)
            self.stop_run()
            self.cancel_followup("the pill's stop")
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
        elif name == "pip":
            self.handle_pip_event(event)
        elif name == "ask_open":
            # The operator clicked the island and the field opened under it (the overlay says so).
            self.field_open = True
            self.start_press_shot("the ask field")

    # -- CLI -----------------------------------------------------------------

    def handle_control(self, request: dict[str, Any], conn: Conn) -> None:
        cmd = request.get("cmd")
        if cmd == "talk":
            self.handle_talk_command(request, conn)
        elif cmd == "cards":
            self.handle_cards(request, conn)
        elif cmd == "cards_get":
            conn.reply({"ok": True, "items": self.cards})
        elif cmd == "pip":
            self.handle_pip(request, conn)
        elif cmd == "ping":
            conn.reply({"ok": True, "pid": os.getpid()})
        elif cmd == "status":
            conn.reply(self.status())
        elif cmd == "screenshot":
            self.handle_screenshot(request, conn)
        elif cmd == "toggle":
            self.field_open = not self.field_open
            self.pill_send("ask", state="open" if self.field_open else "close")
            if self.field_open:
                self.start_press_shot("kde-agent toggle")
            conn.reply({"ok": True, "field": "open" if self.field_open else "closed"})
        elif cmd == "ask":
            text = request.get("text")
            self.start_ask(text if isinstance(text, str) else "", conn, source="cli")
        elif cmd == "stop":
            stopped = self.stop_run()
            if stopped:
                self.set_pause(False)
            # `follow_up` is True when a follow-up take was cancelled (it has no answer to stop).
            follow_up = self.cancel_followup("kde-agent stop")
            conn.reply({"ok": True, "stopped": stopped, "follow_up": follow_up})
        elif cmd == "new":
            self.handle_new(conn)
        elif cmd == "sessions":
            conn.reply(self.sessions_reply())
        elif cmd == "resume":
            self.handle_resume(request, conn)
        elif cmd == "terminal":
            self.handle_terminal(request, conn)
        elif cmd == "quit":
            self.begin_quit()
            conn.reply({"ok": True, "quitting": True})
        else:
            conn.reply({"ok": False, "error": f"unknown command: {cmd!r}"})

    # -- voice, speech, cards, picture-in-picture ----------------------------

    def handle_talk_command(self, request: dict[str, Any], conn: Conn) -> None:
        """`kde-agent talk` (the one shortcut): start a take, end the one running (a second press), or say why not.

        Idle: the take starts at once and the island says Listening. Recording: the take ends now and is
        kept (it is transcribed and asked). Answering: nothing new starts; the island says so.
        """
        if self.talk is not None:
            ended = self.talk.stop()
            conn.reply({"ok": True, "talk": "stopping" if ended else "already stopping"})
            return
        if self.run is not None:
            self.note(STILL_WORKING)
            conn.reply({"ok": False, "error": "the agent is still answering: wait, or run kde-agent stop"})
            return
        wav = request.get("wav")
        if wav is not None and not isinstance(wav, str):
            conn.reply({"ok": False, "error": "wav must be a path"})
            return
        if wav is None:
            problems = self.talk_check(self.env)
            if problems:
                message = "; ".join(problems)
                self.pill_send("status", state="error", text=message)
                conn.reply({"ok": False, "error": message})
                return
        elif not os.path.isfile(wav):
            conn.reply({"ok": False, "error": f"no such file: {wav}"})
            return
        try:
            session = self.talk_factory(self.env, wav, False)
            session.start(time.monotonic())
        except (OSError, ValueError) as err:
            self.pill_send("status", state="error", text=f"the talk did not start: {err}")
            conn.reply({"ok": False, "error": f"the talk did not start: {err}"})
            return
        self.talk = session
        self.talk_conn = conn
        self.talk_followup = False
        self.talk_mic = wav is None
        self.talk_deadline = time.monotonic() + TALK_WAIT_S
        self.talk_kill_deadline = None
        self.log(f"talk started, pid {session.pid}{' (wav ' + wav + ')' if wav else ''}")
        # The take is the question now: an open ask field would only refuse typing, so it closes.
        self.field_open = False
        self.pill_send("ask", state="close")
        self.pill_send("status", state="listening")
        if wav is None:
            self.start_press_shot("the talk key")

    def read_talk(self) -> None:
        """The talk engine's events: speech heard, the take's text (then the question goes to the agent), or an error."""
        session = self.talk
        if session is None:
            return
        for event in session.read_events():
            if self.talk is None:
                break
            self.handle_talk_event(event)
        if self.talk is not None and session.eof:
            self.end_talk(error="the voice input stopped unexpectedly; details in " + os.path.join(self.directory, TALK_LOG_NAME))

    def handle_talk_event(self, event: dict[str, Any]) -> None:
        name = event.get("event")
        if name == "speech":
            self.pill_send("status", state="hearing")
        elif name == "transcribing":
            self.pill_send("status", state="transcribing")
        elif name == "done":
            text = event.get("text") if isinstance(event.get("text"), str) else ""
            followup, mic = self.talk_followup, self.talk_mic
            self.finish_talk()
            if not text.strip() and followup:
                # Nothing heard after an answer: the take ends quietly, and no further take starts.
                self.log("follow-up take ended: nothing heard")
                self.pill_send("status", state="idle")
                return
            if not text.strip():
                self.pill_send("status", state="done", text="I did not hear a question.")
                conn, self.talk_conn = self.talk_conn, None
                if conn is not None:
                    conn.reply({"ok": False, "error": "no speech heard", "question": "", "answer": "", "tools": [], "aborted": False})
                return
            conn, self.talk_conn = self.talk_conn, None
            label = "follow-up take heard" if followup else "talk heard"
            self.log(f"{label} {len(text)} characters ({event.get('language') or 'language ?'})")
            self.start_ask(text, conn, source="voice", mic=mic)
        elif name == "error":
            self.end_talk(error=str(event.get("error") or "the voice input failed"))

    def finish_talk(self) -> None:
        session = self.talk
        self.talk = None
        self.talk_deadline = None
        self.talk_kill_deadline = None
        self.talk_followup = False
        self.talk_mic = False
        if session is not None:
            session.close()

    def start_followup(self) -> None:
        """After a microphone answer: listen again for a follow-up question, with no key press.

        Not started when it is off, a take or an answer is on, a conversation change waits, or the voice
        input reports a problem. Only the log says why: the island keeps the answer.
        """
        if not self.followup_enabled or self.quit_started or self.talk is not None or self.run is not None:
            return
        if self.deferred is not None:
            return
        problems = self.talk_check(self.env)
        if problems:
            self.log("follow-up take not started: " + "; ".join(problems))
            return
        try:
            session = self.talk_factory(self.env, None, True)
            session.start(time.monotonic())
        except (OSError, ValueError) as err:
            self.log(f"follow-up take not started: {err}")
            return
        self.talk = session
        self.talk_conn = None
        self.talk_followup = True
        self.talk_mic = True
        self.talk_deadline = time.monotonic() + TALK_WAIT_S
        self.talk_kill_deadline = None
        self.log(f"follow-up take started, pid {session.pid}")
        # Not "listening" over the answer: the island keeps the answer and shows a small line for the take.
        self.pill_send("status", state="listening", followup=True)
        self.start_press_shot("a follow-up take")

    def cancel_followup(self, reason: str) -> bool:
        """End a running follow-up take now, with no question. The island goes to its idle line.

        Returns False when no follow-up take runs (a microphone take is never cancelled here).
        """
        if self.talk is None or not self.talk_followup:
            return False
        session = self.talk
        session.kill()
        self.finish_talk()
        self.log(f"follow-up take cancelled: {reason}")
        self.pill_send("status", state="idle")
        return True

    def end_talk(self, error: str) -> None:
        """Stop the take with an error: the pill shows it, and the waiting `talk` command gets it."""
        self.finish_talk()
        self.log(f"talk failed: {error}")
        self.pill_send("status", state="error", text=error)
        conn, self.talk_conn = self.talk_conn, None
        if conn is not None:
            conn.reply({"ok": False, "error": error, "question": "", "answer": "", "tools": [], "aborted": False})

    def tick_talk(self, now: float) -> None:
        if self.talk is None:
            return
        if self.talk_kill_deadline is not None and now >= self.talk_kill_deadline:
            self.talk.kill()
            self.end_talk(error="the voice input did not finish")
        elif self.talk_deadline is not None and now >= self.talk_deadline:
            # Too long (a model that never loads, a microphone that stalls): end the take, then kill it.
            self.talk.stop()
            self.talk_deadline = None
            self.talk_kill_deadline = now + TALK_KILL_S

    def handle_cards(self, request: dict[str, Any], conn: Conn) -> None:
        if request.get("action") == "hide":
            self.cards = []
            self.pill_send("cards", state="hide")
            conn.reply({"ok": True, "count": 0})
            return
        try:
            cards = guide.validate_cards(request.get("items"))
        except guide.GuideError as err:
            conn.reply({"ok": False, "error": str(err)})
            return
        self.cards = cards
        self.pill_send("cards", state="show", items=guide.overlay_cards(cards))
        self.pill_send("step", text=f"Found {len(cards)} videos. Say the number of the one you want.")
        conn.reply({"ok": True, "count": len(cards)})

    def hide_cards(self) -> None:
        if self.cards:
            self.cards = []
            self.pill_send("cards", state="hide")

    def handle_pip_event(self, event: dict[str, Any]) -> None:
        """The player's report: "playing", or "error" with a text. A report about another stream is old: ignored."""
        state = event.get("state")
        if self.pip is None or state not in (PIP_STATE_PLAYING, PIP_STATE_ERROR):
            return
        url = event.get("url")
        if isinstance(url, str) and url and url != self.pip.get("url"):
            return
        if state == PIP_STATE_PLAYING:
            self.pip["status"] = PIP_STATE_PLAYING
            self.pip["error"] = ""
            self.log("picture-in-picture playing")
            return
        text = guide.clean_text(event.get("text"), PIP_EVENT_TEXT_CHARS) or PIP_NO_VIDEO_ERROR
        self.pip["status"] = PIP_STATE_ERROR
        self.pip["error"] = text
        self.log(f"picture-in-picture error: {text}")
        self.pill_send("step", text=f"Picture-in-picture did not play: {text}")

    def pip_size_request(self, request: dict[str, Any]) -> Optional[int]:
        """The width a `pip size` request asks for (clamped), or None when the request names no size."""
        step = request.get("step")
        if step in guide.PIP_STEP_WORDS:
            return guide.stepped_width(self.pip_width, step)
        width = request.get("width")
        if isinstance(width, int) and not isinstance(width, bool):
            return clamp_pip_width(width)
        return None

    def handle_pip(self, request: dict[str, Any], conn: Conn) -> None:
        action = request.get("action")
        if action == "play":
            url = guide.stream_url(request.get("url"))
            if not url:
                conn.reply({"ok": False, "error": "the picture-in-picture needs a stream URL (http or https, at most 4000 characters)"})
                return
            corner = request.get("corner") or (self.pip or {}).get("corner") or self.default_corner()
            if corner not in guide.CORNERS:
                conn.reply({"ok": False, "error": "a corner is one of tl, tr, bl, br"})
                return
            title = guide.clean_text(request.get("title"), guide.TITLE_CHARS)
            source_url = guide.web_url(request.get("source_url"))
            self.pip = {
                "url": url, "source_url": source_url, "title": title, "corner": corner, "paused": False,
                "status": PIP_STATE_STARTING, "error": "",
            }
            self.hide_cards()  # a choice is made: the strip goes
            self.pip_send("size", width=self.pip_width)
            self.pip_send("play", url=url, text=title, corner=corner)
            self.pill_send("step", text=("Opening picture-in-picture: " + title) if title else "Opening picture-in-picture")
        elif action in ("pause", "resume"):
            if self.pip is None:
                conn.reply({"ok": False, "error": "no picture-in-picture is playing"})
                return
            self.pip["paused"] = action == "pause"
            self.pip_send(action)
            self.pill_send("step", text="Picture-in-picture paused" if action == "pause" else "Picture-in-picture playing")
        elif action == "close":
            if self.pip is None:
                conn.reply({"ok": False, "error": "no picture-in-picture is playing"})
                return
            self.pip = None
            self.pip_send("close")
            self.pill_send("step", text="Picture-in-picture closed")
        elif action == "corner":
            corner = request.get("corner")
            if corner not in guide.CORNERS:
                conn.reply({"ok": False, "error": "a corner is one of tl, tr, bl, br"})
                return
            if self.pip is None:
                conn.reply({"ok": False, "error": "no picture-in-picture is playing"})
                return
            self.pip["corner"] = corner
            self.pip_send("corner", corner=corner)
            self.pill_send("step", text=f"Picture-in-picture moved to {corner}")
        elif action == "size":
            # The size is kept for the next video too, so it needs no video to be playing.
            width = self.pip_size_request(request)
            if width is None:
                conn.reply({"ok": False, "error": "pip size takes a width (854 to 1920), small, medium, large, bigger or smaller"})
                return
            self.pip_width = width
            self.pip_send("size", width=width)
            self.pill_send("step", text=f"Picture-in-picture size: {width} x {pip_height(width)}")
            conn.reply({"ok": True, "pip": self.pip_state(), "width": width, "height": pip_height(width)})
            return
        else:
            conn.reply({"ok": False, "error": "pip takes play, pause, resume, close, corner or size"})
            return
        conn.reply({"ok": True, "pip": self.pip_state()})

    def default_corner(self) -> str:
        value = (self.env.get(PIP_CORNER_ENV) or "").strip()
        return value if value in guide.CORNERS else "br"

    def pip_state(self) -> Optional[dict[str, Any]]:
        return dict(self.pip) if self.pip is not None else None

    # -- conversations (sessions) --------------------------------------------

    def sessions_dir(self) -> str:
        return pi_command.session_dir(self.paths.agent_home)

    def scan_sessions(self) -> list[conversations.Session]:
        return conversations.scan(self.sessions_dir(), self.session_cache)

    def arm_control_deadline(self) -> None:
        self.control_deadline = time.monotonic() + CONTROL_WAIT_S

    def change_waits(self) -> bool:
        """A switch or terminal hand-over must wait: an answer runs, Pi is busy with a session, or a change is queued."""
        return self.run is not None or self.session_busy or self.state_waiting or self.deferred is not None

    def sessions_reply(self) -> dict[str, Any]:
        rows = self.scan_sessions()[: conversations.LIST_MAX]
        return {
            "ok": True,
            "current": self.session_file,
            "sessions": [conversations.as_json(session, self.session_file) for session in rows],
        }

    def open_elsewhere(self, path: str) -> Optional[str]:
        """An error text when another Pi process (a terminal) has this conversation open, else None."""
        pid = conversations.open_in_process(path)
        if pid is None:
            return None
        return (
            f"that conversation is open in another Pi (process {pid}, most likely a terminal). "
            "Close that window first, then ask again."
        )

    def fail_conversation(self, text: str, conn: Optional[Conn]) -> None:
        self.pill_send("status", state="error", text=text)
        if conn is not None:
            conn.reply({"ok": False, "error": text})

    def refresh_state(self) -> None:
        """Read Pi's session file and name (get_state). Queued changes follow once the answer is in."""
        if self.rpc is None or not self.rpc.alive():
            self.state_waiting = False
            self.maybe_apply_deferred()
            return
        self.state_waiting = True
        self.arm_control_deadline()
        epoch = self.session_epoch

        def done(response: dict[str, Any]) -> None:
            self.state_waiting = False
            if response.get("success") is True and epoch == self.session_epoch:
                data = response.get("data") if isinstance(response.get("data"), dict) else {}
                file = data.get("sessionFile")
                name = data.get("sessionName")
                self.session_file = file if isinstance(file, str) and file else None
                self.session_name = name if isinstance(name, str) and name else None
            self.maybe_apply_deferred()

        self.send_command({"type": "get_state"}, done)

    def maybe_apply_deferred(self) -> None:
        """Run the queued change, once no answer runs and Pi is not busy with a session."""
        job = self.deferred
        if job is None or self.run is not None or self.session_busy or self.state_waiting:
            return
        self.deferred = None
        if self.quit_started:
            return
        if job["op"] == "resume":
            self.switch_to(job["session"], None)
        else:
            self.hand_over(job["path"] or self.session_file, None)

    def begin_new_session(self, then: Callable[[Optional[str]], None]) -> None:
        """Start a new conversation in Pi. `then` gets None when it started, else the error text."""
        error = self.ensure_pi()
        if error:
            then(error)
            return
        self.session_busy = True
        self.arm_control_deadline()

        def done(response: dict[str, Any]) -> None:
            self.session_busy = False
            data = response.get("data") if isinstance(response.get("data"), dict) else {}
            if response.get("success") is True and data.get("cancelled") is not True:
                self.session_epoch += 1
                self.session_file = None
                self.session_name = None
                self.last_answer_end = None
                self.log("conversation: new")
                self.refresh_state()
                then(None)
            else:
                then(str(response.get("error") or "") or "the new conversation was cancelled")
            self.maybe_apply_deferred()

        self.send_command({"type": "new_session"}, done)

    def handle_new(self, conn: Conn) -> None:
        if self.run is not None:
            conn.reply({"ok": False, "error": "the agent is still answering: run kde-agent stop first"})
            return
        if self.session_busy or self.deferred is not None:
            conn.reply({"ok": False, "error": CHANGING_NOTE})
            return
        self.cancel_followup("kde-agent new")

        def done(error: Optional[str]) -> None:
            if error:
                conn.reply({"ok": False, "error": error})
                return
            self.pill_send("clear")
            conn.reply({"ok": True, "cancelled": False})

        self.begin_new_session(done)

    def switch_to(self, target: conversations.Session, conn: Optional[Conn]) -> None:
        """Open an earlier conversation in Pi (switch_session)."""
        busy = self.open_elsewhere(target.path)
        if busy is not None:
            self.fail_conversation(busy, conn)
            return
        error = self.ensure_pi()
        if error:
            self.fail_conversation(error, conn)
            return
        self.session_busy = True
        self.arm_control_deadline()

        def done(response: dict[str, Any]) -> None:
            self.session_busy = False
            data = response.get("data") if isinstance(response.get("data"), dict) else {}
            if response.get("success") is True and data.get("cancelled") is not True:
                self.session_epoch += 1
                self.session_file = target.path
                self.session_name = target.name
                self.last_answer_end = None  # the pause rule counts from the next answer in it
                self.log(f"conversation: switched to {target.short}")
                self.note(f"Back in the conversation: {target.name}")
                if conn is not None:
                    conn.reply({"ok": True, "switched": True, "session": conversations.as_json(target, self.session_file)})
            else:
                text = str(response.get("error") or "") or "the conversation did not open"
                self.fail_conversation(text, conn)
            self.maybe_apply_deferred()

        self.send_command({"type": "switch_session", "sessionPath": target.path}, done)

    def handle_resume(self, request: dict[str, Any], conn: Conn) -> None:
        query = request.get("query")
        if not isinstance(query, str) or not query.strip():
            conn.reply({"ok": False, "error": "say which conversation: an id from kde-agent sessions, or some words of its name"})
            return
        found = conversations.match(self.scan_sessions(), query)
        if found.session is None:
            conn.reply({"ok": False, "error": found.error, "candidates": [conversations.as_json(s, self.session_file) for s in found.candidates]})
            return
        target = found.session
        if conversations.same_file(target.path, self.session_file):
            conn.reply({"ok": True, "switched": False, "session": conversations.as_json(target, self.session_file), "note": "already in this conversation"})
            return
        self.cancel_followup("the conversation changes")
        if self.change_waits():
            self.deferred = {"op": "resume", "session": target}
            conn.reply({"ok": True, "switched": False, "deferred": True, "session": conversations.as_json(target, self.session_file), "note": "the conversation changes when this answer ends"})
            return
        self.switch_to(target, conn)

    def handle_terminal(self, request: dict[str, Any], conn: Conn) -> None:
        query = request.get("query")
        if query is not None and not isinstance(query, str):
            conn.reply({"ok": False, "error": "query must be an id or some words of a name"})
            return
        path: Optional[str] = None
        if query and query.strip():
            found = conversations.match(self.scan_sessions(), query)
            if found.session is None:
                conn.reply({"ok": False, "error": found.error, "candidates": [conversations.as_json(s, self.session_file) for s in found.candidates]})
                return
            path = found.session.path
        self.cancel_followup("the conversation changes")
        if self.change_waits():
            # No query: the current conversation, read when the answer has settled (path None). One change waits
            # at a time: the last request wins.
            self.deferred = {"op": "terminal", "path": path}
            conn.reply({"ok": True, "terminal": False, "deferred": True, "note": "it opens in the terminal when this answer ends"})
            return
        self.hand_over(path or self.session_file, conn)

    def hand_over(self, path: Optional[str], conn: Optional[Conn]) -> None:
        """Open one conversation in the operator's terminal Pi. Pi must not write it here any more: the
        daemon starts a new conversation first when the file is the one it has open."""
        if not path or not os.path.isfile(path):
            self.fail_conversation("there is no conversation to continue yet: ask a question first", conn)
            return
        busy = self.open_elsewhere(path)
        if busy is not None:
            self.fail_conversation(busy, conn)
            return
        target = conversations.read_session(path)
        label = target.name if target is not None else os.path.basename(path)
        leaving = self.session_file is not None and conversations.same_file(path, self.session_file)

        def launch(error: Optional[str]) -> None:
            if error:
                self.fail_conversation(f"the conversation could not be left: {error}", conn)
                return
            try:
                argv = conversations.terminal_argv(self.env, path, self.paths.agent_home)
                with open(os.path.join(self.directory, TERMINAL_LOG_NAME), "ab") as log:
                    self.launched.append(subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, close_fds=True, env=self.env))
            except OSError as err:
                self.fail_conversation(f"the terminal did not open: {err}", conn)
                return
            self.log(f"conversation: opened {label} in a terminal")
            self.note(f"Opening in the terminal: {label}")
            if conn is not None:
                conn.reply({"ok": True, "terminal": True, "name": label, "path": path})

        if leaving and self.rpc is not None and self.rpc.alive():
            self.begin_new_session(launch)
        else:
            launch(None)

    def status(self) -> dict[str, Any]:
        running = self.rpc is not None and self.rpc.alive()
        age = self.press_age()
        press_status = {"age_s": round(age, 1), "mode": self.press_shot["mode"]} if age is not None and self.press_shot is not None else None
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
            "talk": self.talk is not None,
            "follow_up": self.talk_followup,
            "cards": [{key: card[key] for key in ("n", "title", "channel", "duration")} for card in self.cards],
            "pip": self.pip_state(),
            "pip_width": self.pip_width,
            "memory": self.memory_file,
            "dry_run": self.dry_run,
            "session": {"file": self.session_file, "name": self.session_name},
            "deferred": self.deferred["op"] if self.deferred is not None else None,
            "press_shot": press_status,
            "shot_running": self.grab is not None,
        }

    def begin_quit(self) -> None:
        """Stop the run, close Pi's input (it shuts down), and end the loop when Pi has gone."""
        if self.quit_started:
            return
        if self.run is not None:
            self.stop_run()  # the abort goes out first: once quit has started, Pi's input takes nothing more
        self.cancel_followup("quit")
        self.quit_started = True
        self.quit_requested = True
        if self.rpc is not None:
            self.rpc.close()
            self.quit_deadline = time.monotonic() + QUIT_WAIT_S

    # -- screenshots (screen.py) ----------------------------------------------

    def start_press_shot(self, reason: str) -> None:
        """The monitor's picture at a key press (or an open field, a toggle, a follow-up take), kept in memory.

        It is grabbed in a thread now and is not sent to the model. The model asks for it (the screenshot tool),
        and the first ask takes it. One grab at a time: while one runs, nothing new starts. KDE_AGENT_PRESS_SHOT=off
        turns it off.
        """
        if not self.press_shots_on or self.grab is not None or self.quit_started:
            return
        self.grab = GrabJob("press", lambda: self.grabber("monitor"), self.wake, "monitor").start()
        self.log(f"screenshot started ({reason})")

    def handle_screenshot(self, request: dict[str, Any], conn: Conn) -> None:
        """The model's screenshot tool. The held press picture when there is one (it is then discarded), else a new
        picture of the mode asked (window by default). The reply comes when the picture is ready."""
        mode = request.get("mode") or "window"
        if mode not in screen.MODES:
            conn.reply({"ok": False, "error": "mode is window or monitor"})
            return
        if self.quit_started:
            conn.reply({"ok": False, "error": "the daemon is stopping"})
            return
        self.shot_queue.append((conn, mode))
        self.pump_shots(time.monotonic())

    def press_age(self, now: Optional[float] = None) -> Optional[float]:
        """The age of the press picture in memory, or None when none is held (none, or older than PRESS_FRESH_S)."""
        shot = self.press_shot
        if shot is None:
            return None
        age = (time.monotonic() if now is None else now) - shot["mono"]
        return age if 0 <= age < PRESS_FRESH_S else None

    def press_running(self) -> bool:
        return self.grab is not None and self.grab.kind == "press"

    def pump_shots(self, now: float) -> None:
        """Move the screenshot work on: a finished grab is handled, a stuck one is dropped, a press picture that is too
        old is forgotten, and the next model request is served (from the press picture, or by a new grab)."""
        job = self.grab
        if job is not None and job.finished.is_set():
            self.grab = None
            self.finish_grab(job)
        elif job is not None and now >= job.kill_at:
            self.grab = None
            self.log(f"screenshot ({job.kind}) did not finish in {int(SHOT_KILL_S)} s: dropped")
            if job.conn is not None:
                job.conn.reply({"ok": False, "error": f"the screenshot did not finish in {int(SHOT_KILL_S)} s"})
            if job.kind == "press":
                self.release_question(now)
        if self.press_shot is not None and self.press_age(now) is None:
            self.press_shot = None
            self.log(f"press screenshot dropped: older than {int(PRESS_FRESH_S)} s")
        while self.grab is None and self.shot_queue:
            conn, mode = self.shot_queue.pop(0)
            press = self.press_shot
            if press is not None:
                # The first fetch takes the press picture: it is not kept after this.
                self.press_shot = None
                meta = {"source": "press", "age_s": round(now - press["mono"], 1), "mode": press["mode"]}
                job = GrabJob("send", lambda grab=press["grab"]: screen.encode(grab), self.wake, press["mode"], conn, meta)
            else:
                meta = {"source": "new", "age_s": 0.0, "mode": mode}
                job = GrabJob("new", lambda mode=mode: screen.encode(self.grabber(mode)), self.wake, mode, conn, meta)
            self.grab = job.start()

    def finish_grab(self, job: GrabJob) -> None:
        """A grab has ended: the press picture is kept (or the failure logged); a model request gets its reply."""
        elapsed = round((time.monotonic() - job.mono) * 1000)
        if job.kind == "press":
            if job.error is not None:
                self.log(f"screenshot failed: {job.error}")
            else:
                grab = job.result
                self.press_shot = {"grab": grab, "mode": job.mode, "wall": job.wall, "mono": job.mono}
                why = f"; KWin did not work: {grab.kwin_error}" if grab.kwin_error else ""
                self.log(f"screenshot kept in memory: {job.mode} {grab.width}x{grab.height} via {grab.source}, {elapsed} ms{why}")
            self.release_question(time.monotonic())
            return
        if job.conn is None:
            return
        if job.error is not None:
            self.log(f"screenshot failed: {job.error}")
            job.conn.reply({"ok": False, "error": job.error})
            return
        picture = job.result
        self.log(f"screenshot sent: {job.mode} {picture.width}x{picture.height}, {elapsed} ms ({job.kind})")
        data = base64.b64encode(picture.jpeg).decode("ascii")
        job.conn.reply({"ok": True, **job.meta, "mime": "image/jpeg", "data": data, "width": picture.width, "height": picture.height})

    def wake(self) -> None:
        """Wake the select loop (a grab has ended). Called from the grab's thread."""
        fd = self.wake_w
        if fd is None:
            return
        try:
            os.write(fd, b"x")
        except OSError:
            pass

    def drain_wake(self) -> None:
        try:
            while os.read(self.wake_r, 512):
                pass
        except OSError:
            pass

    def release_question(self, now: float) -> None:
        """Send a held question once its press picture has ended, or its wait has run out (without the Screen line)."""
        held = self.held_question
        if held is None:
            return
        if self.press_running() and now < held["until"]:
            return
        self.held_question = None
        if self.run is not None and self.rpc is not None:
            self._send_prompt(held["question"])

    def abandon_shots(self) -> None:
        """Shutdown: a grab still running is left to its thread (nothing is sent for it), the waiting requests are
        answered, the press picture is freed."""
        job, self.grab = self.grab, None
        if job is not None and job.conn is not None:
            job.conn.reply({"ok": False, "error": "the daemon is stopping"})
        queue, self.shot_queue = self.shot_queue, []
        for conn, _mode in queue:
            conn.reply({"ok": False, "error": "the daemon is stopping"})
        self.press_shot = None
        fds = (self.wake_r, self.wake_w)
        self.wake_w = None
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass

    # -- timers --------------------------------------------------------------

    def tick(self, now: float) -> None:
        if self.abort_deadline is not None and now >= self.abort_deadline and self.run is not None:
            # Pi did not settle after the abort: finish the run here and restart the child next time.
            self.log("abort did not settle; the agent process is restarted on the next question")
            self.finish_run(aborted=True, error=None)
            self._forget_rpc()
        if self.control_deadline is not None and now >= self.control_deadline:
            self.control_deadline = None
            if self.session_busy or self.state_waiting:
                self.log("pi did not answer a conversation command; the agent process is restarted")
                self.session_busy = False
                self.state_waiting = False
                self._forget_rpc()
        self.maybe_apply_deferred()
        self.launched = [proc for proc in self.launched if proc.poll() is None]
        self.tick_talk(now)
        self.pump_shots(now)
        self.release_question(now)

    # -- the loop ------------------------------------------------------------

    def loop_once(self, timeout: float) -> bool:
        """One pass of the select loop. False when the daemon should stop."""
        assert self.listener is not None
        if self.quit_requested:
            self.begin_quit()
        readable = [self.listener, self.pill.events_sock, self.wake_r]
        writable: list[int] = []
        if self.rpc is not None:
            readable.append(self.rpc.stdout_fd)
            if self.rpc.wants_write():
                writable.append(self.rpc.stdin_fd)
        talk_fd = self.talk.fd if self.talk is not None else None
        if talk_fd is not None:
            readable.append(talk_fd)
        try:
            r, w, _ = select.select(readable, writable, [], timeout)
        except InterruptedError:
            r, w = [], []
        if self.listener in r:
            self.guarded(self.accept_control)
        if self.pill.events_sock in r:
            for event in self.pill.read_events():
                self.guarded(self.handle_pill_event, event)
        if talk_fd is not None and talk_fd in r:
            self.guarded(self.read_talk)
        if self.wake_r in r:
            self.drain_wake()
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
            if self.talk is not None:
                self.talk.kill()
                self.finish_talk()
            self.abandon_shots()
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
    # A dry run never starts the overlay: nothing may appear on the desktop from a test run.
    transport = PillTransport(
        directory,
        runtime=runtime,
        autostart=env.get(OVERLAY_ENV) != "off" and env.get(DRY_RUN_ENV) != "1",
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
