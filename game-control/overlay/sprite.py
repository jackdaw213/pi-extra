"""The software cursor sprite: a port of upstream's draw::cursor_sprite, pure Python, no Qt.

Upstream (agent-sh/computer-use-linux, src/bin/computer-use-linux-indicator/draw.rs) computes the
sprite per pixel with analytic anti-aliasing: a signed distance to the arrow polygon, clamped
coverage at the edges, a soft shadow (smoothstep over the distance) and a fog of two gaussians.
QML's own shapes have no anti-aliasing on the layer-shell surface, so the sprite is computed
here once per colour and scale, and QML draws it as a bitmap (smooth, with mipmaps).

The output is premultiplied BGRA bytes (QImage Format_ARGB32_Premultiplied on little-endian).
"""

from __future__ import annotations

import math
from typing import Sequence

# Logical size of the sprite; the arrow tip is its centre (upstream CURSOR_SIZE).
CURSOR_SIZE = 112
# Pixels per logical pixel. 2 gives a sharp image on HiDPI and smooth downscaling at 1x.
SPRITE_SCALE = 2
# Arrowhead outline relative to the tip, in logical pixels (upstream ARROW).
ARROW: tuple[tuple[float, float], ...] = ((0.0, 0.0), (19.0, 5.2), (11.0, 9.6), (8.0, 18.5))
CORNER = 2.2
RIM = 1.7
FOG_CENTER = (8.0, 8.5)
RIM_RGB = (0.97, 0.97, 0.98)
# Outside this box around the arrow every mask is zero (the shadow ends 6.7 px out, the arrow
# extends to x=19, y=19.9 with its shadow), so the distance is not computed there.
_BOX = (-9.0, 30.0)


def sd_polygon(p: tuple[float, float], v: Sequence[tuple[float, float]]) -> float:
    """Signed distance from p to the polygon v (negative inside). Upstream sd_polygon, exactly."""
    n = len(v)
    px, py = p
    dx, dy = px - v[0][0], py - v[0][1]
    d = dx * dx + dy * dy
    sign = 1.0
    for i in range(n):
        j = (i + n - 1) % n
        ex, ey = v[j][0] - v[i][0], v[j][1] - v[i][1]
        wx, wy = px - v[i][0], py - v[i][1]
        ee = ex * ex + ey * ey
        t = (wx * ex + wy * ey) / ee if ee > 0 else 0.0
        t = min(max(t, 0.0), 1.0)
        bx, by = wx - ex * t, wy - ey * t
        d = min(d, bx * bx + by * by)
        c1 = py >= v[i][1]
        c2 = py < v[j][1]
        c3 = ex * wy > ey * wx
        if (c1 and c2 and c3) or (not c1 and not c2 and not c3):
            sign = -sign
    return sign * math.sqrt(d)


def _smoothstep(a: float, b: float, x: float) -> float:
    t = min(max((x - a) / (b - a), 0.0), 1.0)
    return t * t * (3.0 - 2.0 * t)


def _over(dst: list[float], rgb: Sequence[float], a: float) -> list[float]:
    """Premultiplied 'over' of a colour with coverage a onto dst."""
    return [
        rgb[0] * a + dst[0] * (1.0 - a),
        rgb[1] * a + dst[1] * (1.0 - a),
        rgb[2] * a + dst[2] * (1.0 - a),
        a + dst[3] * (1.0 - a),
    ]


def fog_rgb(tint: Sequence[float]) -> tuple[float, float, float]:
    return tuple(t + (1.0 - t) * 0.35 for t in tint[:3])  # type: ignore[return-value]


def body_rgb(tint: Sequence[float]) -> tuple[float, float, float]:
    return tuple(t * 0.62 for t in tint[:3])  # type: ignore[return-value]


def cursor_sprite(tint: Sequence[float], scale: int = SPRITE_SCALE) -> tuple[int, bytes]:
    """Return (side in pixels, premultiplied BGRA bytes) of the cursor sprite for `tint` (0..1 RGB)."""
    side = math.ceil(CURSOR_SIZE * scale)
    half = CURSOR_SIZE / 2.0
    fog_c = fog_rgb(tint)
    body_c = body_rgb(tint)
    out = bytearray(side * side * 4)
    for y in range(side):
        py = (y + 0.5) / scale - half
        fy = py - FOG_CENTER[1]
        for x in range(side):
            px = (x + 0.5) / scale - half
            fog_d = math.hypot(px - FOG_CENTER[0], fy)
            # The window fades the gaussian tail to zero inside the sprite, or its square
            # edge would show on dark backgrounds.
            fog = (0.36 * math.exp(-((fog_d / 17.0) ** 2)) + 0.09 * math.exp(-((fog_d / 30.0) ** 2))) * (
                1.0 - _smoothstep(26.0, 44.0, fog_d)
            )
            c = [fog_c[0] * fog, fog_c[1] * fog, fog_c[2] * fog, fog]
            if _BOX[0] <= px <= _BOX[1] and _BOX[0] <= py <= _BOX[1]:
                shadow_d = sd_polygon((px, py - 1.4), ARROW) - CORNER
                c = _over(c, (0.0, 0.0, 0.0), 0.38 * (1.0 - _smoothstep(-1.0, 4.5, shadow_d)))
                d = sd_polygon((px, py), ARROW) - CORNER
                outer = min(max(0.5 - d * scale, 0.0), 1.0)
                inner = min(max(0.5 - (d + RIM) * scale, 0.0), 1.0)
                c = _over(c, RIM_RGB, outer)
                c = _over(c, body_c, inner)
            alpha_byte = round(c[3] * 255.0)
            offset = (y * side + x) * 4
            out[offset] = min(round(c[2] * 255.0), alpha_byte)
            out[offset + 1] = min(round(c[1] * 255.0), alpha_byte)
            out[offset + 2] = min(round(c[0] * 255.0), alpha_byte)
            out[offset + 3] = alpha_byte
    return side, bytes(out)
