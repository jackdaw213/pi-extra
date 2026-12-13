"""A stand-in for voice/talk_engine.mjs, for the daemon's tests. It prints the engine's JSON events.

FAKE_TALK_MODE (set by the test):
  "text"    a take that ends at once with FAKE_TALK_TEXT (default "2+2")
  "silent"  a take with no speech: done with an empty text
  "error"   the engine fails: an error event
  "hang"    the take runs until SIGUSR1 (the second `kde-agent talk`), then it is done with FAKE_TALK_TEXT
  "wait"    no speech: the take runs until SIGUSR1, then it is done with FAKE_TALK_TEXT (empty: nothing heard)

Every call appends its argv to FAKE_TALK_LOG (one JSON line). It never opens a microphone or a model.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time

stop = {"requested": False}


def out(record: dict) -> None:
    sys.stdout.write(json.dumps(record) + "\n")
    sys.stdout.flush()


def on_usr1(_signum, _frame) -> None:
    stop["requested"] = True


def main() -> int:
    log = os.environ.get("FAKE_TALK_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(sys.argv[1:]) + "\n")
    signal.signal(signal.SIGUSR1, on_usr1)
    mode = os.environ.get("FAKE_TALK_MODE", "text")
    text = os.environ.get("FAKE_TALK_TEXT", "2+2")
    out({"event": "loading"})
    out({"event": "listening"})
    if mode == "error":
        out({"event": "error", "error": "the microphone is busy"})
        return 1
    if mode == "silent":
        out({"event": "done", "text": "", "language": "", "seconds": 8.0, "end": "no-speech"})
        return 0
    if mode == "wait":
        deadline = time.monotonic() + 20
        while not stop["requested"] and time.monotonic() < deadline:
            time.sleep(0.02)
        if text:
            out({"event": "transcribing"})
        out({"event": "done", "text": text, "language": "en" if text else "", "seconds": 6.0, "end": "stopped"})
        return 0
    if mode == "hang":
        out({"event": "speech"})  # the handler is installed: a test may press again from here on
        deadline = time.monotonic() + 20
        while not stop["requested"] and time.monotonic() < deadline:
            time.sleep(0.02)
        out({"event": "transcribing"})
        out({"event": "done", "text": text, "language": "en", "seconds": 3.0, "end": "stopped"})
        return 0
    out({"event": "speech"})
    out({"event": "transcribing"})
    out({"event": "done", "text": text, "language": "en", "seconds": 1.5, "end": "speech-end"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
