#!/usr/bin/env python3
"""Region pixel checks for desktop_script: diff two captures in a box, crop one to a file.

The computer-use-linux REPL cannot decode an image (its JavaScript has no file, no zlib and
no image library), so the prelude asks the takeover watcher (input/takeover.py) for two ops
over the REPL channel:

  diff  {op, a, b, box, threshold}
        share of the pixels in box whose grey level differs by more than threshold
        -> {ok, ratio, width, height, box}
  crop  {op, src, dst, box, scale, quality}
        writes box of src (scaled by scale, at most 1) to the new file dst
        -> {ok, dst, width, height, bytes}

Both files must lie in the shots folder (STATE_DIR/shots, made by the extension). A file is
never replaced: dst is created with O_EXCL and mode 0600, as the computer-use-linux server does.
Pillow does the decoding. Without it both ops answer {ok: false, error: ...} and nothing else
changes.
"""

from __future__ import annotations

import io
import os
from typing import Any

MAX_PIXELS = 40_000_000  # refuse a capture this large: the watcher answers one query at a time
JPEG_EXT = (".jpg", ".jpeg")
PNG_EXT = (".png",)


class RegionError(ValueError):
    """A request the watcher refuses. The message goes back to the REPL as the error."""


def _pil() -> tuple[Any, Any]:
    try:
        from PIL import Image, ImageChops
    except ImportError as exc:  # the watcher keeps running without Pillow; the ops refuse
        raise RegionError("pixel checks need Pillow (python3 -m pip install pillow)") from exc
    return Image, ImageChops


def inside(path: str, root: str) -> bool:
    """True when the real path of path (symlinks followed) is root or below it."""
    real_root = os.path.realpath(root)
    real = os.path.realpath(path)
    return real == real_root or real.startswith(real_root + os.sep)


def _require_in(path: Any, root: str, what: str) -> str:
    if not isinstance(path, str) or not path or not os.path.isabs(path):
        raise RegionError(f"{what} must be an absolute path")
    if "\x00" in path or not inside(path, root):
        raise RegionError(f"{what} must be inside the shots folder")
    return path


def check_box(box: Any, width: int, height: int) -> tuple[int, int, int, int]:
    """box is [x, y, w, h] in pixels. It is clipped to the image; an empty box is an error."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise RegionError("box must be [x, y, w, h]")
    try:
        x, y, w, h = (int(round(float(v))) for v in box)
    except (TypeError, ValueError) as exc:
        raise RegionError("box must hold four numbers") from exc
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(width, x + w), min(height, y + h)
    if x1 <= x0 or y1 <= y0:
        raise RegionError(f"box {[x, y, w, h]} is outside the {width}x{height} image")
    return x0, y0, x1 - x0, y1 - y0


def _open(path: str) -> Any:
    Image, _ = _pil()
    try:
        return Image.open(path)
    except OSError as exc:
        raise RegionError(f"cannot read the image: {exc}") from exc


def diff(a: str, b: str, box: Any, threshold: int, shots: str) -> dict[str, Any]:
    """The share of pixels in box (grey level) that differ by more than threshold."""
    _require_in(a, shots, "a")
    _require_in(b, shots, "b")
    if not isinstance(threshold, int) or not 0 <= threshold <= 255:
        raise RegionError("threshold must be an integer from 0 to 255")
    _, ImageChops = _pil()
    with _open(a) as ia, _open(b) as ib:
        if ia.size != ib.size:
            raise RegionError(f"the captures differ in size: {ia.size[0]}x{ia.size[1]} and {ib.size[0]}x{ib.size[1]}")
        width, height = ia.size
        if width * height > MAX_PIXELS:
            raise RegionError("the capture is too large for a pixel check")
        x, y, w, h = check_box(box, width, height)
        grey_a = ia.convert("L").crop((x, y, x + w, y + h))
        grey_b = ib.convert("L").crop((x, y, x + w, y + h))
    counts = ImageChops.difference(grey_a, grey_b).histogram()
    over = sum(counts[threshold + 1 :])
    return {"ok": True, "ratio": over / (w * h), "width": w, "height": h, "box": [x, y, w, h]}


def crop(src: str, dst: str, box: Any, scale: float, quality: int, shots: str) -> dict[str, Any]:
    """Write box of src to the new file dst, scaled by scale (0 < scale <= 1)."""
    _require_in(src, shots, "src")
    _require_in(dst, shots, "dst")
    Image, _ = _pil()
    if not isinstance(scale, (int, float)) or not 0 < scale <= 1:
        raise RegionError("scale must be above 0 and at most 1")
    if not isinstance(quality, int) or not 1 <= quality <= 95:
        raise RegionError("quality must be an integer from 1 to 95")
    lower = dst.lower()
    if lower.endswith(JPEG_EXT):
        fmt = "JPEG"
    elif lower.endswith(PNG_EXT):
        fmt = "PNG"
    else:
        raise RegionError("dst must end in .jpg, .jpeg or .png")
    with _open(src) as image:
        width, height = image.size
        if width * height > MAX_PIXELS:
            raise RegionError("the capture is too large to crop")
        x, y, w, h = check_box(box, width, height)
        out = image.convert("RGB").crop((x, y, x + w, y + h))
    if scale < 1:
        out = out.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
    buffer = io.BytesIO()
    if fmt == "JPEG":
        out.save(buffer, format=fmt, quality=quality)
    else:
        out.save(buffer, format=fmt)
    data = buffer.getvalue()
    try:
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise RegionError("dst already exists: a file is never replaced") from exc
    except OSError as exc:
        raise RegionError(f"cannot create dst: {exc}") from exc
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    return {"ok": True, "dst": dst, "width": out.size[0], "height": out.size[1], "bytes": len(data)}


IMAGE_OPS: tuple[str, ...] = ("diff", "crop")


def handle(request: dict[str, Any], shots: str) -> dict[str, Any]:
    """Answer one image request from the REPL. Never raises: errors come back as {ok: false}."""
    op = request.get("op")
    try:
        if op == "diff":
            return diff(request.get("a"), request.get("b"), request.get("box"), request.get("threshold", 24), shots)
        if op == "crop":
            return crop(request.get("src"), request.get("dst"), request.get("box"), request.get("scale", 1), request.get("quality", 75), shots)
        raise RegionError(f"unknown image op {op!r}")
    except RegionError as exc:
        return {"ok": False, "error": str(exc)}
    except (OSError, ValueError, TypeError) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
