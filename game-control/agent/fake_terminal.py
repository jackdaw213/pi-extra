#!/usr/bin/env python3
"""A stand-in for the terminal launch of `kde-agent terminal`, for the daemon's tests. It opens nothing.

The daemon runs GAME_CONTROL_TERMINAL_CMD with {session} and {home} replaced (conversations.terminal_argv).
This script appends its argument list to FAKE_TERMINAL_LOG as one JSON line, so a test can check what
would have been started. Konsole and host-run are never run in a test.
"""

from __future__ import annotations

import json
import os
import sys


def main() -> int:
    path = os.environ.get("FAKE_TERMINAL_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(sys.argv[1:]) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
