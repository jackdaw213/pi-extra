"""The island's top offset (panel.py): the top panel's thickness from the Plasma config, the env override,
and the refresh every 30 s. Plain files in a temporary folder: the real ~/.config is never read."""

import os
import shutil
import tempfile
import unittest

from panel import (
    APPLETS_FILE,
    MOVE_S,
    REFRESH_S,
    VIEWS_FILE,
    TopOffset,
    config_files,
    config_home,
    fixed_top,
    island_top,
    top_panel_thickness,
)

APPLETS = """[Containments][1]
plugin=org.kde.image
location=0

[Containments][60]
formfactor=2
lastScreen=0
location=4
plugin=org.kde.panel

[Containments][69]
lastScreen=0
location=3
plugin=org.kde.panel

[Containments][69][Applets][101]
plugin=org.kde.plasma.digitalclock
"""

VIEWS = """[PlasmaViews][Panel 60]
panelVisibility=1

[PlasmaViews][Panel 60][Defaults]
thickness=44

[PlasmaViews][Panel 69]
panelVisibility=2

[PlasmaViews][Panel 69][Defaults]
thickness=32
"""


# Well past the move: float rounding of the elapsed time must not leave it a hair short.
AFTER_MOVE = MOVE_S + 0.01


class ConfigFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.config = tempfile.mkdtemp(prefix="gc-panel-")

    def tearDown(self) -> None:
        shutil.rmtree(self.config, ignore_errors=True)

    def write(self, name: str, text: str) -> None:
        with open(os.path.join(self.config, name), "w", encoding="utf-8") as handle:
            handle.write(text)


class TopPanelTests(ConfigFixture):
    def test_the_top_panel_thickness_is_read_from_the_views_file(self) -> None:
        self.write(APPLETS_FILE, APPLETS)
        self.write(VIEWS_FILE, VIEWS)
        self.assertEqual(top_panel_thickness(self.config), 32, "the bottom panel (location 4, 44 px) is not counted")

    def test_the_largest_top_panel_counts_for_every_screen(self) -> None:
        applets = APPLETS + "\n[Containments][75]\nplugin=org.kde.panel\nlocation=3\n"
        views = VIEWS + "\n[PlasmaViews][Panel 75][Defaults]\nthickness=40\n"
        self.write(APPLETS_FILE, applets)
        self.write(VIEWS_FILE, views)
        self.assertEqual(top_panel_thickness(self.config), 40)

    def test_no_top_panel_gives_zero(self) -> None:
        self.write(APPLETS_FILE, APPLETS.replace("location=3", "location=4"))
        self.write(VIEWS_FILE, VIEWS)
        self.assertEqual(top_panel_thickness(self.config), 0)

    def test_a_top_panel_without_a_thickness_gives_zero(self) -> None:
        self.write(APPLETS_FILE, APPLETS)
        self.write(VIEWS_FILE, "[PlasmaViews][Panel 69]\npanelVisibility=2\n")
        self.assertEqual(top_panel_thickness(self.config), 0)

    def test_a_missing_or_unreadable_file_gives_zero(self) -> None:
        self.assertEqual(top_panel_thickness(self.config), 0, "no files at all")
        self.write(APPLETS_FILE, APPLETS)
        self.assertEqual(top_panel_thickness(self.config), 0, "the views file is missing")
        os.mkdir(os.path.join(self.config, VIEWS_FILE))
        self.assertEqual(top_panel_thickness(self.config), 0, "a folder where the file should be")

    def test_a_thickness_that_is_not_a_number_is_not_used(self) -> None:
        self.write(APPLETS_FILE, APPLETS)
        self.write(VIEWS_FILE, VIEWS.replace("thickness=32", "thickness=big"))
        self.assertEqual(top_panel_thickness(self.config), 0)

    def test_an_absurd_thickness_is_clamped(self) -> None:
        self.write(APPLETS_FILE, APPLETS)
        self.write(VIEWS_FILE, VIEWS.replace("thickness=32", "thickness=900"))
        self.assertEqual(top_panel_thickness(self.config), 300)

    def test_the_read_never_writes(self) -> None:
        self.write(APPLETS_FILE, APPLETS)
        self.write(VIEWS_FILE, VIEWS)
        before = sorted(os.listdir(self.config))
        top_panel_thickness(self.config)
        self.assertEqual(sorted(os.listdir(self.config)), before)


