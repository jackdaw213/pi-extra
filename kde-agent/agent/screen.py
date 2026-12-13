#!/usr/bin/env python3
"""Screenshots for the KDE agent: the active window or the active monitor, in memory or as a JPEG file.

Two callers:

- The daemon (agentd.py) grabs the active monitor at a key press and keeps the pixels in memory for
  at most 60 s. A model request (the screenshot tool) grabs the mode it asks for, or takes the held
  press picture. The daemon encodes a picture to JPEG only when it sends it (encode()).
- The CLI (`kde-agent shot`) calls capture(): one grab, one JPEG file in the pill directory.

The grab (grab()) asks KWin for the pixels over D-Bus: org.kde.KWin, /org/kde/KWin/ScreenShot2. KWin
writes the raw pixels into a pipe; a reader thread takes them in. On this PC a 3440 x 1440 monitor takes
about 20 ms, a window about 2 ms. When that call fails, or KDE_AGENT_GRAB=spectacle is set, Spectacle (KDE's
screenshot tool) takes the picture instead:

    XDG_CONFIG_HOME=<cache>/kde-agent/spectacle-config spectacle -i -b -n -a -o FILE.png

-a is the active window, -m the monitor under the cursor. Spectacle writes into a temporary folder; the
PNG is read into memory and the folder is removed at once. No window, no notification, no sound.

encode() scales the picture to SHOT_WIDTH (1920) pixels wide at most and writes a JPEG at quality 85.
KDE_AGENT_SPECTACLE holds the Spectacle command (words); tests use a fake one. Nothing here reads the
desktop except through KWin or that command.
"""

from __future__ import annotations

import argparse
import io
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

SHOTS_NAME = "shots"
SHOT_WIDTH = 1920
JPEG_QUALITY = 85
SPECTACLE_TIMEOUT_S = 10.0
KWIN_TIMEOUT_S = 5.0
KEEP = 6
MODES = ("window", "monitor")
MODE_FLAGS = {"window": "-a", "monitor": "-m"}
KWIN_SERVICE = "org.kde.KWin"
KWIN_PATH = "/org/kde/KWin/ScreenShot2"
KWIN_INTERFACE = "org.kde.KWin.ScreenShot2"
# The KWin method and its options per mode: the window with its decoration, the monitor at its own resolution.
KWIN_CALLS = {
    "window": ("CaptureActiveWindow", {"include-decoration": True}),
    "monitor": ("CaptureActiveScreen", {"include-cursor": False, "native-resolution": True}),
}
# QImage::Format of the picture KWin sends -> (PIL mode, PIL raw mode). The bytes are in the order Qt keeps
# them on a little-endian machine: ARGB32 is B, G, R, A; RGBX8888, RGBA8888 are R, G, B, then the fourth byte.
# The fourth byte is dropped by encode(), so an unused alpha does not matter.
QIMAGE_LAYOUTS = {
    4: ("RGBA", "BGRA"),  # RGB32
    5: ("RGBA", "BGRA"),  # ARGB32
    6: ("RGBA", "BGRA"),  # ARGB32_Premultiplied
    16: ("RGBA", "RGBA"),  # RGBX8888
    17: ("RGBA", "RGBA"),  # RGBA8888
    18: ("RGBA", "RGBA"),  # RGBA8888_Premultiplied
}
SPECTACLE_ENV = "KDE_AGENT_SPECTACLE"
GRAB_ENV = "KDE_AGENT_GRAB"
GRAB_SPECTACLE = "spectacle"
SPECTACLE_RC = "[General]\nclipboardGroup=PostScreenshotDoNothing\n"
NAME_PATTERN = re.compile(r"shot-(\d+)\.jpg\Z")
# The line the daemon puts in front of a question while a press picture is held (agentd.py screen_line).
PRESS_LINE = (
    "Screen: a screenshot of the monitor from the key press ({age} s ago) is held. To see it, call the screenshot tool."
)


class ScreenError(Exception):
    """A capture that did not happen. The message goes to the operator."""


@dataclass
class Grab:
    """A picture as the source gave it, in memory: `data` holds the rows, `stride` bytes each."""

    width: int
    height: int
    stride: int
    pil_mode: str
    pil_raw: str
    data: Any  # bytes or bytearray
    source: str  # "kwin" or "spectacle"
    kwin_error: Optional[str] = None  # why KWin was not used (the Spectacle fallback), else None


@dataclass
class Picture:
    """The JPEG of a grab, as sent to the model or written to a file."""

    jpeg: bytes
    width: int
    height: int


Runner = Callable[[list[str], dict[str, str], float], "subprocess.CompletedProcess[bytes]"]
KWinCall = Callable[[str, dict[str, Any], int, float], dict[str, Any]]


def shots_folder(pill_dir: str) -> str:
    return os.path.join(pill_dir, SHOTS_NAME)


