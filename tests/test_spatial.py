import unittest
from unittest import mock

from conso_beep import spatial, spatial_linux


class SpatialTest(unittest.TestCase):
    def test_compute_monitor_pan_layouts(self):
        self.assertEqual(spatial.compute_monitor_pan([(1, 0, 0, 1920, 1080)], 1), (0.0, 1, 1))

        side_by_side = [(1, -1920, 0, 0, 1080), (2, 0, 0, 1920, 1080), (3, 1920, 0, 3840, 1080)]
        self.assertEqual(spatial.compute_monitor_pan(side_by_side, 1), (-0.6, 1, 3))
        self.assertEqual(spatial.compute_monitor_pan(side_by_side, 2), (0.0, 2, 3))
        self.assertEqual(spatial.compute_monitor_pan(side_by_side, 3), (0.6, 3, 3))

        stacked = [(1, 0, 0, 1920, 1080), (2, 0, 1080, 3440, 2520)]
        self.assertEqual(spatial.compute_monitor_pan(stacked, 1), (0.0, 1, 1))
        self.assertEqual(spatial.compute_monitor_pan(stacked, 2), (0.0, 1, 1))

    def test_pick_best_window(self):
        candidates = [(10, "README.md - foo - Visual Studio Code"), (20, "index.ts - bar - Visual Studio Code")]
        self.assertEqual(spatial.pick_best_window(candidates, "C:/work/foo"), 10)
        tie = [(10, "foo - Code"), (20, "foo - Code")]
        self.assertIsNone(spatial.pick_best_window(tie, "C:/work/foo"))

    def test_resolve_spatial_values(self):
        self.assertEqual(spatial.resolve_spatial_values(-0.6, 0, True, "monitor 1/3"), (-0.6, 0.0, 0, "monitor 1/3"))
        self.assertEqual(spatial.resolve_spatial_values(0.0, -2, False), (-1.0, 0.85, 2, "desktop -2"))
        self.assertEqual(spatial.resolve_spatial_values(0.3, None, False), (0.3, 0.70, 1, "other desktop"))

    def test_detect_spatial_forwards_lineage_and_term_and_falls_back(self):
        with (
            mock.patch.object(spatial.sys, "platform", "linux"),
            mock.patch.object(spatial_linux, "detect", return_value=(0.5, 0.0, 0, "ok")) as detect,
        ):
            self.assertEqual(spatial.detect_spatial("/x", lineage=[42, 7], term="vscode"), (0.5, 0.0, 0, "ok"))
        detect.assert_called_once_with("/x", parents=None, lineage=[42, 7], term="vscode")

        with (
            mock.patch.object(spatial.sys, "platform", "linux"),
            mock.patch.object(spatial_linux, "detect", side_effect=OSError),
        ):
            self.assertEqual(spatial.detect_spatial("/x"), (0.0, 0.0, 0, "fallback"))