class EnvironmentTests(ConfigFixture):
    def test_the_env_override_wins_and_zero_means_flush(self) -> None:
        self.write(APPLETS_FILE, APPLETS)
        self.write(VIEWS_FILE, VIEWS)
        self.assertEqual(island_top({"KDE_AGENT_ISLAND_TOP": "0"}, self.config), 0)
        self.assertEqual(island_top({"KDE_AGENT_ISLAND_TOP": " 48 "}, self.config), 48)
        self.assertEqual(island_top({}, self.config), 32, "no override: the panel's thickness")

    def test_an_override_that_is_not_a_whole_number_is_ignored(self) -> None:
        self.write(APPLETS_FILE, APPLETS)
        self.write(VIEWS_FILE, VIEWS)
        for raw in ("", "-4", "tall", "1.5"):
            self.assertEqual(island_top({"KDE_AGENT_ISLAND_TOP": raw}, self.config), 32, raw)

    def test_the_config_folder_follows_xdg(self) -> None:
        self.assertEqual(config_home({"XDG_CONFIG_HOME": "/x/cfg"}, "/home/a"), "/x/cfg")
        self.assertEqual(config_home({}, "/home/a"), "/home/a/.config")


class RefreshTests(unittest.TestCase):
    def test_the_offset_is_read_first_and_then_every_thirty_seconds(self) -> None:
        calls = []

        def read() -> int:
            calls.append(1)
            return 32 if len(calls) == 1 else 40

        offset = TopOffset(read)
        self.assertEqual(offset.refresh(100.0), 32)
        self.assertEqual(offset.refresh(100.0 + REFRESH_S - 1), 32, "not yet due")
        self.assertEqual(len(calls), 1)
        self.assertEqual(offset.refresh(100.0 + REFRESH_S), 32, "due after 30 s: the new panel starts to ease in")
        self.assertTrue(offset.moving)
        self.assertEqual(len(calls), 2)
        self.assertEqual(offset.refresh(100.0 + REFRESH_S + AFTER_MOVE), 40, "and has arrived after MOVE_S")
        self.assertFalse(offset.moving)

    def test_a_failing_read_is_zero(self) -> None:
        def broken() -> int:
            raise OSError("gone")

        offset = TopOffset(broken)
        self.assertEqual(offset.refresh(0.0), 0)

    def test_a_negative_value_is_zero(self) -> None:
        self.assertEqual(TopOffset(lambda: -5).refresh(0.0), 0)


class FixedAndWatchedTests(ConfigFixture):
    def test_the_fixed_offset_is_the_env_value_or_none(self) -> None:
        self.assertEqual(fixed_top({"KDE_AGENT_ISLAND_TOP": "0"}), 0)
        self.assertEqual(fixed_top({"KDE_AGENT_ISLAND_TOP": " 48 "}), 48)
        self.assertIsNone(fixed_top({}))
        for raw in ("", "-4", "tall", "1.5"):
            self.assertIsNone(fixed_top({"KDE_AGENT_ISLAND_TOP": raw}), raw)

    def test_the_watched_files_are_the_two_plasma_files(self) -> None:
        self.assertEqual(config_files("/cfg"), ("/cfg/" + APPLETS_FILE, "/cfg/" + VIEWS_FILE))

    def test_a_changed_panel_is_read_at_once_after_invalidate(self) -> None:
        values = [32]
        offset = TopOffset(lambda: values[0])
        self.assertEqual(offset.refresh(0.0), 32)
        values[0] = 40
        self.assertEqual(offset.refresh(1.0), 32, "not due: the panel is not read again")
        offset.invalidate()
        self.assertEqual(offset.refresh(1.0), 32, "read now: the move starts")
        self.assertTrue(offset.moving)
        self.assertEqual(offset.refresh(1.0 + AFTER_MOVE), 40)


