"""Voice input for the KDE agent: one spoken question, recorded and transcribed locally.

`kde-agent talk` asks the daemon to start one talk session. The daemon runs voice/talk_engine.mjs
(Node), which records from the default microphone until the speech pauses (Silero VAD), then
transcribes the take with Pi Voice's model. The engine prints JSON events; the daemon reads them in
its select loop and sends the text to the agent as a question. A second `kde-agent talk` sends
SIGUSR1: the take ends at once and is transcribed.

The engine is Pi Voice's (the same transcribe-cpp build, the catalog model named in
~/.pi/agent/pi-voice.json, the Silero VAD and the language detector of the package). Nothing of
Pi Voice runs: only its files are read. The paths and the catalog come from the installed package.

Environment (defaults in this file):
  GAME_CONTROL_NPM_ROOT       the node_modules folder of the Pi packages (default <agent dir>/npm/node_modules)
  GAME_CONTROL_STT_MODEL      the transcription model (default: the path in pi-voice.json)
  GAME_CONTROL_STT_VAD        the Silero model (default: pi-voice's models folder)
  GAME_CONTROL_STT_THREADS    CPU threads of the transcription (4)
  GAME_CONTROL_NODE           the node binary (default: node on PATH)
  GAME_CONTROL_TALK_SILENCE_MS, GAME_CONTROL_TALK_NO_SPEECH_MS, GAME_CONTROL_TALK_MAX_MS
  GAME_CONTROL_FOLLOWUP       the follow-up take after a voice answer: on (default), or off, 0, false, no
  GAME_CONTROL_FOLLOWUP_MS    the no-speech window of a follow-up take (6000)
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
from dataclasses import dataclass
from typing import Any, Callable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(HERE, "voice", "talk_engine.mjs")
PI_VOICE_PACKAGE = os.path.join("@earendil-works", "pi-voice")
VAD_NAME = "silero-vad-v6.2-F32.gguf"
SETTINGS_NAME = "pi-voice.json"
DEFAULT_LANGUAGE = "auto"
SILENCE_MS = 1000
NO_SPEECH_MS = 8000
# A follow-up take listens for less: the operator may have nothing more to ask.
FOLLOWUP_MS = 6000
FOLLOWUP_OFF = ("off", "0", "false", "no")
MAX_MS = 30000
THREADS = 4
MAX_LINE = 64_000
END_WAIT_S = 90.0


@dataclass
class SttSettings:
    npm_root: str
    model: str
    vad: str
    langid: str
    languages: list[str]
    language: str
    native_detect: bool


def config_dir(env: dict[str, str]) -> str:
    """Pi's config dir as the given environment sees it (PI_CODING_AGENT_DIR, else ~/.pi/agent)."""
    return env.get("PI_CODING_AGENT_DIR", "").strip() or os.path.join(os.path.expanduser("~"), ".pi", "agent")


def npm_root(env: dict[str, str]) -> str:
    return env.get("GAME_CONTROL_NPM_ROOT", "").strip() or os.path.join(config_dir(env), "npm", "node_modules")


