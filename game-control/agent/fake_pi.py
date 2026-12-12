#!/usr/bin/env python3
"""A stand-in for `pi-bolt --mode rpc`, for the daemon's tests. It speaks the RPC records of docs/rpc.md.

The question picks the scenario (the text of the `prompt` message, after "Operator says: " when the
daemon put the operator's memory in front of it):

  "2+2"       text "4"
  "bash"      one bash tool call, then text
  "desktop"   one desktop_script call with a log line, then text
  "thinking"  a thinking delta, then text
  "error"     the assistant message ends with an error
  "ui"        an extension dialog first (the daemon must answer it), then text
  "slow"      text, then it waits for `abort` (the run ends aborted)

Every command it reads is appended to FAKE_PI_LOG (one JSON line), so a test can check what the
daemon sent. It never reads the desktop, the model or the network.
"""

from __future__ import annotations

import json
import os
import sys


def out(record: dict) -> None:
    sys.stdout.write(json.dumps(record) + "\n")
    sys.stdout.flush()


def log(record: dict) -> None:
    path = os.environ.get("FAKE_PI_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")


def text_message(text: str) -> dict:
    return {"role": "assistant", "content": [{"type": "text", "text": text}], "stopReason": "stop"}


def delta(kind: str, text: str) -> None:
    out({"type": "message_update", "assistantMessageEvent": {"type": kind, "contentIndex": 0, "delta": text}})


def finish(text: str) -> None:
    delta("text_delta", text)
    message = text_message(text)
    out({"type": "message_end", "message": message})
    out({"type": "turn_end", "message": message, "toolResults": []})
    out({"type": "agent_end", "messages": [message], "willRetry": False})
    out({"type": "agent_settled", "aborted": False})


def run(question: str, lines) -> None:
    out({"type": "agent_start"})
    out({"type": "turn_start"})
    if question == "2+2":
        finish("4")
    elif question == "bash":
        out({"type": "tool_execution_start", "toolCallId": "t1", "toolName": "bash", "args": {"command": "ls /tmp/x\nls -la"}})
        out({"type": "tool_execution_end", "toolCallId": "t1", "toolName": "bash", "result": {"content": [{"type": "text", "text": "3 files"}]}, "isError": False})
        finish("There are 3 files.")
    elif question == "kde-fail":
        # A kde-agent call that fails. The end event carries no args (as the real event may not):
        # the daemon must still label the step from the start event.
        out({"type": "tool_execution_start", "toolCallId": "k1", "toolName": "bash", "args": {"command": "kde-agent pip choose 9"}})
        out({"type": "tool_execution_end", "toolCallId": "k1", "toolName": "bash", "result": {"content": [{"type": "text", "text": "kde-agent: no card 9 (the pill shows 5)"}]}, "isError": True})
        finish("Card nine is not there.")
    elif question == "desktop":
        out({"type": "tool_execution_start", "toolCallId": "t2", "toolName": "desktop_script", "args": {"windows": ["KCalc"], "code": "x"}})
        result = "ok (12 ms)\nvalue: 1\nlogs:\nstep one\nstep two"
        out({"type": "tool_execution_end", "toolCallId": "t2", "toolName": "desktop_script", "result": {"content": [{"type": "text", "text": result}]}, "isError": False})
        finish("The display shows 4.")
    elif question == "thinking":
        delta("thinking_delta", "hmm, simple sum")
        finish("4")
    elif question == "error":
        message = {"role": "assistant", "content": [], "stopReason": "error", "errorMessage": "boom from the model"}
        out({"type": "agent_end", "messages": [message], "willRetry": False})
        out({"type": "agent_settled", "aborted": False})
    elif question == "ui":
        out({"type": "extension_ui_request", "id": "ui-1", "method": "confirm", "title": "Sure?", "message": "x"})
        for line in lines:  # wait for the daemon's answer to the dialog
            if line.get("type") == "extension_ui_response" and line.get("id") == "ui-1":
                break
        finish("after the dialog")
    elif question == "slow":
        delta("text_delta", "working on it ")
        for line in lines:  # until abort
            if line.get("type") == "abort":
                out({"type": "response", "id": line.get("id"), "command": "abort", "success": True})
                out({"type": "agent_end", "messages": [], "willRetry": False})
                out({"type": "agent_settled", "aborted": True})
                return
        return
    else:
        finish(f"you asked: {question}")


def main() -> int:
    # `lines` is what the run may still read: the test scenarios read it in place.
    pending: list[dict] = []
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            command = json.loads(raw)
        except ValueError:
            continue
        log(command)
        kind = command.get("type")
        if kind == "prompt":
            out({"id": command.get("id"), "type": "response", "command": "prompt", "success": True, "data": {"disposition": "started"}})
            # The daemon puts the operator's memory in front of the question ("Operator says: ...").
            message = str(command.get("message", ""))
            run(message.rsplit("Operator says: ", 1)[-1], iter_lines(pending))
        elif kind == "abort":
            out({"id": command.get("id"), "type": "response", "command": "abort", "success": True})
        elif kind == "new_session":
            out({"id": command.get("id"), "type": "response", "command": "new_session", "success": True, "data": {"cancelled": False}})
        elif kind == "get_state":
            out({"id": command.get("id"), "type": "response", "command": "get_state", "success": True, "data": {"isStreaming": False}})
        else:
            pending.append(command)
    return 0


def iter_lines(pending: list[dict]):
    """Commands that arrive while a run waits (the abort, the dialog answer)."""
    while True:
        if pending:
            yield pending.pop(0)
            continue
        raw = sys.stdin.readline()
        if not raw:
            return
        try:
            command = json.loads(raw)
        except ValueError:
            continue
        log(command)
        if command.get("type") == "abort":
            yield command
            return
        yield command


if __name__ == "__main__":
    sys.exit(main())