def ensure_folder(folder: str) -> None:
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)


def new_name(folder: str, now_ms: Optional[int] = None) -> str:
    """A new picture path in the folder: shot-<epoch ms>.jpg. A name already there moves one millisecond on."""
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    while os.path.exists(os.path.join(folder, f"shot-{ms}.jpg")):
        ms += 1
    return os.path.join(folder, f"shot-{ms}.jpg")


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


def kwin_call(method: str, options: dict[str, Any], write_fd: int, timeout: float) -> dict[str, Any]:
    """The real call on KWin's ScreenShot2 interface (the session bus). The pixels go to write_fd."""
    import dbus  # noqa: PLC0415 - only the grab needs the bus; the tests and the CLI's fallback do not
    import dbus.types  # noqa: PLC0415

    bus = dbus.SessionBus()
    iface = dbus.Interface(bus.get_object(KWIN_SERVICE, KWIN_PATH), KWIN_INTERFACE)
    return dict(getattr(iface, method)(options, dbus.types.UnixFd(write_fd), timeout=timeout))


def _drain(fd: int, into: bytearray) -> None:
    """Read the pipe until its writers are gone (KWin and this process closed theirs)."""
    try:
        while True:
            chunk = os.read(fd, 1 << 22)
            if not chunk:
                return
            into.extend(chunk)
    except OSError:
        return
    finally:
        os.close(fd)


def _grab_from(info: dict[str, Any], pixels: bytearray) -> Grab:
    if str(info.get("type", "")) != "raw":
        raise ScreenError(f"KWin sent a {info.get('type') or 'no'} picture, not raw pixels")
    try:
        fmt, width, height, stride = int(info["format"]), int(info["width"]), int(info["height"]), int(info["stride"])
    except (KeyError, TypeError, ValueError) as err:
        raise ScreenError(f"KWin sent no picture size: {err}") from err
    layout = QIMAGE_LAYOUTS.get(fmt)
    if layout is None:
        raise ScreenError(f"KWin sent a picture format this agent does not read: {fmt}")
    if width <= 0 or height <= 0 or stride < width * 4 or len(pixels) < stride * height:
        raise ScreenError(f"the picture from KWin is short: {len(pixels)} bytes for {width}x{height}")
    return Grab(width, height, stride, layout[0], layout[1], pixels, "kwin")


def kwin_grab(mode: str, call: Optional[KWinCall] = None, timeout: float = KWIN_TIMEOUT_S) -> Grab:
    """The picture of `mode` from KWin, in memory. Raises ScreenError. `call` is the bus call (a fake in tests)."""
    method, options = KWIN_CALLS[mode]
    read_fd, write_fd = os.pipe()
    pixels = bytearray()
    reader = threading.Thread(target=_drain, args=(read_fd, pixels), name="kwin-pixels", daemon=True)
    reader.start()
    try:
        info = (call or kwin_call)(method, options, write_fd, timeout)
    except Exception as err:  # noqa: BLE001 - any failure of the bus call: the caller falls back to Spectacle
        raise ScreenError(f"KWin did not take the picture: {err}") from err
    finally:
        os.close(write_fd)
    reader.join(timeout)
    if reader.is_alive():
        raise ScreenError("the picture from KWin did not finish arriving")
    return _grab_from(info, pixels)


def _read_png(path: str) -> Grab:
    from PIL import Image  # noqa: PLC0415

    try:
        with Image.open(path) as image:
            rgb = image.convert("RGB")
            width, height = rgb.size
            data = rgb.tobytes()
    except Exception as err:  # noqa: BLE001 - PIL reports a broken file in several ways
        raise ScreenError(f"the screenshot file could not be read: {err}") from err
    return Grab(width, height, width * 3, "RGB", "RGB", data, "spectacle")


