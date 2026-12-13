#!/usr/bin/env python3
"""Screenshots for the KDE agent: the focused window (or the monitor under the cursor), as a JPEG.

Two callers:

- The daemon (agentd.py) starts `screen.py capture --mode window --out FILE` as a child process at a
  key press, when the ask field opens, and when `kde-agent toggle` opens it. The child prints the path
  it wrote. The daemon never waits on it: the select loop polls its output.
- The CLI (`kde-agent shot`) calls capture() in its own process and prints the path.

Spectacle (KDE's screenshot tool) takes the picture. With -a it takes the active window, with no
window, no notification and no sound:

    XDG_CONFIG_HOME=<cache>/kde-agent/spectacle-config spectacle -i -b -n -a -o FILE.png

-m (the monitor under the cursor) replaces -a. The PNG is scaled to at most SHOT_WIDTH pixels wide and
saved as JPEG (PIL). When PIL cannot do it, the PNG is kept.

Files: <pill dir>/shots/press-<epoch ms>.jpg (a key press) and shot-<epoch ms>.jpg (the CLI). Only the
newest KEEP files of each kind stay. KDE_AGENT_SPECTACLE holds the command (words) that takes the
picture; tests use a fake one. Nothing here reads the desktop except through that command.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
import time
from typing import Callable, Optional

SHOTS_NAME = "shots"
SHOT_WIDTH = 1920
JPEG_QUALITY = 85
TIMEOUT_S = 10.0
KEEP = 6
KINDS = ("press", "shot")
MODE_FLAGS = {"window": "-a", "monitor": "-m"}
SPECTACLE_ENV = "KDE_AGENT_SPECTACLE"
SPECTACLE_RC = "[General]\nclipboardGroup=PostScreenshotDoNothing\n"
NAME_PATTERN = re.compile(r"(press|shot)-(\d+)\.(jpg|png)\Z")
# The line the daemon puts in front of a question (agentd.py screen_line).
PRESS_LINE = (
    "Screen: a screenshot of the focused window from the key press is at {path} ({age} s old). "
    "For a question about the screen, read that file first. For a newer one, run: kde-agent shot."
)


class ScreenError(Exception):
    """A capture that did not happen. The message goes to the operator."""


Runner = Callable[[list[str], dict[str, str], float], "subprocess.CompletedProcess[bytes]"]


def shots_folder(pill_dir: str) -> str:
    return os.path.join(pill_dir, SHOTS_NAME)


def ensure_folder(folder: str) -> None:
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)


def new_name(folder: str, kind: str, now_ms: Optional[int] = None) -> str:
    """A new picture path in the folder: <kind>-<epoch ms>.jpg. A name already there moves one millisecond on."""
    if kind not in KINDS:
        raise ValueError(f"unknown screenshot kind {kind!r}")
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    while any(os.path.exists(os.path.join(folder, f"{kind}-{ms}{ext}")) for ext in (".jpg", ".png")):
        ms += 1
    return os.path.join(folder, f"{kind}-{ms}.jpg")


def spectacle_config_folder(env: dict[str, str]) -> str:
    """Spectacle's own config folder: the one index.ts writes (its spectaclerc keeps the clipboard out)."""
    cache = env.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(cache, "kde-agent", "spectacle-config")


def ensure_spectacle_config(env: dict[str, str]) -> str:
    folder = spectacle_config_folder(env)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    rc = os.path.join(folder, "spectaclerc")
    if not os.path.exists(rc):
        with open(rc, "w", encoding="utf-8") as handle:
            handle.write(SPECTACLE_RC)
    return folder


def run_spectacle(argv: list[str], env: dict[str, str], timeout: float) -> "subprocess.CompletedProcess[bytes]":
    return subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=timeout, check=False)


def to_jpeg(source: str, target: str) -> Optional[str]:
    """Scale the PNG to SHOT_WIDTH wide at most and save it as a JPEG. None when PIL cannot (the file is then absent)."""
    try:
        from PIL import Image

        with Image.open(source) as image:
            picture = image.convert("RGB")
            if picture.width > SHOT_WIDTH:
                height = max(1, round(picture.height * SHOT_WIDTH / picture.width))
                picture = picture.resize((SHOT_WIDTH, height), Image.Resampling.LANCZOS)
            picture.save(target, "JPEG", quality=JPEG_QUALITY)
        return target
    except Exception:  # noqa: BLE001 - no PIL, or not a picture: the PNG is kept instead
        remove(target)
        return None


def remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def prune(folder: str, kind: str, keep: int = KEEP) -> list[str]:
    """Delete the older files of one kind: only the newest `keep` (by the epoch in the name) stay."""
    found = []
    for name in os.listdir(folder):
        match = NAME_PATTERN.match(name)
        if match and match.group(1) == kind:
            found.append((int(match.group(2)), name))
    found.sort(reverse=True)
    removed = []
    for _ms, name in found[keep:]:
        path = os.path.join(folder, name)
        remove(path)
        removed.append(path)
    return removed


def capture_to(out: str, mode: str, env: Optional[dict[str, str]] = None, runner: Optional[Runner] = None) -> str:
    """Take one screenshot to `out` (a .jpg path). Returns the file written: `out`, or `out` as .png when PIL fails.

    Raises ScreenError with the reason. The older files of the same kind in the folder are pruned afterwards.
    """
    if mode not in MODE_FLAGS:
        raise ScreenError(f"the mode is window or monitor, not {mode!r}")
    env = dict(os.environ if env is None else env)
    argv_head = shlex.split(env.get(SPECTACLE_ENV, "")) or ["spectacle"]
    path = os.path.abspath(out)
    folder = os.path.dirname(path)
    base = os.path.splitext(path)[0]
    part = os.path.join(folder, "." + os.path.basename(base) + ".part.png")
    try:
        ensure_folder(folder)
        spectacle_env = dict(env)
        spectacle_env["XDG_CONFIG_HOME"] = ensure_spectacle_config(env)
        argv = argv_head + ["-i", "-b", "-n", MODE_FLAGS[mode], "-o", part]
        try:
            done = (runner or run_spectacle)(argv, spectacle_env, TIMEOUT_S)
        except subprocess.TimeoutExpired as err:
            raise ScreenError(f"the screenshot did not finish in {int(TIMEOUT_S)} s") from err
        except FileNotFoundError as err:
            raise ScreenError(f"the screenshot program is not installed: {argv_head[0]}") from err
        if done.returncode != 0 or not os.path.isfile(part) or os.path.getsize(part) == 0:
            detail = (done.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            reason = detail[-1] if detail else "no picture was written"
            raise ScreenError(f"the screenshot failed (exit {done.returncode}): {reason}")
        written = to_jpeg(part, base + ".jpg")
        if written is None:
            written = base + ".png"
            os.replace(part, written)
    except OSError as err:
        raise ScreenError(f"the screenshot folder is not usable: {err}") from err
    finally:
        remove(part)
    name = os.path.basename(written)
    match = NAME_PATTERN.match(name)
    if match:
        prune(folder, match.group(1))
    return written


def capture(folder: str, kind: str, mode: str, env: Optional[dict[str, str]] = None, runner: Optional[Runner] = None, now_ms: Optional[int] = None) -> str:
    """Take one screenshot into `folder` as <kind>-<epoch ms>.jpg. Returns the path written."""
    try:
        ensure_folder(folder)
    except OSError as err:
        raise ScreenError(f"the screenshot folder is not usable: {err}") from err
    return capture_to(new_name(folder, kind, now_ms), mode, env=env, runner=runner)


def press_line(path: str, age_s: float) -> str:
    """The Screen line of a question: where the key press's screenshot is, and how old it is."""
    return PRESS_LINE.format(path=path, age=int(round(age_s)))


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="screen.py", description="Take one screenshot of the focused window (or the monitor) as JPEG.")
    sub = parser.add_subparsers(dest="command", required=True)
    cap = sub.add_parser("capture", help="take one screenshot into FILE and print the path written")
    cap.add_argument("--mode", choices=sorted(MODE_FLAGS), default="window", help="window (default) or monitor")
    cap.add_argument("--out", required=True, metavar="FILE", help="the .jpg file to write")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])
    try:
        written = capture_to(args.out, args.mode)
    except ScreenError as err:
        sys.stderr.write(f"screen: {err}\n")
        return 1
    print(written)
    return 0


if __name__ == "__main__":
    sys.exit(main())
