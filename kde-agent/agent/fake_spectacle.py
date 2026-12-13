#!/usr/bin/env python3
"""A stand-in for `spectacle`, for the screenshot tests. It writes a picture to the -o file and takes no screen.

FAKE_SPECTACLE_MODE (set by the test):
  "ok"       a PNG of FAKE_SPECTACLE_WIDTH x FAKE_SPECTACLE_WIDTH/2 pixels (default 2400 x 1200)
  "delay"    the same, after FAKE_SPECTACLE_DELAY seconds (default 1)
  "fail"     exit 3 with a message on stderr and no file
  "empty"    exit 0 and no file
  "garbage"  exit 0 and a file that is not a picture (PIL cannot read it: the PNG is kept)

Every call appends its argv and XDG_CONFIG_HOME to FAKE_SPECTACLE_LOG (one JSON line). It never touches
the desktop. The PNG is made with PIL (the agent's one picture library).
"""

from __future__ import annotations

import json
import os
import sys
import time


def main() -> int:
    argv = sys.argv[1:]
    log = os.environ.get("FAKE_SPECTACLE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": argv, "XDG_CONFIG_HOME": os.environ.get("XDG_CONFIG_HOME", "")}) + "\n")
    out = argv[argv.index("-o") + 1] if "-o" in argv else None
    mode = os.environ.get("FAKE_SPECTACLE_MODE", "ok")
    if mode == "fail":
        sys.stderr.write("spectacle: no display\n")
        return 3
    if out is None:
        sys.stderr.write("spectacle: no output file\n")
        return 2
    if mode == "empty":
        return 0
    if mode == "garbage":
        with open(out, "wb") as handle:
            handle.write(b"not a picture")
        return 0
    if mode == "delay":
        time.sleep(float(os.environ.get("FAKE_SPECTACLE_DELAY", "1")))
    from PIL import Image

    width = int(os.environ.get("FAKE_SPECTACLE_WIDTH", "2400"))
    Image.new("RGB", (width, width // 2), (30, 90, 160)).save(out, "PNG")
    return 0


if __name__ == "__main__":
    sys.exit(main())
