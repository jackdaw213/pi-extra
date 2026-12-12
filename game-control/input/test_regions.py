"""Tests for regions.py (the pixel checks of desktop_script's shot and changed).

Run from game-control/:  python3 -m unittest discover -s input -v

Images are made with Pillow in a temporary shots folder. Nothing touches the desktop.
Skipped when Pillow is not installed (the ops then answer ok: false, which is tested below
without Pillow).
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

import regions
import takeover

try:
    from PIL import Image

    HAVE_PIL = True
except ImportError:  # pragma: no cover - depends on the machine
    HAVE_PIL = False


class Shots(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="gc-regions-")
        self.shots = os.path.join(self.root, "shots")
        os.mkdir(self.shots, 0o700)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def image(self, name: str, width: int = 200, height: int = 100, grey: int = 128, patch=None) -> str:
        """A grey image; patch = (box, grey) paints one rectangle, for the diff tests."""
        img = Image.new("L", (width, height), grey)
        if patch is not None:
            (x, y, w, h), value = patch
            img.paste(value, (x, y, x + w, y + h))
        path = os.path.join(self.shots, name)
        img.save(path, format="PNG")
        return path


@unittest.skipUnless(HAVE_PIL, "Pillow is not installed")
class DiffTests(Shots):
    def test_identical_captures_have_no_difference(self) -> None:
        a = self.image("a.png")
        b = self.image("b.png")
        reply = regions.diff(a, b, [0, 0, 200, 100], 24, self.shots)
        self.assertEqual(reply["ratio"], 0.0)
        self.assertEqual(reply["box"], [0, 0, 200, 100])

    def test_a_change_inside_the_box_is_counted_as_a_share_of_the_box(self) -> None:
        a = self.image("a.png")
        b = self.image("b.png", patch=((0, 0, 50, 50), 250))  # a quarter of the image
        whole = regions.diff(a, b, [0, 0, 200, 100], 24, self.shots)
        self.assertAlmostEqual(whole["ratio"], 2500 / 20000)
        # The box is the top-left 100x50: the changed block fills a quarter of it.
        part = regions.diff(a, b, [0, 0, 100, 50], 24, self.shots)
        self.assertAlmostEqual(part["ratio"], 2500 / 5000)

    def test_a_change_outside_the_box_is_not_seen(self) -> None:
        a = self.image("a.png")
        b = self.image("b.png", patch=((150, 60, 40, 40), 0))
        reply = regions.diff(a, b, [0, 0, 100, 50], 24, self.shots)
        self.assertEqual(reply["ratio"], 0.0)

    def test_small_changes_under_the_threshold_are_noise(self) -> None:
        a = self.image("a.png", grey=128)
        b = self.image("b.png", grey=140)  # 12 grey levels apart
        self.assertEqual(regions.diff(a, b, [0, 0, 200, 100], 24, self.shots)["ratio"], 0.0)
        self.assertEqual(regions.diff(a, b, [0, 0, 200, 100], 5, self.shots)["ratio"], 1.0)

    def test_box_is_clipped_to_the_image(self) -> None:
        a = self.image("a.png")
        reply = regions.diff(a, a, [150, 80, 500, 500], 24, self.shots)
        self.assertEqual(reply["box"], [150, 80, 50, 20])

    def test_an_empty_or_outside_box_is_an_error(self) -> None:
        a = self.image("a.png")
        with self.assertRaisesRegex(regions.RegionError, "outside"):
            regions.diff(a, a, [300, 300, 10, 10], 24, self.shots)
        with self.assertRaisesRegex(regions.RegionError, "box must be"):
            regions.diff(a, a, [0, 0, 10], 24, self.shots)

    def test_captures_of_different_sizes_are_refused(self) -> None:
        a = self.image("a.png", width=200)
        b = self.image("b.png", width=100)
        with self.assertRaisesRegex(regions.RegionError, "differ in size"):
            regions.diff(a, b, [0, 0, 10, 10], 24, self.shots)

    def test_threshold_must_be_a_byte(self) -> None:
        a = self.image("a.png")
        with self.assertRaisesRegex(regions.RegionError, "threshold"):
            regions.diff(a, a, [0, 0, 10, 10], 300, self.shots)

    def test_files_outside_the_shots_folder_are_refused(self) -> None:
        outside = os.path.join(self.root, "outside.png")
        Image.new("L", (10, 10)).save(outside)
        inside_img = self.image("a.png")
        with self.assertRaisesRegex(regions.RegionError, "inside the shots folder"):
            regions.diff(outside, inside_img, [0, 0, 5, 5], 24, self.shots)
        with self.assertRaisesRegex(regions.RegionError, "absolute"):
            regions.diff("a.png", inside_img, [0, 0, 5, 5], 24, self.shots)

    def test_a_symlink_out_of_the_shots_folder_is_refused(self) -> None:
        outside = os.path.join(self.root, "outside.png")
        Image.new("L", (10, 10)).save(outside)
        link = os.path.join(self.shots, "link.png")
        os.symlink(outside, link)
        with self.assertRaisesRegex(regions.RegionError, "inside the shots folder"):
            regions.diff(link, link, [0, 0, 5, 5], 24, self.shots)


@unittest.skipUnless(HAVE_PIL, "Pillow is not installed")
class CropTests(Shots):
    def test_a_box_is_written_as_a_jpeg_of_its_size(self) -> None:
        src = self.image("src.png", patch=((20, 10, 30, 20), 255))
        dst = os.path.join(self.shots, "region.jpg")
        reply = regions.crop(src, dst, [20, 10, 30, 20], 1, 80, self.shots)
        self.assertEqual((reply["width"], reply["height"]), (30, 20))
        with Image.open(dst) as out:
            self.assertEqual(out.format, "JPEG")
            self.assertEqual(out.size, (30, 20))
        self.assertEqual(stat.S_IMODE(os.stat(dst).st_mode), 0o600)

    def test_scale_shrinks_the_crop(self) -> None:
        src = self.image("src.png")
        dst = os.path.join(self.shots, "small.png")
        reply = regions.crop(src, dst, [0, 0, 100, 40], 0.5, 75, self.shots)
        self.assertEqual((reply["width"], reply["height"]), (50, 20))
        with Image.open(dst) as out:
            self.assertEqual(out.format, "PNG")
            self.assertEqual(out.size, (50, 20))

    def test_a_file_is_never_replaced(self) -> None:
        src = self.image("src.png")
        dst = os.path.join(self.shots, "taken.jpg")
        regions.crop(src, dst, [0, 0, 10, 10], 1, 75, self.shots)
        with self.assertRaisesRegex(regions.RegionError, "never replaced"):
            regions.crop(src, dst, [0, 0, 10, 10], 1, 75, self.shots)

    def test_the_extension_must_match_the_format(self) -> None:
        src = self.image("src.png")
        with self.assertRaisesRegex(regions.RegionError, "must end in"):
            regions.crop(src, os.path.join(self.shots, "x.gif"), [0, 0, 10, 10], 1, 75, self.shots)

    def test_scale_and_quality_are_checked(self) -> None:
        src = self.image("src.png")
        with self.assertRaisesRegex(regions.RegionError, "scale"):
            regions.crop(src, os.path.join(self.shots, "a.jpg"), [0, 0, 10, 10], 2, 75, self.shots)
        with self.assertRaisesRegex(regions.RegionError, "quality"):
            regions.crop(src, os.path.join(self.shots, "b.jpg"), [0, 0, 10, 10], 1, 0, self.shots)

    def test_dst_outside_the_shots_folder_is_refused(self) -> None:
        src = self.image("src.png")
        with self.assertRaisesRegex(regions.RegionError, "inside the shots folder"):
            regions.crop(src, os.path.join(self.root, "x.jpg"), [0, 0, 10, 10], 1, 75, self.shots)


@unittest.skipUnless(HAVE_PIL, "Pillow is not installed")
class HandleTests(Shots):
    def test_handle_answers_errors_without_raising(self) -> None:
        reply = regions.handle({"op": "diff", "a": "/nope.png", "b": "/nope.png", "box": [0, 0, 1, 1]}, self.shots)
        self.assertFalse(reply["ok"])
        self.assertIn("inside the shots folder", reply["error"])
        relative = regions.handle({"op": "diff", "a": "rel.png", "b": "rel.png", "box": [0, 0, 1, 1]}, self.shots)
        self.assertIn("absolute", relative["error"])
        self.assertFalse(regions.handle({"op": "other"}, self.shots)["ok"])
        self.assertFalse(regions.handle({"op": "crop", "src": 5}, self.shots)["ok"])

    def test_a_diff_request_through_the_watcher(self) -> None:
        a = self.image("a.png")
        b = self.image("b.png", patch=((0, 0, 20, 20), 0))
        paths = takeover.Paths(self.root)
        watcher = takeover.Watcher(paths, idlewatch="unused", clock=lambda: 1.0)
        reply = watcher.handle({"op": "diff", "a": a, "b": b, "box": [0, 0, 100, 100], "threshold": 24}, 1.0)
        self.assertTrue(reply["ok"], reply)
        self.assertAlmostEqual(reply["ratio"], 400 / 10000)

    def test_the_watcher_looks_in_its_own_shots_folder(self) -> None:
        paths = takeover.Paths(self.root)
        self.assertEqual(paths.shots, os.path.join(os.path.abspath(self.root), "shots"))
        watcher = takeover.Watcher(paths, idlewatch="unused", clock=lambda: 1.0)
        a = self.image("a.png")
        self.assertTrue(watcher.handle({"op": "diff", "a": a, "b": a, "box": [0, 0, 5, 5]}, 1.0)["ok"])
        outside = os.path.join(self.root, "x.png")
        Image.new("L", (5, 5)).save(outside)
        self.assertFalse(watcher.handle({"op": "diff", "a": outside, "b": outside, "box": [0, 0, 5, 5]}, 1.0)["ok"])


class NoPillow(unittest.TestCase):
    """Without Pillow the ops answer ok: false, and the watcher still answers its other ops."""

    def test_ops_refuse_with_a_reason(self) -> None:
        def missing() -> None:
            raise regions.RegionError("pixel checks need Pillow (python3 -m pip install pillow)")

        with mock.patch.object(regions, "_pil", side_effect=missing):
            reply = regions.handle({"op": "diff", "a": "/x/a.png", "b": "/x/b.png", "box": [0, 0, 1, 1]}, "/x")
        self.assertEqual(reply, {"ok": False, "error": "pixel checks need Pillow (python3 -m pip install pillow)"})

    def test_unknown_op_lists_the_image_ops(self) -> None:
        watcher = takeover.Watcher(takeover.Paths(tempfile.gettempdir()), idlewatch="unused", clock=lambda: 1.0)
        reply = watcher.handle({"op": "nope"}, 1.0)
        self.assertIn("diff, crop", reply["error"])
        self.assertTrue(watcher.handle({"op": "ping"}, 1.0)["pong"])


if __name__ == "__main__":
    unittest.main()
