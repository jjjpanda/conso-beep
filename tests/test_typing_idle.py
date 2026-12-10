import contextlib
import fnmatch
import importlib.util
import pathlib
import struct
import sys
import unittest
from unittest import mock

from conso_beep import typing_idle
from conso_beep.typing_idle import required_pause, wait_for_idle


class WaitForIdleTest(unittest.TestCase):
    def run_wait(self, idle, cancelled=lambda: False, since=0.0):
        clock = [0.0]

        def sleep(seconds):
            clock[0] += seconds

        with (
            mock.patch.object(typing_idle, "idle_seconds", side_effect=lambda: idle(clock[0])),
            mock.patch("conso_beep.typing_idle.time.monotonic", side_effect=lambda: clock[0]),
            mock.patch("conso_beep.typing_idle.time.sleep", side_effect=sleep),
        ):
            return wait_for_idle(cancelled, since=since), clock[0]

    def test_requires_more_than_2_5_seconds(self):
        ok, now = self.run_wait(lambda t: 2.4 + t)
        self.assertTrue(ok)
        self.assertGreater(2.4 + now, 2.5)
        self.assertLess(now, 0.2)

    def test_new_input_restarts_wait(self):
        ok, now = self.run_wait(lambda t: t if t < 1.0 else t - 1.0)
        self.assertTrue(ok)
        self.assertGreater(now, 1.9)

    def test_pause_shrinks_with_request_age_and_has_a_floor(self):
        for age, pause in (
            (0, 2.5),
            (0.99, 2.5),
            (1, 1.25),
            (2, 0.625),
            (4, 0.15625),
            (5, 0.078125),
            (6, 0.05),
            (600, 0.05),
        ):
            with self.subTest(age=age):
                self.assertEqual(required_pause(age), pause)

    def test_continuous_input_eventually_plays_in_a_small_gap(self):
        ok, now = self.run_wait(lambda t: 0.2)
        self.assertTrue(ok)
        self.assertGreaterEqual(now, 4.0)
        self.assertLess(now, 4.1)

    def test_held_key_plays_after_max_wait(self):
        ok, now = self.run_wait(lambda t: 0.033)
        self.assertTrue(ok)
        self.assertGreaterEqual(now, typing_idle.MAX_WAIT_S)
        self.assertLess(now, typing_idle.MAX_WAIT_S + 0.1)

    def test_queue_age_shortens_wait(self):
        ok, now = self.run_wait(lambda t: 0.0, since=-typing_idle.MAX_WAIT_S)
        self.assertTrue(ok)
        self.assertEqual(now, 0.0)

    def test_cancel_stops_pending_sound(self):
        calls = []
        ok, _ = self.run_wait(lambda t: 0.0, cancelled=lambda: calls.append(1) or len(calls) > 3)
        self.assertFalse(ok)

    def test_unknown_idle_time_does_not_wait(self):
        with mock.patch.object(typing_idle, "idle_seconds", return_value=None):
            self.assertTrue(wait_for_idle())

    @unittest.skipUnless(sys.platform == "win32", "Windows input timing")
    def test_windows_reports_idle_time(self):
        idle = typing_idle._windows_idle_seconds()()
        self.assertIsNotNone(idle)
        assert idle is not None
        self.assertGreaterEqual(idle, 0.0)

    def test_missing_native_library_disables_wait(self):
        with (
            mock.patch.object(typing_idle.sys, "platform", "darwin"),
            mock.patch("conso_beep.macos.idle_seconds", side_effect=OSError),
        ):
            self.assertIsNone(typing_idle._platform_idle_seconds()())

    def linux_idle_source(self, env):
        with (
            mock.patch.object(typing_idle.sys, "platform", "linux"),
            mock.patch.dict(typing_idle.os.environ, env, clear=True),
            mock.patch("conso_beep.x11.idle_seconds", return_value=1.0) as x11_idle,
            mock.patch.object(typing_idle, "_evdev_idle_seconds", return_value="evdev") as evdev,
        ):
            return typing_idle._platform_idle_seconds(), x11_idle, evdev

    def test_linux_x11_session_uses_screensaver_idle(self):
        source, x11_idle, evdev = self.linux_idle_source({"DISPLAY": ":0"})
        self.assertIs(source, x11_idle)
        evdev.assert_not_called()

    def test_linux_wayland_sessions_use_evdev(self):
        for env in ({"WAYLAND_DISPLAY": "wayland-0"}, {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}, {}):
            with self.subTest(env=env):
                source, x11_idle, evdev = self.linux_idle_source(env)
                self.assertEqual(source, "evdev")
                x11_idle.assert_not_called()

    def test_linux_x11_without_libxss_disables_wait(self):
        with (
            mock.patch.object(typing_idle.sys, "platform", "linux"),
            mock.patch.dict(typing_idle.os.environ, {"DISPLAY": ":0"}, clear=True),
            mock.patch("conso_beep.x11._screensaver", side_effect=OSError("libXss.so.1")),
            mock.patch.object(typing_idle, "_evdev_idle_seconds") as evdev,
        ):
            self.assertIsNone(typing_idle._platform_idle_seconds()())
        evdev.assert_not_called()

    def test_evdev_without_readable_devices(self):
        with (
            mock.patch.object(typing_idle.glob, "glob", return_value=[]),
            mock.patch.object(typing_idle.threading, "Thread"),
        ):
            self.assertIsNone(typing_idle._evdev_idle_seconds()())

    def test_evdev_starts_active(self):
        with (
            mock.patch.object(typing_idle, "_evdev_input_paths", return_value=["/dev/input/event7"]),
            mock.patch.object(typing_idle.os, "open", return_value=99),
            mock.patch.object(typing_idle.os, "O_NONBLOCK", 0, create=True),
            mock.patch.object(typing_idle.threading, "Thread"),
        ):
            idle = typing_idle._evdev_idle_seconds()()
        self.assertIsNotNone(idle)
        assert idle is not None
        self.assertGreaterEqual(idle, 0.0)
        self.assertLess(idle, typing_idle.TYPING_IDLE_S)

    def test_linux_key_watching_is_lazy_until_called(self):
        spec = importlib.util.find_spec("conso_beep.typing_idle")
        assert spec is not None and spec.loader is not None
        for env in ({"WAYLAND_DISPLAY": "wayland-0"}, {"DISPLAY": ":0"}):
            with self.subTest(env=env):
                mod = importlib.util.module_from_spec(spec)
                mod.__package__ = "conso_beep"
                with (
                    mock.patch.object(sys, "platform", "linux"),
                    mock.patch.dict(typing_idle.os.environ, env, clear=True),
                    mock.patch("threading.Thread") as thread,
                    mock.patch("glob.glob", return_value=[]) as glob_fn,
                    mock.patch("conso_beep.x11._screensaver") as screensaver,
                ):
                    spec.loader.exec_module(mod)
                    self.assertIsNone(mod._idle_source)
                    thread.assert_not_called()
                    glob_fn.assert_not_called()
                    screensaver.assert_not_called()

        fake_source = mock.Mock(return_value=1.25)
        with (
            mock.patch.object(typing_idle, "_idle_source", None),
            mock.patch.object(typing_idle, "_platform_idle_seconds", return_value=fake_source) as init,
        ):
            self.assertEqual(typing_idle.idle_seconds(), 1.25)
            self.assertEqual(typing_idle.idle_seconds(), 1.25)
        init.assert_called_once_with()
        self.assertEqual(fake_source.call_count, 2)


