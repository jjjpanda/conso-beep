import ctypes
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

from conso_beep import hostwin, spatial, spatial_linux, spatial_mac, spatial_win, x11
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


class TestSpatialDurability(unittest.TestCase):
    def test_detect_spatial_falls_back_to_one_off_when_busy_and_reuses_worker(self):
        started = threading.Event()
        release = threading.Event()
        worker = spatial._SpatialWorker()
        worker_ids: list[int] = []
        fast_ids: list[int] = []

        def slow_detect(*_args, **_kwargs):
            worker_ids.append(threading.get_ident())
            started.set()
            release.wait(timeout=2.0)
            return (0.3, 0.0, 0, "ok")

        def fast_detect(*_args, **_kwargs):
            fast_ids.append(threading.get_ident())
            return (-0.3, 0.0, 0, "fast")

        try:
            with (
                patch.object(spatial, "_worker", worker),
                patch.object(spatial, "DETECT_TIMEOUT_S", 0.05),
                patch.object(spatial, "_detect", side_effect=slow_detect),
            ):
                res1 = spatial.detect_spatial("/tmp/a")
                self.assertEqual(res1, (0.0, 0.0, 0, "timeout"))
                self.assertTrue(started.wait(timeout=1.0))

            with (
                patch.object(spatial, "_worker", worker),
                patch.object(spatial, "_detect", side_effect=fast_detect),
            ):
                res2 = spatial.detect_spatial("/tmp/b")
                res3 = spatial.detect_spatial("/tmp/c")
                self.assertEqual(res2, (-0.3, 0.0, 0, "fast"))
                self.assertEqual(res3, (-0.3, 0.0, 0, "fast"))
                self.assertEqual(len(fast_ids), 2)
                self.assertNotIn(worker_ids[0], fast_ids)
        finally:
            release.set()

        for _ in range(100):
            if not worker._busy:
                break
            threading.Event().wait(0.01)

        with (
            patch.object(spatial, "_worker", worker),
            patch.object(spatial, "_detect", side_effect=fast_detect),
        ):
            res4 = spatial.detect_spatial("/tmp/d")
            self.assertEqual(res4, (-0.3, 0.0, 0, "fast"))

        self.assertEqual(len(fast_ids), 3)
        self.assertEqual(fast_ids[2], worker_ids[0])

    def test_detect_spatial_caps_total_threads_at_two(self):
        started1 = threading.Event()
        release1 = threading.Event()
        started2 = threading.Event()
        release2 = threading.Event()
        worker = spatial._SpatialWorker()
        ids1: list[int] = []
        ids2: list[int] = []
        ids3: list[int] = []
        ids4: list[int] = []

        def hang1(*_args, **_kwargs):
            ids1.append(threading.get_ident())
            started1.set()
            release1.wait(timeout=2.0)
            return (0.1, 0.0, 0, "ok1")

        def hang2(*_args, **_kwargs):
            ids2.append(threading.get_ident())
            started2.set()
            release2.wait(timeout=2.0)
            return (0.2, 0.0, 0, "ok2")

        def unexpected(*_args, **_kwargs):
            ids3.append(threading.get_ident())
            return (0.3, 0.0, 0, "ok3")

        def fast_detect(*_args, **_kwargs):
            ids4.append(threading.get_ident())
            return (-0.3, 0.0, 0, "fast")

        try:
            with (
                patch.object(spatial, "_worker", worker),
                patch.object(spatial, "DETECT_TIMEOUT_S", 0.05),
                patch.object(spatial, "_detect", side_effect=hang1),
            ):
                self.assertEqual(spatial.detect_spatial("/tmp/a"), (0.0, 0.0, 0, "timeout"))
                self.assertTrue(started1.wait(timeout=1.0))

            with (
                patch.object(spatial, "_worker", worker),
                patch.object(spatial, "DETECT_TIMEOUT_S", 0.05),
                patch.object(spatial, "_detect", side_effect=hang2),
            ):
                self.assertEqual(spatial.detect_spatial("/tmp/b"), (0.0, 0.0, 0, "timeout"))
                self.assertTrue(started2.wait(timeout=1.0))
                self.assertNotEqual(ids2[0], ids1[0])

            with (
                patch.object(spatial, "_worker", worker),
                patch.object(spatial, "DETECT_TIMEOUT_S", 0.05),
                patch.object(spatial, "_detect", side_effect=unexpected),
            ):
                self.assertEqual(spatial.detect_spatial("/tmp/c"), (0.0, 0.0, 0, "timeout"))
                self.assertEqual(ids3, [])

            release2.set()
            for _ in range(100):
                if worker._overflow == 0:
                    break
                threading.Event().wait(0.01)
            self.assertEqual(worker._overflow, 0)

            with (
                patch.object(spatial, "_worker", worker),
                patch.object(spatial, "_detect", side_effect=fast_detect),
            ):
                self.assertEqual(spatial.detect_spatial("/tmp/d"), (-0.3, 0.0, 0, "fast"))
                self.assertEqual(len(ids4), 1)
                self.assertNotEqual(ids4[0], ids1[0])
        finally:
            release2.set()
            release1.set()

    def test_mac_window_spaces_unavailable_keeps_monitor_pan(self):
        windows = [
            {
                "kCGWindowNumber": 10,
                "kCGWindowOwnerPID": 100,
                "kCGWindowOwnerName": "Terminal",
                "kCGWindowName": "shell",
                "kCGWindowIsOnscreen": False,
                "kCGWindowLayer": 0,
                "kCGWindowAlpha": 1.0,
                "kCGWindowBounds": {"X": 1920, "Y": 0, "Width": 800, "Height": 600},
            }
        ]
        displays = [(1, 0, 0, 1920, 1080), (2, 1920, 0, 3840, 1080)]
        with (
            patch("conso_beep.spatial_mac.macos.window_list", return_value=windows),
            patch("conso_beep.spatial_mac.macos.window_spaces", return_value=None),
            patch("conso_beep.spatial_mac.macos.displays", return_value=displays),
            patch("conso_beep.spatial_mac.macos.managed_spaces", return_value=[]),
            patch("conso_beep.spatial_mac.macos.tab_groups", return_value=[]),
        ):
            pan, muffle, ticks, label = spatial_mac.detect("/tmp", lineage=[100])

        self.assertEqual(pan, spatial.MONITOR_PAN_WIDTH)
        self.assertEqual(muffle, 0.0)
        self.assertEqual(ticks, 0)
        self.assertNotIn("background tab", label)

    def test_xlib_calls_xinitthreads(self):
        fake_lib = MagicMock()
        x11.xlib.cache_clear()
        try:
            with patch.object(ctypes, "CDLL", return_value=fake_lib):
                x11.xlib()
            fake_lib.XInitThreads.assert_called_once_with()
        finally:
            x11.xlib.cache_clear()

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_win_read_session_current_prefers_active_session(self):
        import uuid

        sid_guid = uuid.UUID("11111111-1111-1111-1111-111111111111")
        first_guid = uuid.UUID("22222222-2222-2222-2222-222222222222")
        fake_key = MagicMock()
        fake_key.__enter__.return_value = fake_key
        with (
            patch("conso_beep.spatial_win.winreg.OpenKey", return_value=fake_key),
            patch.object(spatial_win, "_current_session_id", return_value=7),
            patch.object(spatial_win, "_read_session_guid", return_value=sid_guid) as read_sid,
            patch.object(spatial_win, "_first_session_guid", return_value=first_guid) as read_first,
        ):
            result = spatial_win._read_session_current()

        self.assertEqual(result, sid_guid)
        read_sid.assert_called_once_with(fake_key, "7")
        read_first.assert_not_called()
