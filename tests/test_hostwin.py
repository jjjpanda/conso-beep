import io
import os
import sys
import unittest
from unittest import mock

from conso_beep import beep, hostwin

SIDE_BY_SIDE = [("L", 0, 0, 1920, 1080), ("R", 1920, 0, 3840, 1080)]


class HostWindowTest(unittest.TestCase):
    def test_ancestor_chain_stops_at_init_and_loops(self):
        self.assertEqual(hostwin.ancestor_chain(40, {40: 30, 30: 20, 20: 1}), [40, 30, 20])
        self.assertEqual(hostwin.ancestor_chain(40, {40: 30, 30: 20}), [40, 30])
        self.assertEqual(hostwin.ancestor_chain(5, {5: 6, 6: 5}), [5, 6])

    def test_anchor_skips_dead_and_reused_pids(self):
        parents = {12: 99, 5: 1, 7: 1}
        with (
            mock.patch.object(hostwin.sys, "platform", "win32"),
            mock.patch.object(hostwin, "parent_map", return_value=parents),
        ):
            self.assertEqual(hostwin.anchors([[11, 12, 5], [8, 7], [3]]), [5, 7, None])

    def test_posix_alive_handles_dead_eperm_and_overflow(self):
        def fake_kill(pid, _sig):
            if pid == 11:
                raise ProcessLookupError
            if pid == 12:
                raise PermissionError
            if pid == 13:
                raise OverflowError

        with (
            mock.patch.object(hostwin.sys, "platform", "linux"),
            mock.patch.object(hostwin.os, "kill", side_effect=fake_kill),
            mock.patch.object(hostwin, "parent_map", side_effect=AssertionError),
        ):
            self.assertEqual(hostwin.anchors([[11, 12, 5], [13, 7], [11, 13]]), [12, 7, None])

    def test_posix_parent_map_parses_ps_and_falls_back(self):
        out = "    1     0\n  123     1\n\n  456   123 extra\n  789   123\n"
        result = mock.Mock(stdout=out)
        with (
            mock.patch.object(hostwin.sys, "platform", "darwin"),
            mock.patch.object(hostwin.subprocess, "run", return_value=result) as run,
        ):
            self.assertEqual(hostwin.parent_map(), {1: 0, 123: 1, 789: 123})
            self.assertEqual(run.call_args.args[0], ["ps", "-A", "-o", "pid=,ppid="])
            self.assertEqual(run.call_args.kwargs["timeout"], hostwin.PS_TIMEOUT_S)
            self.assertEqual(hostwin.lineage(789, parents={1: 0, 123: 1, 789: 123}), [789, 123])
        for exc in (FileNotFoundError(), hostwin.subprocess.TimeoutExpired("ps", 0.3)):
            with (
                mock.patch.object(hostwin.sys, "platform", "linux"),
                mock.patch.object(hostwin.subprocess, "run", side_effect=exc),
            ):
                self.assertEqual(hostwin.parent_map(), {})

    def test_linux_lineage_reads_proc_without_ps(self):
        proc = {
            "/proc/40/status": "Name:\tpython\nPPid:\t30\n",
            "/proc/30/status": "Name:\tbash\nPPid:\t1\n",
        }
        with (
            mock.patch.object(hostwin.sys, "platform", "linux"),
            mock.patch("builtins.open", side_effect=lambda p, **_kw: io.StringIO(proc[p])),
            mock.patch.object(hostwin, "parent_map", side_effect=AssertionError),
        ):
            self.assertEqual(hostwin.lineage(40), [40, 30])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux procfs")
    def test_linux_parent_matches_getppid(self):
        self.assertEqual(hostwin._linux_parent(os.getpid()), os.getppid())

    def test_macos_lineage_reads_proc_pidinfo_without_ps(self):
        with (
            mock.patch.object(hostwin.sys, "platform", "darwin"),
            mock.patch("conso_beep.macos.parent_pid", side_effect={40: 30, 30: 1}.get),
            mock.patch.object(hostwin, "parent_map", side_effect=AssertionError),
        ):
            self.assertEqual(hostwin.lineage(40), [40, 30])

    def test_term_hint(self):
        self.assertEqual(hostwin.term_hint({"VSCODE_IPC_HOOK": "/tmp/x"}), "vscode")
        self.assertEqual(hostwin.term_hint({"TERM_PROGRAM": "ghostty"}), "ghostty")
        self.assertEqual(hostwin.term_hint({"WT_SESSION": "1"}), "windows_terminal")
        self.assertEqual(hostwin.term_hint({}), "")

    def test_lineage_flag_drops_invalid_pids(self):
        args = beep.build_arg_parser().parse_args([f"--lineage=0,1,{2**31},-4,,42", "--", "0,0.8,50"])
        self.assertEqual(args.lineage, [42])

    def test_find_host_prefers_lineage_then_term_hint(self):
        windows = [(1, 99, "Firefox", "foo"), (2, 30, "Terminal", "foo"), (3, 77, "Code", "foo - Code")]
        with mock.patch.object(hostwin, "parent_map", side_effect=AssertionError):
            self.assertEqual(hostwin.find_host(windows, "/work/foo", lineage=[40, 30]), 2)
            self.assertEqual(hostwin.find_host(windows, "/work/foo", lineage=[40], term="vscode"), 3)
        with mock.patch.object(hostwin, "parent_map", return_value={40: 30, 30: 1}):
            self.assertEqual(hostwin.find_host(windows, "/work/foo", pid=40), 2)
        with (
            mock.patch.object(hostwin, "parent_map", return_value={}),
            mock.patch.dict("os.environ", {"TERM_PROGRAM": "vscode"}),
        ):
            self.assertEqual(hostwin.find_host(windows, "/work/foo", pid=40), 3)

    def test_monitor_of_uses_largest_overlap(self):
        self.assertEqual(hostwin.monitor_of(SIDE_BY_SIDE, (1800, 0, 2400, 800)), "R")
        self.assertIsNone(hostwin.monitor_of([], (0, 0, 1, 1)))

    def test_monitor_of_falls_back_to_nearest(self):
        self.assertEqual(hostwin.monitor_of(SIDE_BY_SIDE, (4000, 100, 4200, 300)), "R")
        self.assertEqual(hostwin.monitor_of(SIDE_BY_SIDE, (-500, 2000, -100, 2200)), "L")
