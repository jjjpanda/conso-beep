import sys
import unittest
from unittest import mock

if sys.platform == "win32":
    from conso_beep import spatial_win

    class WinHostWindowTest(unittest.TestCase):
        WINDOWS = [
            (1, 10, "Chrome_WidgetWin_1", "work - Visual Studio Code"),
            (2, 10, "Chrome_WidgetWin_1", "work - Visual Studio Code"),
            (3, 20, "CASCADIA_HOSTING_WINDOW_CLASS", "bash"),
            (4, 30, "Notepad", "foo - Notepad"),
        ]
        PROCS = {10: (1, "Code.exe"), 20: (1, "WindowsTerminal.exe"), 30: (1, "notepad.exe")}

        def find(self, env, parents=None, console=None, pid=99, lineage=None, term=None, console_hwnd=None):
            with (
                mock.patch.object(spatial_win, "_enum_app_windows", return_value=self.WINDOWS),
                mock.patch.object(spatial_win, "snapshot_processes", return_value=self.PROCS),
                mock.patch.object(spatial_win, "_console_host_hwnd", return_value=console) as console_fn,
                mock.patch.object(spatial_win.os, "getpid", return_value=pid),
                mock.patch.dict(spatial_win.os.environ, env, clear=True),
            ):
                self._console_fn = console_fn
                return spatial_win._find_host_hwnd(
                    "C:/work/foo",
                    parents=parents if (parents is not None or lineage is not None) else {},
                    lineage=lineage,
                    term=term,
                    console_hwnd=console_hwnd,
                )

        def test_ancestor_beats_console_and_env_hint(self):
            self.assertEqual(self.find({"TERM_PROGRAM": "vscode"}, parents={99: 30, 30: 1}, console=3), 4)

        def test_daemon_lineage_and_term_hints(self):
            self.assertEqual(self.find({}, lineage=[99, 30], console=3), 4)
            self._console_fn.assert_not_called()
            self.assertEqual(self.find({}, lineage=[99], console=3, console_hwnd=55), 3)
            self.assertEqual(self._console_fn.call_args.kwargs["con_hwnd"], 55)
            self.assertIsNone(self.find({}, lineage=[99], term="vscode"))
            self.assertEqual(self.find({}, lineage=[99], term="windows_terminal"), 3)

        def test_console_host_beats_env_hint(self):
            self.assertEqual(self.find({"TERM_PROGRAM": "vscode"}, console=3), 3)

        def test_tied_vscode_hint_stays_within_hinted_windows(self):
            self.assertIsNone(self.find({"TERM_PROGRAM": "vscode"}))

        def test_windows_terminal_hint_picks_terminal_window(self):
            self.assertEqual(self.find({"WT_SESSION": "x"}), 3)

        def test_no_hint_picks_best_of_all_windows(self):
            self.assertEqual(self.find({}), 4)
