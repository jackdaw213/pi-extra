"""The cursor sprite (sprite.py): upstream's anti-aliased formula, checked without Qt.

Run with the rest of the suite from game-control/:
    python3 -m unittest discover -s overlay -v
"""

from __future__ import annotations

import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from sprite import CURSOR_SIZE, SPRITE_SCALE, cursor_sprite, sd_polygon, ARROW  # noqa: E402

TINT = (0.61, 0.54, 1.0)  # the Pi colour (0xC0, 0x8A, 0xF0) is close; any tint works


def pixel(data: bytes, side: int, p: tuple[float, float]) -> tuple[int, int, int, int]:
    """The BGRA bytes of the sprite pixel that covers point p (sprite coordinates from the tip)."""
    x = int((p[0] + CURSOR_SIZE / 2) * SPRITE_SCALE)
    y = int((p[1] + CURSOR_SIZE / 2) * SPRITE_SCALE)
    offset = (y * side + x) * 4
    b, g, r, a = data[offset : offset + 4]
    return r, g, b, a


class SpriteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        started = time.perf_counter()
        cls.side, cls.data = cursor_sprite(TINT, SPRITE_SCALE)
        cls.seconds = time.perf_counter() - started

    def test_size_and_layout(self) -> None:
        self.assertEqual(self.side, CURSOR_SIZE * SPRITE_SCALE)
        self.assertEqual(len(self.data), self.side * self.side * 4)

    def test_computing_it_is_quick_enough_for_a_first_frame(self) -> None:
        self.assertLess(self.seconds, 1.0)

    def test_premultiplied_channels_never_exceed_alpha(self) -> None:
        data = self.data
        for i in range(0, len(data), 4):
            b, g, r, a = data[i : i + 4]
            if max(r, g, b) > a:
                self.fail(f"pixel {i // 4} has a colour brighter than its alpha")

    def test_the_corners_of_the_square_are_transparent(self) -> None:
        for x, y in ((0, 0), (self.side - 1, 0), (0, self.side - 1), (self.side - 1, self.side - 1)):
            offset = (y * self.side + x) * 4
            self.assertEqual(self.data[offset + 3], 0)

    def test_the_arrow_body_has_the_body_colour(self) -> None:
        # Inside the arrow, well away from the rim: the body colour (tint * 0.62), opaque.
        r, g, b, a = pixel(self.data, self.side, (4.0, 2.0))
        self.assertEqual(a, 255)
        for got, want in zip((r, g, b), (t * 0.62 for t in TINT)):
            self.assertLessEqual(abs(got - round(want * 255)), 2)

    def test_the_rim_is_white_and_the_edges_are_anti_aliased(self) -> None:
        # The outer edge of the rim lies at distance 2.2 from the arrow: its pixels take partial
        # alpha. Deep in the rim (distance 1.0) the pixels are opaque white.
        partial = 0
        white = 0
        for j in range(self.side):
            for i in range(self.side):
                p = ((i + 0.5) / SPRITE_SCALE - CURSOR_SIZE / 2, (j + 0.5) / SPRITE_SCALE - CURSOR_SIZE / 2)
                distance = sd_polygon(p, ARROW)
                offset = (j * self.side + i) * 4
                b, g, r, a = self.data[offset : offset + 4]
                if abs(distance - 2.2) < 0.5 and 0 < a < 255:
                    partial += 1
                if abs(distance - 1.0) < 0.3:
                    self.assertEqual(a, 255, "the rim is opaque")
                    if min(r, g, b) > 230:
                        white += 1
        self.assertGreater(partial, 40, "the outer rim has no anti-aliased pixels")
        self.assertGreater(white, 20, "the rim is not white")

    def test_the_outline_is_the_arrow_grown_by_the_corner_radius(self) -> None:
        # A point 2.0 px outside the arrow is still rim (corner 2.2), one 3.5 px outside is not.
        inside_rim = pixel(self.data, self.side, (-1.5, 0.0))
        self.assertGreater(inside_rim[3], 200)
        far = pixel(self.data, self.side, (-12.0, -12.0))
        self.assertLess(far[3], 40, "the fog is faint far away")

    def test_the_tip_is_at_the_centre(self) -> None:
        # The sprite centre is the tip: the sprite pixel at the centre belongs to the arrow.
        centre = (self.side // 2 - 1, self.side // 2 - 1)
        offset = (centre[1] * self.side + centre[0]) * 4
        self.assertEqual(self.data[offset + 3], 255)

    def test_another_tint_changes_only_the_colours(self) -> None:
        side, other = cursor_sprite((0.9, 0.5, 0.2), SPRITE_SCALE)
        self.assertEqual(side, self.side)
        alphas_a = self.data[3::4]
        alphas_b = other[3::4]
        self.assertEqual(alphas_a, alphas_b, "the shape does not depend on the colour")


if __name__ == "__main__":
    unittest.main()
