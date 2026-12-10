import unittest

from conso_beep import hostwin, spatial, spatial_linux, spatial_mac
from conso_beep.constants import MAX_TICKS


class TestComputeMonitorPan(unittest.TestCase):
    def test_empty_and_single_monitor(self):
        self.assertEqual(spatial.compute_monitor_pan([], 1), (0.0, 1, 1))
        self.assertEqual(spatial.compute_monitor_pan([(1, 0, 0, 1920, 1080)], 1), (0.0, 1, 1))
        self.assertEqual(spatial.compute_monitor_pan([(1, 0, 0, 1920, 1080)], 999), (0.0, 1, 1))

    def test_multi_column_monitors(self):
        two = [(1, 0, 0, 1920, 1080), (2, 1920, 0, 3840, 1080)]
        self.assertEqual(spatial.compute_monitor_pan(two, 1), (-spatial.MONITOR_PAN_WIDTH, 1, 2))
        self.assertEqual(spatial.compute_monitor_pan(two, 2), (spatial.MONITOR_PAN_WIDTH, 2, 2))

        three = [(2, 1920, 0, 3840, 1080), (3, 3840, 0, 5760, 1080), (1, 0, 0, 1920, 1080)]
        pan_l, col_l, tot_l = spatial.compute_monitor_pan(three, 1)
        pan_m, col_m, tot_m = spatial.compute_monitor_pan(three, 2)
        pan_r, col_r, tot_r = spatial.compute_monitor_pan(three, 3)
        self.assertAlmostEqual(pan_l, -spatial.MONITOR_PAN_WIDTH)
        self.assertEqual((col_l, tot_l), (1, 3))
        self.assertAlmostEqual(pan_m, 0.0)
        self.assertEqual((col_m, tot_m), (2, 3))
        self.assertAlmostEqual(pan_r, spatial.MONITOR_PAN_WIDTH)
        self.assertEqual((col_r, tot_r), (3, 3))

    def test_stacked_vertical_monitors(self):
        stacked_only = [(1, 0, 0, 1920, 1080), (2, 0, 1080, 1920, 2160)]
        self.assertEqual(spatial.compute_monitor_pan(stacked_only, 1), (0.0, 1, 1))
        self.assertEqual(spatial.compute_monitor_pan(stacked_only, 2), (0.0, 1, 1))

        stacked_plus_right = [
            (1, 0, 0, 1920, 1080),
            (2, 0, 1080, 1920, 2160),
            (3, 1920, 0, 3840, 1080),
        ]
        self.assertEqual(spatial.compute_monitor_pan(stacked_plus_right, 1), (-spatial.MONITOR_PAN_WIDTH, 1, 2))
        self.assertEqual(spatial.compute_monitor_pan(stacked_plus_right, 2), (-spatial.MONITOR_PAN_WIDTH, 1, 2))
        self.assertEqual(spatial.compute_monitor_pan(stacked_plus_right, 3), (spatial.MONITOR_PAN_WIDTH, 2, 2))


class TestPickBestWindow(unittest.TestCase):
    def test_single_and_empty_candidates(self):
        self.assertEqual(spatial.pick_best_window([(42, "shell")], None), 42)
        self.assertIsNone(spatial.pick_best_window([], "/home/user/conso-beep"))
        self.assertIsNone(spatial.pick_best_window([(1, "a"), (2, "b")], None))

    def test_cwd_segment_match_and_tie(self):
        candidates = [(1, "other - bash"), (2, "conso-beep (Workspace) - Visual Studio Code")]
        self.assertEqual(spatial.pick_best_window(candidates, "/home/user/projects/conso-beep"), 2)

        tied = [(1, "conso-beep - Terminal"), (2, "conso-beep - Code")]
        self.assertIsNone(spatial.pick_best_window(tied, "/home/user/projects/conso-beep"))


