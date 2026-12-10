import contextlib
import io
import sys
import threading
import unittest
from unittest import mock

import numpy as np

from conso_beep import audio, beep, daemon, hostwin, spatial


class BeepCliTest(unittest.TestCase):
    def test_parse_note_name_and_root(self):
        self.assertAlmostEqual(beep.parse_note_name("A4"), 440.0)
        self.assertAlmostEqual(beep.parse_note_name("C5"), 523.2511306, places=4)
        self.assertAlmostEqual(beep.parse_root("Bb3"), 233.08188, places=4)
        self.assertEqual(beep.parse_root("500"), 500.0)

    def test_permission_hints_only_when_verbose(self):
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch("conso_beep.spatial.detect_spatial", return_value=(0.0, 0.0, 0, "x")),
            mock.patch("conso_beep.macos.missing_permissions", return_value=["Accessibility"]),
        ):
            for verbose in (False, True):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    beep.resolve_spatial(beep.build_arg_parser().parse_args(["--verbose"] * verbose))
                self.assertEqual("grant Accessibility" in err.getvalue(), verbose)

    def test_tone_and_default_root_flags(self):
        self.assertEqual(set(beep.TONES), set(audio.TIMBRES))
        args = beep.build_arg_parser().parse_args(["--tone", "marimba", "--default-root", "C5", "--", "0,1,50"])
        argv = beep.play_argv(args, args.notes, placement=(0.0, 0.0, 0))
        self.assertIn("--tone=marimba", argv)
        reparsed = beep.build_arg_parser().parse_args(argv)
        self.assertAlmostEqual(audio.resolve_mic(reparsed)[0], 523.2511, places=3)
        self.assertEqual(audio.resolve_mic(reparsed)[2], "marimba")
        self.assertEqual(audio.resolve_mic(reparsed, timbre_override="sine")[2], "sine")
        mic = beep.build_arg_parser().parse_args(["--mic", "1", "--tone", "sine", "--default-root", "500"])
        silent = mock.patch.object(
            audio, "analyze_mic", return_value=(440.0, 0.4, "marimba", "silence, ambient -60 dBFS")
        )
        with silent:
            self.assertEqual(audio.resolve_mic(mic, source=lambda s: np.zeros(10))[::2], (500.0, "sine"))
        self.assertEqual(audio.resolve_mic(mic, source=lambda s: None)[::2], (500.0, "sine"))
        quiet = beep.build_arg_parser().parse_args(["--avoid-speech", "1", "--default-root", "500"])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(audio.resolve_mic(quiet, source=lambda s: np.zeros(audio.SAMPLE_RATE))[0], 500.0)

    def test_volume_flag(self):
        args = beep.build_arg_parser().parse_args(["--volume", "0.8", "--", "0,1,50"])
        self.assertIn("--volume=0.8", beep.play_argv(args, args.notes, placement=(0.0, 0.0, 0)))
        self.assertEqual(audio.resolve_mic(args)[1], 0.8)
        self.assertEqual(
            daemon._Daemon.current_gain(mock.Mock(state_lock=threading.Lock(), controls={"gain_override": None}), args),
            0.8,
        )

    def test_parse_positive_float_validation(self):
        parser = beep.build_arg_parser()
        for bad in ("0", "-1", "31", "nan", "inf"):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    parser.parse_args(["--mic", bad, "--melody", "done"])
            self.assertEqual(ctx.exception.code, 1)

    def test_cli_mutual_exclusion(self):
        for argv in (
            ["--listen", "--sync", "--melody", "done"],
            ["--melody", "done", "--", "0,0.5,50"],
            ["--melody", "nonexistent"],
            [],
        ):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    beep.main(argv)
            self.assertEqual(ctx.exception.code, 1)

    def test_melodies_parse_cleanly(self):
        for name, raw in beep.MELODIES.items():
            notes = [beep.parse_note(m) for m in raw]
            self.assertGreater(len(notes), 0, name)
            for timbre in audio.TIMBRES:
                rendered = audio.render_phrase(440.0, notes, timbre=timbre)
                assert rendered is not None
                self.assertLessEqual(len(rendered), audio.SAMPLE_RATE * 0.5, (name, timbre))

    def test_help_uses_single_entrypoint_prog(self):
        help_text = beep.build_arg_parser().format_help()
        self.assertIn("usage: conso-beep", help_text)
        self.assertNotIn("beep.py", help_text)


