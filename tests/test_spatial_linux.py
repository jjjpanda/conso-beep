import unittest
from unittest import mock

from conso_beep import hostwin, spatial, spatial_linux

SIDE_BY_SIDE = [("L", 0, 0, 1920, 1080), ("R", 1920, 0, 3840, 1080)]


class LinuxBackendTest(unittest.TestCase):
    def test_desktop_delta(self):
        self.assertEqual(spatial_linux.desktop_delta(2, 2), (0, True))
        self.assertEqual(spatial_linux.desktop_delta(spatial_linux.STICKY_DESKTOP, 0), (0, True))
        self.assertEqual(spatial_linux.desktop_delta(2**64 - 1, 0), (0, True))
        self.assertEqual(spatial_linux.desktop_delta(0, 2), (-2, False))
        self.assertEqual(spatial_linux.desktop_delta(5, 1, {5}), (0, True))
        self.assertEqual(spatial_linux.desktop_delta(-98, 1), (None, False))
        self.assertEqual(spatial_linux.desktop_delta(2, -1337), (None, False))
        self.assertEqual(spatial_linux.desktop_delta(None, 1), (None, None))

    def detect_sway(self, window, workspaces):
        name, num = window
        tree = {
            "type": "root",
            "nodes": [
                {
                    "type": "output",
                    "name": "R",
                    "nodes": [
                        {
                            "type": "workspace",
                            "name": name,
                            "num": num,
                            "nodes": [{"id": 11, "pid": 30, "app_id": "foot", "name": "foo"}],
                        }
                    ],
                }
            ],
        }
        outputs = [
            {"name": n, "active": True, "rect": {"x": left, "y": t, "width": r - left, "height": b - t}}
            for n, left, t, r, b in SIDE_BY_SIDE
        ]
        replies = {
            "get_tree": tree,
            "get_outputs": outputs,
            "get_workspaces": [{"name": n, "num": k, "focused": f, "visible": v} for n, k, f, v in workspaces],
        }
        with (
            mock.patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-1", "SWAYSOCK": "/s"}),
            mock.patch.object(spatial_linux, "_ipc", side_effect=lambda *cmd: replies[cmd[-1]]),
            mock.patch.object(hostwin, "parent_map", return_value={}),
        ):
            return spatial_linux.detect("/work/foo")

    def test_sway(self):
        numbered = [("1", 1, True, True), ("3", 3, False, False)]
        self.assertEqual(self.detect_sway(("3", 3), numbered), (1.0, 0.85, 2, "desktop +2"))

    def test_sway_named_workspaces(self):
        named = [("web", -1, True, True), ("chat", -1, False, False), ("mail", -1, False, True)]
        self.assertEqual(self.detect_sway(("chat", -1), named), (0.6, 0.70, 1, "other desktop"))
        self.assertEqual(self.detect_sway(("mail", -1), named), (0.6, 0.0, 0, "monitor 2/2"))

    def test_hyprland(self):
        clients = [
            {"address": "0xa", "pid": 30, "class": "kitty", "title": "foo", "monitor": 0, "workspace": {"id": 2}}
        ]
        monitors = [
            {
                "id": 0,
                "x": 0,
                "y": 0,
                "width": 3840,
                "height": 2160,
                "scale": 2.0,
                "activeWorkspace": {"id": 2},
                "focused": True,
            },
            {"id": 1, "x": 1920, "y": 0, "width": 1920, "height": 1080, "activeWorkspace": {"id": 5}},
        ]
        replies = {"clients": clients, "monitors": monitors}
        env = {"WAYLAND_DISPLAY": "wayland-1", "SWAYSOCK": "", "HYPRLAND_INSTANCE_SIGNATURE": "x"}
        with (
            mock.patch.dict("os.environ", env),
            mock.patch.object(spatial_linux, "_ipc", side_effect=lambda *cmd: replies[cmd[-1]]),
            mock.patch.object(hostwin, "parent_map", return_value={}),
        ):
            self.assertEqual(spatial_linux.detect("/work/foo"), (-0.6, 0.0, 0, "monitor 1/2"))

    def test_x11(self):
        class FakeDisplay:
            root = 1
            mapped = False
            props = {
                (1, "_NET_CLIENT_LIST"): [7],
                (7, "_NET_WM_PID"): [30],
                (7, "_NET_WM_DESKTOP"): [0],
                (1, "_NET_CURRENT_DESKTOP"): [1],
            }

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                pass

            def cardinals(self, win, name):
                return self.props.get((win, name), [])

            def text(self, _win, name):
                return {"WM_CLASS": "xterm\0XTerm\0", "_NET_WM_NAME": "foo"}.get(name, "")

            def rect(self, _win):
                return (100, 100, 900, 700)

            def viewable(self, _win):
                return self.mapped

            def monitors(self):
                return SIDE_BY_SIDE

        with (
            mock.patch.dict("os.environ", {"WAYLAND_DISPLAY": "", "DISPLAY": ":0"}),
            mock.patch("conso_beep.x11.Display", FakeDisplay),
            mock.patch.object(hostwin, "parent_map", return_value={}),
        ):
            self.assertEqual(spatial_linux.detect("/work/foo"), (-1.0, 0.70, 1, "desktop -1"))
            FakeDisplay.mapped = True
            self.assertEqual(spatial_linux.detect("/work/foo")[:3], (-0.6, 0.0, 0))
            FakeDisplay.mapped = False
            FakeDisplay.props[(7, "_NET_WM_DESKTOP")] = [2**64 - 1]
            self.assertEqual(spatial_linux.detect("/work/foo")[:3], (-0.6, 0.0, 0))

    def test_ipc_calls_fit_detect_timeout(self):
        worst = hostwin.PS_TIMEOUT_S + 3 * spatial_linux.IPC_TIMEOUT_S
        self.assertLess(worst, spatial.DETECT_TIMEOUT_S * 0.9)

    def test_unsupported_wayland_falls_back(self):
        with mock.patch.dict(
            "os.environ", {"WAYLAND_DISPLAY": "wayland-0", "SWAYSOCK": "", "HYPRLAND_INSTANCE_SIGNATURE": ""}
        ):
            self.assertEqual(spatial_linux.detect(None)[:3], (0.0, 0.0, 0))
