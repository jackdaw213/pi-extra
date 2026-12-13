"""The Pi RPC child: JSON records on stdin and stdout, framed on LF only (docs/rpc.md).

Non-blocking on both pipes, so one select loop (agentd.py) drives it: `read()` returns the complete
records received so far, `queue()` stores a command, and `flush()` writes what the pipe takes. A
command is never written in the middle of another one.
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any, Callable, Optional

READ_CHUNK = 65_536
MAX_LINE = 4_000_000

Popen = Callable[..., Any]


class RpcProcess:
    def __init__(self, argv: list[str], cwd: str, env: dict[str, str], stderr_path: str, popen: Popen = subprocess.Popen) -> None:
        self.argv = argv
        self.stderr_path = stderr_path
        fd = os.open(stderr_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            self.proc = popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=fd, cwd=cwd, env=env, close_fds=True)
        finally:
            os.close(fd)
        self.stdin_fd = self.proc.stdin.fileno()
        self.stdout_fd = self.proc.stdout.fileno()
        os.set_blocking(self.stdin_fd, False)
        os.set_blocking(self.stdout_fd, False)
        self._in = b""
        self._out = b""
        self.eof = False

    @property
    def pid(self) -> int:
        return self.proc.pid

    def alive(self) -> bool:
        return not self.eof and self.proc.poll() is None

    def queue(self, record: dict) -> None:
        """Store one command for writing (the newline is added here)."""
        self._out += json.dumps(record, separators=(",", ":")).encode("utf-8") + b"\n"

    def wants_write(self) -> bool:
        return bool(self._out)

    def flush(self) -> None:
        """Write as much of the queued bytes as the pipe takes now."""
        while self._out:
            try:
                written = os.write(self.stdin_fd, self._out)
            except BlockingIOError:
                return
            except OSError:
                self._out = b""
                self.eof = True
                return
            self._out = self._out[written:]

    def read(self) -> list[dict]:
        """The complete records read now. A record that is not a JSON object is skipped."""
        while True:
            try:
                chunk = os.read(self.stdout_fd, READ_CHUNK)
            except BlockingIOError:
                break
            except OSError:
                chunk = b""
            if not chunk:
                self.eof = True
                break
            self._in += chunk
            if len(self._in) > MAX_LINE:
                self._in = b""  # a runaway line: drop it, the next newline resyncs
        records: list[dict] = []
        while b"\n" in self._in:
            line, self._in = self._in.split(b"\n", 1)
            line = line.rstrip(b"\r")
            if not line.strip():
                continue
            try:
                value = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(value, dict):
                records.append(value)
        return records

    def close(self) -> None:
        """Ask Pi to shut down: close its stdin. The caller waits, then kills."""
        self._out = b""
        try:
            self.proc.stdin.close()
        except OSError:
            pass

    def kill(self) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass

    def wait(self, timeout: float) -> Optional[int]:
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def release(self) -> None:
        """Close our ends of the pipes. Call once the process has exited (or was killed)."""
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