def spectacle_grab(mode: str, env: dict[str, str], runner: Optional[Runner] = None) -> Grab:
    """The picture of `mode` from Spectacle: a PNG in a temporary folder, read into memory, then the folder is removed."""
    argv_head = shlex.split(env.get(SPECTACLE_ENV, "")) or ["spectacle"]
    folder = tempfile.mkdtemp(prefix="kde-agent-shot-")
    try:
        path = os.path.join(folder, "shot.png")
        spectacle_env = dict(env)
        spectacle_env["XDG_CONFIG_HOME"] = ensure_spectacle_config(env)
        argv = argv_head + ["-i", "-b", "-n", MODE_FLAGS[mode], "-o", path]
        try:
            done = (runner or run_spectacle)(argv, spectacle_env, SPECTACLE_TIMEOUT_S)
        except subprocess.TimeoutExpired as err:
            raise ScreenError(f"the screenshot did not finish in {int(SPECTACLE_TIMEOUT_S)} s") from err
        except FileNotFoundError as err:
            raise ScreenError(f"the screenshot program is not installed: {argv_head[0]}") from err
        if done.returncode != 0 or not os.path.isfile(path) or os.path.getsize(path) == 0:
            detail = (done.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            reason = detail[-1] if detail else "no picture was written"
            raise ScreenError(f"the screenshot failed (exit {done.returncode}): {reason}")
        return _read_png(path)
    except OSError as err:
        raise ScreenError(f"the screenshot folder is not usable: {err}") from err
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def grab(mode: str, env: Optional[dict[str, str]] = None, kwin: Optional[Callable[[str], Grab]] = None, runner: Optional[Runner] = None) -> Grab:
    """The picture of `mode` (window or monitor) in memory: KWin first, Spectacle when KWin fails.

    KDE_AGENT_GRAB=spectacle goes straight to Spectacle. `kwin(mode)` and `runner` are the callers the tests inject.
    Raises ScreenError with the reason when neither works.
    """
    if mode not in MODES:
        raise ScreenError(f"the mode is window or monitor, not {mode!r}")
    env = dict(os.environ if env is None else env)
    if env.get(GRAB_ENV, "").strip().lower() == GRAB_SPECTACLE:
        return spectacle_grab(mode, env, runner)
    try:
        return (kwin or kwin_grab)(mode)
    except Exception as err:  # noqa: BLE001 - KWin is the fast route; Spectacle is what always works
        picture = spectacle_grab(mode, env, runner)
        picture.kwin_error = str(err)
        return picture


def encode(source: Grab) -> Picture:
    """The grab as a JPEG: at most SHOT_WIDTH pixels wide (HAMMING filter), quality JPEG_QUALITY."""
    from PIL import Image  # noqa: PLC0415

    try:
        picture = Image.frombuffer(source.pil_mode, (source.width, source.height), source.data, "raw", source.pil_raw, source.stride, 1).convert("RGB")
    except (ValueError, OSError) as err:
        raise ScreenError(f"the picture could not be read: {err}") from err
    if picture.width > SHOT_WIDTH:
        height = max(1, round(picture.height * SHOT_WIDTH / picture.width))
        picture = picture.resize((SHOT_WIDTH, height), Image.Resampling.HAMMING)
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=JPEG_QUALITY)
    return Picture(out.getvalue(), picture.width, picture.height)


def save(path: str, picture: Picture) -> str:
    """Write the JPEG to `path` (through a temporary name, so a reader never sees half a file)."""
    part = os.path.join(os.path.dirname(path), "." + os.path.basename(path) + ".part")
    try:
        with open(part, "wb") as handle:
            handle.write(picture.jpeg)
        os.replace(part, path)
    except OSError as err:
        remove(part)
        raise ScreenError(f"the screenshot folder is not usable: {err}") from err
    return path


def remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def prune(folder: str, keep: int = KEEP) -> list[str]:
    """Delete the older shot files: only the newest `keep` (by the epoch in the name) stay."""
    found = []
    for name in os.listdir(folder):
        match = NAME_PATTERN.match(name)
        if match:
            found.append((int(match.group(1)), name))
    found.sort(reverse=True)
    removed = []
    for _ms, name in found[keep:]:
        path = os.path.join(folder, name)
        remove(path)
        removed.append(path)
    return removed


def capture(folder: str, mode: str, env: Optional[dict[str, str]] = None, kwin: Optional[Callable[[str], Grab]] = None, runner: Optional[Runner] = None, now_ms: Optional[int] = None) -> str:
    """One screenshot into `folder` as shot-<epoch ms>.jpg (`kde-agent shot`). Returns the path. Older ones are pruned."""
    try:
        ensure_folder(folder)
    except OSError as err:
        raise ScreenError(f"the screenshot folder is not usable: {err}") from err
    path = save(new_name(folder, now_ms), encode(grab(mode, env=env, kwin=kwin, runner=runner)))
    prune(folder)
    return path


def capture_to(out: str, mode: str, env: Optional[dict[str, str]] = None, kwin: Optional[Callable[[str], Grab]] = None, runner: Optional[Runner] = None) -> str:
    """One screenshot to the file `out` (screen.py capture --out). Returns the path written."""
    path = os.path.abspath(out)
    try:
        ensure_folder(os.path.dirname(path))
    except OSError as err:
        raise ScreenError(f"the screenshot folder is not usable: {err}") from err
    return save(path, encode(grab(mode, env=env, kwin=kwin, runner=runner)))


def press_line(age_s: float) -> str:
    """The Screen line of a question: a press picture is held, and how old it is."""
    return PRESS_LINE.format(age=int(round(age_s)))


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="screen.py", description="Take one screenshot of the active window (or the monitor) as JPEG.")
    sub = parser.add_subparsers(dest="command", required=True)
    cap = sub.add_parser("capture", help="take one screenshot into FILE and print the path written")
    cap.add_argument("--mode", choices=sorted(MODES), default="window", help="window (default) or monitor")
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
