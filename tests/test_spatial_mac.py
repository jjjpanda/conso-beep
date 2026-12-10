import os
import sys
import unittest
from unittest import mock

from conso_beep import hostwin, macos, spatial_mac

SIDE_BY_SIDE = [("L", 0, 0, 1920, 1080), ("R", 1920, 0, 3840, 1080)]


class MacBackendTest(unittest.TestCase):
    SPACES = [
        {"Current Space": {"id64": 3}, "Spaces": [{"id64": 3}, {"id64": 4}, {"id64": 9}]},
        {"Current Space": {"ManagedSpaceID": 7}, "Spaces": [{"ManagedSpaceID": 7}]},
    ]

    @unittest.skipUnless(sys.platform == "darwin", "macOS proc_pidinfo")
    def test_parent_pid_matches_getppid(self):
        self.assertEqual(macos.parent_pid(os.getpid()), os.getppid())

    def test_space_delta(self):
        self.assertEqual(spatial_mac.space_delta(self.SPACES, [3]), (0, True))
        self.assertEqual(spatial_mac.space_delta(self.SPACES, [9]), (2, False))
        self.assertEqual(spatial_mac.space_delta(self.SPACES, [7]), (0, True))
        self.assertEqual(spatial_mac.space_delta(self.SPACES, [55]), (None, None))

    def test_detect_pans_right_and_muffles_other_space(self):
        window = {
            "kCGWindowNumber": 8,
            "kCGWindowOwnerPID": 30,
            "kCGWindowOwnerName": "Terminal",
            "kCGWindowLayer": 0,
            "kCGWindowBounds": {"X": 2000, "Y": 10, "Width": 800, "Height": 600},
        }
        tiny = dict(window, kCGWindowNumber=9, kCGWindowBounds={"X": 0, "Y": 0, "Width": 10, "Height": 10})
        with (
            mock.patch("conso_beep.macos.window_list", return_value=[tiny, window]),
            mock.patch("conso_beep.macos.displays", return_value=SIDE_BY_SIDE),
            mock.patch("conso_beep.macos.managed_spaces", return_value=self.SPACES),
            mock.patch("conso_beep.macos.window_spaces", return_value=[4]) as spaces,
            mock.patch("conso_beep.macos.tab_groups", return_value=[]),
            mock.patch.object(hostwin, "parent_map", return_value={}),
        ):
            self.assertEqual(spatial_mac.detect("/x"), (1.0, 0.70, 1, "desktop +1"))
        spaces.assert_called_once_with(8)

    def test_detect_merged_tabs(self):
        titles = ["notes", "fode", "marketing", "discovery"]
        tabs = [
            {
                "kCGWindowNumber": 20 + i,
                "kCGWindowOwnerPID": 30,
                "kCGWindowOwnerName": "Cursor",
                "kCGWindowName": t,
                "kCGWindowLayer": 0,
                "kCGWindowBounds": {"X": 2000, "Y": 0, "Width": 900, "Height": 700},
            }
            for i, t in enumerate(titles)
        ]
        tabs[0].update(kCGWindowIsOnscreen=True, kCGWindowBounds={"X": 100, "Y": 100, "Width": 800, "Height": 600})
        groups = mock.Mock(return_value=[["other"], titles])

        def detect(cwd, front_space: int | None = 3):
            with (
                mock.patch("conso_beep.macos.window_list", return_value=tabs),
                mock.patch("conso_beep.macos.displays", return_value=SIDE_BY_SIDE),
                mock.patch("conso_beep.macos.managed_spaces", return_value=self.SPACES),
                mock.patch(
                    "conso_beep.macos.window_spaces",
                    side_effect=lambda wid: [front_space] if wid == 20 and front_space else [],
                ),
                mock.patch("conso_beep.macos.tab_groups", groups),
                mock.patch.object(hostwin, "parent_map", return_value={}),
                mock.patch.dict("os.environ", {"TERM_PROGRAM": "vscode"}),
            ):
                return spatial_mac.detect(cwd)

        self.assertEqual(detect("/w/notes"), (-1.0, 0.0, 0, "monitor 1/2, tab 1/4 [notes]"))
        for i, (title, pan) in enumerate(zip(titles[1:], (-0.7333, -0.4667, -0.2), strict=True), 2):
            p, muffle, ticks, label = detect(f"/w/{title}")
            self.assertAlmostEqual(p, pan, places=3)
            self.assertEqual((muffle, ticks, label), (0.70, 1, f"background tab, tab {i}/4 [{title}]"))
        self.assertEqual(detect("/w/fode", front_space=9), (1.0, 0.85, 2, "desktop +2 [fode]"))
        self.assertEqual(detect("/w/discovery", front_space=55)[1:], (0.70, 1, "background tab, tab 4/4 [discovery]"))
        self.assertEqual(detect("/w/fode", front_space=None)[1:], (0.70, 1, "background tab, tab 2/4 [fode]"))
        tabs[0].pop("kCGWindowIsOnscreen")
        self.assertEqual(detect("/w/notes", front_space=4), (1.0, 0.70, 1, "desktop +1 [notes]"))
        self.assertEqual(detect("/w/fode", front_space=4), (1.0, 0.70, 1, "desktop +1 [fode]"))
        tabs[0]["kCGWindowIsOnscreen"] = True
        groups.side_effect = OSError
        self.assertEqual(detect("/w/notes"), (-0.6, 0.0, 0, "monitor 1/2 [notes]"))