class TestResolveSpatialValues(unittest.TestCase):
    def test_on_current_and_off_desktop(self):
        self.assertEqual(spatial.resolve_spatial_values(0.3, 0, True, "monitor 2/2"), (0.3, 0.0, 0, "monitor 2/2"))
        self.assertEqual(
            spatial.resolve_spatial_values(0.0, -2, False),
            (-1.0, spatial.BACKGROUND_MUFFLE + 0.15, 2, "desktop -2"),
        )
        self.assertEqual(
            spatial.resolve_spatial_values(0.0, 5, False),
            (1.0, 1.0, MAX_TICKS, "desktop +5"),
        )
        self.assertEqual(
            spatial.resolve_spatial_values(-0.6, None, False),
            (-0.6, spatial.BACKGROUND_MUFFLE, 1, "other desktop"),
        )


class TestHostwin(unittest.TestCase):
    def test_ancestor_chain(self):
        parents = {100: 50, 50: 10, 10: 1}
        self.assertEqual(hostwin.ancestor_chain(100, parents), [100, 50, 10])
        self.assertEqual(hostwin.ancestor_chain(10, {10: 20, 20: 10}), [10, 20])
        self.assertEqual(hostwin.ancestor_chain(99, {}), [])

    def test_find_host_lineage_hint_and_fallback(self):
        windows = [
            (1, 999, "Code", "other"),
            (2, 50, "wezterm-gui", "work"),
            (3, 888, "CASCADIA_HOSTING_WINDOW_CLASS", "PowerShell"),
        ]
        parents = {100: 50, 50: 1}
        self.assertEqual(hostwin.find_host(windows, "/tmp/other", pid=100, parents=parents, term="vscode"), 2)

        self.assertEqual(
            hostwin.find_host(windows, "/tmp/conso-beep", lineage=[777], term="windows_terminal"),
            3,
        )

        fallback_windows = [(10, 501, "customterm", "conso-beep"), (11, 502, "customterm", "notes")]
        self.assertEqual(
            hostwin.find_host(fallback_windows, "/tmp/conso-beep", lineage=[777], term="unknown_term"),
            10,
        )


class TestSpatialBackends(unittest.TestCase):
    def test_linux_desktop_delta(self):
        self.assertEqual(spatial_linux.desktop_delta(None, 1), (None, None))
        self.assertEqual(spatial_linux.desktop_delta(1, None), (None, None))
        self.assertEqual(spatial_linux.desktop_delta(1, 1), (0, True))
        self.assertEqual(spatial_linux.desktop_delta(spatial_linux.STICKY_DESKTOP, 1), (0, True))
        self.assertEqual(spatial_linux.desktop_delta(2, 0, visible={2}), (0, True))
        self.assertEqual(spatial_linux.desktop_delta(3, 1), (2, False))
        self.assertEqual(spatial_linux.desktop_delta(0, 2), (-2, False))
        self.assertEqual(spatial_linux.desktop_delta(-1, 1), (None, False))

    def test_linux_sway_delta(self):
        focused = {"name": "1", "num": 1}
        self.assertEqual(spatial_linux.sway_delta(None, focused, set()), (None, None))
        self.assertEqual(spatial_linux.sway_delta(("1", 1), None, set()), (None, None))
        self.assertEqual(spatial_linux.sway_delta(("1", 1), focused, set()), (0, True))
        self.assertEqual(spatial_linux.sway_delta(("2", 2), focused, {"2"}), (0, True))
        self.assertEqual(spatial_linux.sway_delta(("4", 4), focused, set()), (3, False))
        self.assertEqual(spatial_linux.sway_delta(("scratch", -1), focused, set()), (None, False))

    def test_mac_space_delta(self):
        displays = [
            {
                "Current Space": {"id64": 10},
                "Spaces": [{"id64": 10}, {"id64": 20}, {"ManagedSpaceID": 30}],
            }
        ]
        self.assertEqual(spatial_mac.space_delta(displays, [10]), (0, True))
        self.assertEqual(spatial_mac.space_delta(displays, [30]), (2, False))
        self.assertEqual(spatial_mac.space_delta(displays, [99]), (None, None))
        self.assertEqual(spatial_mac.space_delta([], [10]), (None, None))