class MoveTests(unittest.TestCase):
    """The offset moves to the top edge while a full-screen window is active, and back when it is not."""

    def test_a_full_screen_window_moves_the_island_to_the_top_edge_and_back(self) -> None:
        offset = TopOffset(lambda: 32)
        self.assertEqual(offset.refresh(0.0), 32)
        self.assertEqual(offset.refresh(1.0, fullscreen=True), 32, "the move starts at this frame")
        self.assertTrue(offset.moving)
        self.assertEqual(offset.refresh(1.0 + AFTER_MOVE, fullscreen=True), 0)
        self.assertFalse(offset.moving)
        self.assertEqual(offset.refresh(5.0, fullscreen=False), 0, "back below the panel: the move starts")
        self.assertEqual(offset.refresh(5.0 + AFTER_MOVE, fullscreen=False), 32)
        self.assertFalse(offset.moving)

    def test_the_move_eases_out_and_only_goes_one_way(self) -> None:
        offset = TopOffset(lambda: 32)
        offset.refresh(0.0)
        samples = [offset.refresh(10.0 + MOVE_S * step / 10, fullscreen=True) for step in range(10)]
        samples.append(offset.refresh(10.0 + AFTER_MOVE, fullscreen=True))
        self.assertEqual(samples[0], 32)
        self.assertEqual(samples[-1], 0)
        self.assertEqual(samples, sorted(samples, reverse=True), "it only moves up the screen")
        self.assertLess(samples[5], 16, "ease-out: more than half of the way at the half time")
        self.assertTrue(0 < samples[1] < 32, "the first step is part of the way")

    def test_a_fixed_offset_never_moves_for_a_full_screen_window(self) -> None:
        offset = TopOffset(lambda: 48, moves=False)
        self.assertEqual(offset.refresh(0.0), 48)
        self.assertEqual(offset.refresh(1.0, fullscreen=True), 48)
        self.assertFalse(offset.moving)

    def test_the_reported_panel_moves_the_island_with_it(self) -> None:
        offset = TopOffset(lambda: 32)
        self.assertEqual(offset.refresh(0.0, shown=0), 0, "the panel is hidden: the island sits at the top edge")
        self.assertEqual(offset.refresh(1.0, shown=32), 0, "the panel shows: the move starts at this frame")
        self.assertTrue(offset.moving)
        self.assertEqual(offset.refresh(1.0 + AFTER_MOVE, shown=32), 32, "under the panel within MOVE_S")
        self.assertEqual(offset.refresh(2.0, shown=0), 32)
        self.assertEqual(offset.refresh(2.0 + AFTER_MOVE, shown=0), 0, "back up when it hides")

    def test_the_report_wins_over_the_config_and_full_screen_wins_over_both(self) -> None:
        offset = TopOffset(lambda: 44)
        self.assertEqual(offset.refresh(0.0, shown=32), 32)
        offset.refresh(1.0, fullscreen=True, shown=32)
        self.assertEqual(offset.refresh(1.0 + AFTER_MOVE, fullscreen=True, shown=32), 0)

    def test_a_fixed_offset_ignores_the_reported_panel(self) -> None:
        offset = TopOffset(lambda: 48, moves=False)
        self.assertEqual(offset.refresh(0.0, shown=0), 48)

    def test_the_first_value_is_not_eased_from_zero(self) -> None:
        offset = TopOffset(lambda: 32)
        self.assertEqual(offset.refresh(0.0, fullscreen=False), 32, "at start-up the island is where it belongs")
        self.assertFalse(offset.moving)


if __name__ == "__main__":
    unittest.main()