class DispatchPlayTest(unittest.TestCase):
    def test_sync_waits_for_typing_only_with_flag(self):
        for flags, waits in (([], 0), (["--wait-idle"], 1)):
            with self.subTest(flags=flags):
                args = beep.build_arg_parser().parse_args(["--sync", "--root", "440", *flags, "--", "0,0.8,50"])
                with (
                    mock.patch("conso_beep.typing_idle.wait_for_idle", return_value=True) as wait,
                    mock.patch.object(audio, "resolve_mic", return_value=(440, 0.25, "sine")),
                    mock.patch.object(audio, "play_notes") as play,
                    mock.patch("conso_beep.haptics.tap") as tap,
                ):
                    beep.dispatch_play(args, args.notes, placement=(0, 0, 2))
                    self.assertTrue(play.call_args.kwargs["before_play"]())
                self.assertEqual(wait.call_count, waits)
                tap.assert_called_once_with(2)

    def test_sync_without_wait_idle_skips_typing_idle_import(self):
        args = beep.build_arg_parser().parse_args(["--sync", "--root", "440", "--", "0,0.8,50"])
        saved = sys.modules.pop("conso_beep.typing_idle", None)
        try:
            with (
                mock.patch.object(audio, "resolve_mic", return_value=(440, 0.25, "sine")),
                mock.patch.object(audio, "play_notes") as play,
                mock.patch("conso_beep.haptics.tap"),
            ):
                beep.dispatch_play(args, args.notes, placement=(0, 0, 0))
                self.assertTrue(play.call_args.kwargs["before_play"]())
            self.assertNotIn("conso_beep.typing_idle", sys.modules)
        finally:
            if saved is not None:
                sys.modules["conso_beep.typing_idle"] = saved

    def test_play_argv_wait_idle_and_lineage_parent_pid(self):
        parser = beep.build_arg_parser()
        with (
            mock.patch.object(beep.os, "getppid", return_value=77),
            mock.patch.object(hostwin, "lineage", return_value=[77, 10]) as host_lineage,
        ):
            self.assertEqual(beep.lineage(), [77, 10])
        host_lineage.assert_called_once_with(77)

        for flag, expected in (([], False), (["--wait-idle"], True)):
            with self.subTest(wait_idle=expected):
                args = parser.parse_args([*flag, "--", "0,0.8,50"])
                with mock.patch.object(beep, "lineage", return_value=[77, 10]):
                    argv = beep.play_argv(args, args.notes, placement=(0.0, 0.0, 0))
                self.assertEqual("--wait-idle" in argv, expected)
                self.assertEqual(parser.parse_args(argv).wait_idle, expected)

    def test_fallback_spawns_listener_when_daemon_unavailable(self):
        args = beep.build_arg_parser().parse_args(["--root", "440", "--", "0,0.8,50"])
        placement = (0.5, 0.0, 0)
        with mock.patch.object(beep, "lineage", return_value=[42, 7]):
            expected = ["--listen", *beep.play_argv(args, args.notes, placement=placement)]
            self.assertIn("--lineage=42,7", expected)
            with (
                mock.patch.object(beep.socket, "create_connection", side_effect=ConnectionRefusedError),
                mock.patch.object(beep, "spawn_detached") as spawn,
            ):
                beep.dispatch_play(args, args.notes, placement=placement)
            spawn.assert_called_once_with(expected)

            conn = mock.MagicMock()
            conn.__enter__.return_value = conn
            conn.recv.side_effect = TimeoutError
            with (
                mock.patch.object(beep.socket, "create_connection", return_value=conn),
                mock.patch.object(beep, "spawn_detached") as spawn,
            ):
                beep.dispatch_play(args, args.notes, placement=placement)
            conn.sendall.assert_called_once()
            spawn.assert_not_called()

            for status in (None, 500, 200):
                with (
                    mock.patch.object(beep, "http_post_json", return_value=(status, None)),
                    mock.patch.object(beep, "spawn_detached") as spawn,
                ):
                    beep.dispatch_play(args, args.notes, placement=placement)
                spawn.assert_not_called()

            for status in (400, 404):
                with (
                    mock.patch.object(beep, "http_post_json", return_value=(status, None)),
                    mock.patch.object(beep, "spawn_detached") as spawn,
                ):
                    beep.dispatch_play(args, args.notes, placement=placement)
                spawn.assert_called_once_with(expected)

    def test_port_flag_and_env_validation_and_forwarding(self):
        parser = beep.build_arg_parser()
        for bad in ("0", "65536", "abc"):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    parser.parse_args(["--port", bad, "--", "0,0.8,50"])
            self.assertEqual(ctx.exception.code, 1)
            with mock.patch.dict("os.environ", {"CONSO_BEEP_PORT": bad}), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    beep.main(["--", "0,0.8,50"])
            self.assertEqual(ctx.exception.code, 1)

        with mock.patch.dict("os.environ", {"CONSO_BEEP_PORT": "51000"}):
            self.assertEqual(beep.resolve_port(parser.parse_args(["--", "0,0.8,50"]), parser), 51000)
            self.assertEqual(beep.resolve_port(parser.parse_args(["--port", "52000", "--", "0,0.8,50"]), parser), 52000)

        args = parser.parse_args(["--root", "440", "--", "0,0.8,50"])
        placement = (0.0, 0.0, 0)
        with mock.patch.object(beep, "lineage", return_value=[42]):
            expected = beep.play_argv(args, args.notes, placement=placement)
            with (
                mock.patch.object(beep, "http_post_json", side_effect=ConnectionRefusedError) as post,
                mock.patch.object(beep, "spawn_detached") as spawn,
            ):
                beep.dispatch_play(args, args.notes, placement=placement, port=51234)
            self.assertEqual(post.call_args.kwargs["port"], 51234)
            spawn.assert_called_once_with(["--listen", "--port=51234", *expected])

        with mock.patch.object(daemon, "serve", return_value=0) as serve:
            self.assertEqual(beep.main(["--listen", "--port", "51234"]), 0)
        self.assertEqual(serve.call_args.kwargs["port"], 51234)

    def test_main_defers_spatial_detection_to_daemon_and_sends_context(self):
        with (
            mock.patch.object(spatial, "detect_spatial") as detect,
            mock.patch.object(beep, "lineage", return_value=[42, 7]),
            mock.patch.object(beep, "_safe_getcwd", return_value="/work/foo"),
            mock.patch.object(hostwin, "term_hint", return_value="vscode"),
            mock.patch.object(beep, "send_to_daemon", return_value=True) as send,
        ):
            self.assertEqual(beep.main(["--", "0,0.8,50"]), 0)
        detect.assert_not_called()
        argv = send.call_args.args[0]
        self.assertIn("--cwd=/work/foo", argv)
        self.assertIn("--lineage=42,7", argv)
        self.assertIn("--term=vscode", argv)
        self.assertFalse(any(a.startswith("--pan=") for a in argv))

        parsed = beep.build_arg_parser().parse_args(argv)
        self.assertEqual(parsed.cwd, "/work/foo")
        self.assertEqual(parsed.lineage, [42, 7])
        self.assertEqual(parsed.term, "vscode")

        with (
            mock.patch.object(spatial, "detect_spatial"),
            mock.patch.object(beep, "lineage", return_value=[42]),
            mock.patch.object(beep, "_safe_getcwd", return_value="/work/foo"),
            mock.patch.object(hostwin, "term_hint", return_value=""),
            mock.patch.object(beep, "send_to_daemon", return_value=True) as send,
        ):
            self.assertEqual(beep.main(["--", "0,0.8,50"]), 0)
        empty_term_argv = send.call_args.args[0]
        self.assertIn("--term=", empty_term_argv)
        self.assertEqual(beep.build_arg_parser().parse_args(empty_term_argv).term, "")

    @unittest.skipUnless(sys.platform == "win32", "Windows console HWND")
    def test_play_argv_forwards_console_hwnd_on_windows(self):
        from conso_beep import spatial_win

        args = beep.build_arg_parser().parse_args(["--", "0,0.8,50"])
        with (
            mock.patch.object(beep, "lineage", return_value=[42]),
            mock.patch.object(hostwin, "term_hint", return_value=""),
            mock.patch.object(spatial_win, "console_hwnd", return_value=12345),
        ):
            argv = beep.play_argv(args, args.notes)
        self.assertIn("--console-hwnd=12345", argv)
        self.assertEqual(beep.build_arg_parser().parse_args(argv).console_hwnd, 12345)

    def test_main_verbose_runs_spatial_detection_and_explicit_spatial_skips_cwd(self):
        with (
            mock.patch.object(spatial, "detect_spatial", return_value=(0.5, 0.0, 0, "ok")) as detect,
            mock.patch.object(beep, "lineage", return_value=[42]),
            mock.patch.object(beep, "send_to_daemon", return_value=True) as send,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(beep.main(["--verbose", "--", "0,0.8,50"]), 0)
        detect.assert_called_once()
        argv = send.call_args.args[0]
        self.assertIn("--pan=0.5000", argv)
        self.assertFalse(any(a.startswith("--cwd=") for a in argv))

        with (
            mock.patch.object(spatial, "detect_spatial") as detect,
            mock.patch.object(beep, "lineage", return_value=[42]),
            mock.patch.object(beep, "send_to_daemon", return_value=True) as send,
        ):
            self.assertEqual(beep.main(["--pan=0.5", "--muffle=0", "--ticks=0", "--", "0,0.8,50"]), 0)
        detect.assert_not_called()
        argv = send.call_args.args[0]
        self.assertFalse(any(a.startswith("--cwd=") for a in argv))
        self.assertFalse(any(a.startswith("--term=") for a in argv))

    def test_spawn_detached_invokes_package_entrypoint(self):
        with mock.patch.object(beep.subprocess, "Popen") as popen:
            beep.spawn_detached(["--listen", "--melody", "done"])
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[:2], [sys.executable, "-c"])
        self.assertIn("conso_beep.beep", cmd[2])
        self.assertEqual(cmd[3:], ["--listen", "--melody", "done"])