class EvdevDiscoveryTest(unittest.TestCase):
    class StopWatching(Exception):
        pass

    def setUp(self):
        self.devices = {}
        self.now = 100.0
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(typing_idle.glob, "glob", side_effect=self.glob))
        stack.enter_context(
            mock.patch.object(pathlib.Path, "read_text", autospec=True, side_effect=self.read_capabilities)
        )
        stack.enter_context(mock.patch.object(typing_idle.os, "O_NONBLOCK", 0, create=True))
        self.opened = stack.enter_context(mock.patch.object(typing_idle.os, "open", side_effect=self.open))
        self.closed = stack.enter_context(mock.patch.object(typing_idle.os, "close"))
        self.read = stack.enter_context(mock.patch.object(typing_idle.os, "read", return_value=b"events"))
        self.thread = stack.enter_context(mock.patch.object(typing_idle.threading, "Thread"))
        stack.enter_context(mock.patch.object(typing_idle.time, "monotonic", side_effect=lambda: self.now))

    def glob(self, pattern):
        # These event nodes have no by-id or by-path aliases, as with Bluetooth.
        return [path for path in self.devices if fnmatch.fnmatch(path, pattern)]

    def read_capabilities(self, path, **_kwargs):
        event = path.parts[-4]
        codes = self.devices[f"/dev/input/{event}"][1]
        bits = sum(1 << code for code in codes)
        word_bits = struct.calcsize("P") * 8
        words = []
        while bits:
            words.append(f"{bits & ((1 << word_bits) - 1):0{word_bits // 4}x}")
            bits >>= word_bits
        return " ".join(reversed(words)) or "0"

    def open(self, path, _flags):
        return self.devices[path][0]

    def run_watcher(self, poll):
        self.assertIsNotNone(self.thread.call_args, "no watcher was started")
        watch = self.thread.call_args.kwargs["target"]
        with mock.patch.object(typing_idle.select, "select", side_effect=poll):
            with self.assertRaises(self.StopWatching):
                watch()

    def test_keyboard_without_udev_links_tracks_input(self):
        self.devices["/dev/input/event7"] = (7, {30, 57})  # KEY_A, KEY_SPACE
        idle = typing_idle._evdev_idle_seconds()
        self.now += 4.0
        self.assertIsNotNone(idle(), "a readable keyboard was not discovered")
        self.assertEqual(idle(), 4.0)

        def poll(fds, *_args):
            self.assertEqual(fds, [7])
            if self.read.called:
                raise self.StopWatching
            return [7], [], []

        self.run_watcher(poll)
        self.assertEqual(idle(), 0.0)
        self.read.assert_called_once_with(7, 4096)

    def test_keyboard_connected_after_empty_startup_is_discovered(self):
        idle = typing_idle._evdev_idle_seconds()
        self.assertIsNone(idle())
        polls = []

        def poll(fds, *_args):
            polls.append(list(fds))
            if len(polls) == 1:
                self.devices["/dev/input/event7"] = (7, {30, 57})
                self.now += typing_idle.RESCAN_S
                return [], [], []
            raise self.StopWatching

        self.run_watcher(poll)
        self.assertEqual(polls, [[], [7]])
        self.assertEqual(idle(), 0.0)

    def test_pointer_devices_are_included_but_gamepads_and_power_buttons_are_not(self):
        self.devices = {
            "/dev/input/event1": (1, {0x110}),  # Mouse left button.
            "/dev/input/event2": (2, {0x145, 0x14A}),  # Touchpad finger/touch.
            "/dev/input/event3": (3, {0x140}),  # Tablet pen.
            "/dev/input/event4": (4, {0x130}),  # Gamepad button.
            "/dev/input/event5": (5, {116}),  # Power button.
        }
        idle = typing_idle._evdev_idle_seconds()
        self.assertIsNotNone(idle())
        self.assertEqual(
            {call.args[0] for call in self.opened.call_args_list},
            {"/dev/input/event1", "/dev/input/event2", "/dev/input/event3"},
        )

    def test_unreadable_keyboard_can_be_discovered_after_access_is_granted(self):
        self.devices["/dev/input/event7"] = (7, {30, 57})
        self.opened.side_effect = PermissionError
        idle = typing_idle._evdev_idle_seconds()
        self.assertIsNone(idle())
        polls = []

        def poll(fds, *_args):
            polls.append(list(fds))
            if len(polls) == 1:
                self.opened.side_effect = self.open
                self.now += typing_idle.RESCAN_S
                return [], [], []
            raise self.StopWatching

        self.run_watcher(poll)
        self.assertEqual(polls, [[], [7]])
        self.assertEqual(idle(), 0.0)

    def test_hotplug_is_scanned_even_while_another_device_is_active(self):
        self.devices["/dev/input/event7"] = (7, {30, 57})
        idle = typing_idle._evdev_idle_seconds()
        polls = []

        def poll(fds, *_args):
            polls.append(set(fds))
            if len(polls) == 1:
                self.devices["/dev/input/event8"] = (8, {0x110})
                self.now += typing_idle.RESCAN_S
                return [7], [], []
            raise self.StopWatching

        self.run_watcher(poll)
        self.assertEqual(polls, [{7}, {7, 8}])
        self.assertEqual(idle(), 0.0)

    def test_disconnected_keyboard_returns_unknown_until_it_reconnects(self):
        self.devices["/dev/input/event7"] = (7, {30, 57})
        idle = typing_idle._evdev_idle_seconds()
        self.read.side_effect = OSError("device disconnected")
        polls = []

        def poll(fds, *_args):
            polls.append(list(fds))
            if len(polls) == 1:
                del self.devices["/dev/input/event7"]
                return [7], [], []
            if len(polls) == 2:
                self.assertIsNone(idle())
                self.devices["/dev/input/event8"] = (8, {30, 57})
                self.now += typing_idle.RESCAN_S
                return [], [], []
            raise self.StopWatching

        self.run_watcher(poll)
        self.assertEqual(polls, [[7], [], [8]])
        self.closed.assert_called_once_with(7)
        self.assertEqual(idle(), 0.0)