def read_pi_voice_settings(agent: str) -> dict[str, Any]:
    """Pi Voice's settings file (read only). A missing or broken file gives {}."""
    try:
        with open(os.path.join(agent, SETTINGS_NAME), encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def pi_voice_catalog(root: str) -> dict[str, Any]:
    try:
        with open(os.path.join(root, PI_VOICE_PACKAGE, "catalog", "catalog.json"), encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def hub_snapshot(repository: str, revision: str, filename: str, env: dict[str, str]) -> str:
    """The file of a Hugging Face model in the local hub cache (the layout huggingface_hub writes)."""
    cache = env.get("HF_HUB_CACHE", "").strip() or os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub")
    folder = "models--" + repository.replace("/", "--")
    return os.path.join(cache, folder, "snapshots", revision, filename)


def stt_settings(env: dict[str, str]) -> SttSettings:
    """The engine's inputs, from Pi Voice's settings and catalog. Overrides come from the environment."""
    root = npm_root(env)
    settings = read_pi_voice_settings(config_dir(env))
    catalog = pi_voice_catalog(root)
    model_id = str((settings.get("model") or {}).get("id") or "cohere-transcribe-2.0-nano")
    entry = next((m for m in catalog.get("models", []) if isinstance(m, dict) and m.get("id") == model_id), {})
    model_path = env.get("GAME_CONTROL_STT_MODEL", "").strip() or str((settings.get("model") or {}).get("path") or "")
    if not model_path and entry:
        model_path = hub_snapshot(entry["repository"], entry["revision"], entry["filename"], env)
    detector = catalog.get("languageDetector") if isinstance(catalog.get("languageDetector"), dict) else {}
    langid = hub_snapshot(detector["repository"], detector["revision"], detector["filename"], env) if detector else ""
    preferred = settings.get("preferredLanguages")
    languages = [str(code) for code in preferred if isinstance(code, str)] if isinstance(preferred, list) else []
    return SttSettings(
        npm_root=root,
        model=model_path,
        vad=env.get("GAME_CONTROL_STT_VAD", "").strip() or os.path.join(root, PI_VOICE_PACKAGE, "models", VAD_NAME),
        langid=langid,
        languages=languages or ["en"],
        language=str(settings.get("transcriptionLanguage") or DEFAULT_LANGUAGE),
        native_detect=bool(entry.get("capabilities", {}).get("languageDetection")) if entry else False,
    )


def missing_stt_files(settings: SttSettings) -> list[str]:
    """What the engine needs and does not find (the transcription model and the VAD model)."""
    problems = []
    if not settings.model or not os.path.exists(settings.model):
        problems.append(f"the transcription model is not found: {settings.model or '(no path in pi-voice.json)'}")
    if not os.path.exists(settings.vad):
        problems.append(f"the voice-activity model is not found: {settings.vad}")
    if not os.path.isdir(os.path.join(settings.npm_root, "transcribe-cpp")):
        problems.append(f"transcribe-cpp is not installed under {settings.npm_root}")
    if not os.path.exists(ENGINE):
        problems.append(f"the talk engine is missing: {ENGINE}")
    return problems


def node_binary(env: dict[str, str]) -> str:
    return env.get("GAME_CONTROL_NODE", "").strip() or shutil.which("node") or "node"


def followup_on(env: dict[str, str]) -> bool:
    """Whether a voice answer is followed by a follow-up take (GAME_CONTROL_FOLLOWUP; on by default)."""
    return env.get("GAME_CONTROL_FOLLOWUP", "").strip().lower() not in FOLLOWUP_OFF


def talk_argv(env: dict[str, str], wav: Optional[str] = None, followup: bool = False) -> list[str]:
    """The engine's command line. `wav` replaces the microphone (tests and checks). A follow-up take
    gets the shorter no-speech window (GAME_CONTROL_FOLLOWUP_MS)."""
    settings = stt_settings(env)
    if followup:
        no_speech = env.get("GAME_CONTROL_FOLLOWUP_MS", "").strip() or str(FOLLOWUP_MS)
    else:
        no_speech = env.get("GAME_CONTROL_TALK_NO_SPEECH_MS", "").strip() or str(NO_SPEECH_MS)
    argv = [
        node_binary(env), ENGINE,
        "--npm-root", settings.npm_root,
        "--model", settings.model,
        "--vad", settings.vad,
        "--languages", ",".join(settings.languages),
        "--language", settings.language,
        "--threads", env.get("GAME_CONTROL_STT_THREADS", "").strip() or str(THREADS),
        "--silence-ms", env.get("GAME_CONTROL_TALK_SILENCE_MS", "").strip() or str(SILENCE_MS),
        "--no-speech-ms", no_speech,
        "--max-ms", env.get("GAME_CONTROL_TALK_MAX_MS", "").strip() or str(MAX_MS),
    ]
    if settings.langid and os.path.exists(settings.langid):
        argv += ["--langid", settings.langid]
    if settings.native_detect:
        argv.append("--native-detect")
    if wav:
        argv += ["--wav", wav]
    return argv


Popen = Callable[..., Any]


class TalkSession:
    """One engine process. Its events come through `read_events`, without blocking the daemon loop."""

    def __init__(self, argv: list[str], env: dict[str, str], stderr_path: str, popen: Popen = subprocess.Popen) -> None:
        self.argv = argv
        self.env = env
        self.stderr_path = stderr_path
        self.popen = popen
        self.proc: Any = None
        self.buffer = b""
        self.eof = False
        self.ended = False
        self.stop_sent = False
        # The engine's first event means its signal handler is in place. A stop before that is sent with the event.
        self.ready = False
        self.started_at = 0.0

    def start(self, now: float) -> None:
        fd = os.open(self.stderr_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            self.proc = self.popen(
                self.argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=fd,
                env=self.env,
                close_fds=True,
                start_new_session=True,
            )
        finally:
            os.close(fd)
        os.set_blocking(self.proc.stdout.fileno(), False)
        self.started_at = now

    @property
    def fd(self) -> Optional[int]:
        if self.proc is None or self.proc.stdout is None or self.eof:
            return None
        return self.proc.stdout.fileno()

    @property
    def pid(self) -> Optional[int]:
        return self.proc.pid if self.proc is not None else None

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def read_events(self) -> list[dict]:
        """The complete JSON events received now. Anything that is not an object is skipped."""
        if self.proc is None or self.proc.stdout is None:
            return []
        while not self.eof:
            try:
                chunk = os.read(self.proc.stdout.fileno(), 65536)
            except BlockingIOError:
                break
            except OSError:
                chunk = b""
            if not chunk:
                self.eof = True
                break
            self.buffer += chunk
            if len(self.buffer) > MAX_LINE:
                self.buffer = b""
        events: list[dict] = []
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            try:
                value = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(value, dict):
                events.append(value)
        if events and not self.ready:
            self.ready = True
            if self.stop_sent:
                self._signal()
        return events

    def stop(self) -> bool:
        """End the take now (SIGUSR1): the engine transcribes what it has. False when it is not running.

        A press before the engine's first event is held and sent with that event: a signal that comes
        earlier would reach a process without the handler (the default action ends it).
        """
        if not self.running() or self.stop_sent:
            return False
        self.stop_sent = True
        if not self.ready:
            return True
        return self._signal()

    def _signal(self) -> bool:
        try:
            os.kill(self.proc.pid, signal.SIGUSR1)
        except OSError:
            return False
        return True

    def kill(self) -> None:
        if self.proc is None:
            return
        try:
            self.proc.kill()
        except OSError:
            pass

    def close(self, timeout: float = 1.0) -> None:
        """Release the pipe and reap the engine (it exits after its last event; killed if it lingers)."""
        if self.proc is None:
            return
        try:
            if self.proc.stdout is not None:
                self.proc.stdout.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
