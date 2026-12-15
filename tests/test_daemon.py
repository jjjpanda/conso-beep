import argparse
import http.client
import re
import subprocess
import sys
import threading
import time
import unittest
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

from conso_beep import __version__, beep, daemon, request, synth
from conso_beep.request import MELODIES, PlayRequest


class TestRequestParsing(unittest.TestCase):
    def test_parse_note(self):
        self.assertEqual(request.parse_note("0,0.9,1/8"), (0.0, 0.9, 0.125))
        self.assertEqual(request.parse_note("-3,0.5,0.125"), (-3.0, 0.5, 0.125))
        self.assertEqual(request.parse_note("4,1,3/8"), (4.0, 1.0, 0.375))
        self.assertAlmostEqual(request.parse_note("0,1,1/6")[2], 1 / 6)
        self.assertEqual(request.parse_note("0,1,0"), (0.0, 1.0, 0.0))
        bad_notes = ("0,0.9", "49,0.5,1/8", "0,1.1,1/8", "0,0.5,-1/8", "0,0.5,1/0", "0,0.5,17", "0,0.5,1/x", "a,b,c")
        for bad in bad_notes:
            with self.subTest(bad=bad), self.assertRaises(argparse.ArgumentTypeError):
                request.parse_note(bad)

    def test_parse_root(self):
        self.assertEqual(request.parse_root("440"), 440.0)
        self.assertAlmostEqual(request.parse_root("A4"), 440.0, places=5)
        self.assertAlmostEqual(request.parse_root("C5"), 523.25113, places=4)
        self.assertAlmostEqual(request.parse_root("F#4"), 369.99442, places=4)
        self.assertAlmostEqual(request.parse_root("Bb3"), 233.08188, places=4)
        for bad in ("0", "-10", "20001", "notanote"):
            with self.subTest(bad=bad), self.assertRaises(argparse.ArgumentTypeError):
                request.parse_root(bad)

    def test_from_payload_cli_and_dashboard(self):
        cli_req = PlayRequest.from_payload(
            {
                "notes": [[0, 0.9, 0.25], [-3, 0.5, 0.5]],
                "root": 440,
                "pan": -0.5,
                "muffle": 0.2,
                "ticks": 1,
                "wait_idle": True,
                "cooldown": 2.5,
                "lineage": [100, 50],
                "cwd": "/tmp/proj",
                "term": "vscode",
                "console_hwnd": 123,
            }
        )
        self.assertEqual(cli_req.notes, [(0.0, 0.9, 0.25), (-3.0, 0.5, 0.5)])
        self.assertEqual(cli_req.root, 440.0)
        self.assertIsNone(cli_req.mic)
        self.assertEqual(cli_req.pan, -0.5)
        self.assertEqual(cli_req.muffle, 0.2)
        self.assertEqual(cli_req.ticks, 1)
        self.assertTrue(cli_req.wait_idle)
        self.assertEqual(cli_req.cooldown, 2.5)
        self.assertEqual(cli_req.lineage, [100, 50])
        self.assertEqual(cli_req.cwd, "/tmp/proj")
        self.assertEqual(cli_req.term, "vscode")
        self.assertEqual(cli_req.console_hwnd, 123)

        melody_req = PlayRequest.from_payload({"melody": "done", "timbre": "auto"})
        self.assertEqual(melody_req.notes, [request.parse_note(m) for m in MELODIES["done"]])
        self.assertEqual(melody_req.mic, request.DEFAULT_MIC_SECONDS)
        self.assertIsNone(melody_req.tone)

        str_req = PlayRequest.from_payload({"notes": "0,0.8,1/8 4,0.9,0.25", "timbre": "marimba", "use_mic": False})
        self.assertEqual(str_req.notes, [(0.0, 0.8, 0.125), (4.0, 0.9, 0.25)])
        self.assertEqual(str_req.tone, "marimba")
        self.assertIsNone(str_req.mic)

        mic_req = PlayRequest.from_payload({"notes": [[0, 0.9, 0.25]], "use_mic": True})
        self.assertEqual(mic_req.mic, request.DEFAULT_MIC_SECONDS)

    def test_from_payload_invalid_inputs(self):
        invalid_payloads: list[Any] = [
            [],
            {},
            {"notes": [[0, 0.9, 0.25]], "root": True},
            {"notes": [[0, 0.9, 0.25]], "volume": False},
            {"notes": [[0, 0.9, 0.25]], "ticks": True},
            {"notes": [[0, 0.9, 0.25]], "pan": True},
            {"notes": [[0, 0.9, 0.25]], "muffle": False},
            {"notes": [[0, 0.9, 0.25]], "cooldown": True},
            {"notes": [[0, 0.9, 0.25]], "mic": True},
            {"notes": [[0, 0.9, 0.25]], "console_hwnd": False},
            {"notes": [[True, 0.5, 0.5]]},
            {"notes": [[0, 0.9, 17]]},
            {"notes": "0,0.9,1/0"},
            {"notes": [[0, 0.9, 0.25]], "lineage": [True]},
            {"notes": [[0, 0.9, 0.25]], "volume": 1.5},
            {"notes": [[0, 0.9, 0.25]], "pan": -1.1},
            {"notes": [[0, 0.9, 0.25]], "muffle": -0.1},
            {"notes": [[0, 0.9, 0.25]], "ticks": 4},
            {"notes": [[0, 0.9, 0.25]], "cooldown": 61.0},
            {"notes": [[0, 0.9, 0.25]], "root": 0},
            {"notes": [[0, 0.9, 0.25]], "root": 25000},
            {"notes": [[0, 0.9, 0.25]], "mic": 0},
            {"notes": [[0, 0.9, 0.25]], "mic": 31},
            {"notes": [[0, 0.9, 0.25]], "lineage": [1]},
            {"melody": "unknown-melody"},
            {"notes": [[0, 0.9, 0.25]], "root": 440, "mic": 2.0},
            {"notes": [[0, 0.9, 0.25]], "auto_key": 2.0, "avoid_speech": 1.0},
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                PlayRequest.from_payload(payload)


class TestDaemonLogic(unittest.TestCase):
    def test_idle_expiry_and_play_admission_are_exclusive(self):
        for headers in ({}, {"version": __version__}):
            body = {"notes": [[0, 0.9, 0.25]], **headers}
            with self.subTest(headers=headers):
                stopped = daemon._Daemon(None)
                stopped.activity["ts"] -= daemon.DAEMON_IDLE_S + 1
                self.assertEqual(stopped.idle_wait_or_stop(), 0)
                self.assertTrue(stopped.stop_event.is_set())
                self.assertEqual(stopped.play(body)[0], 409)
                self.assertTrue(stopped.play_queue.empty())
                self.assertTrue(stopped.dashboard_queue.empty())

                busy = daemon._Daemon(None)
                self.assertEqual(busy.play(body)[0], 200)
                busy.activity["ts"] -= daemon.DAEMON_IDLE_S + 1
                self.assertIsNone(busy.idle_wait_or_stop())
                self.assertFalse(busy.stop_event.is_set())

    def test_sessions_isolate_queue_and_clear(self):
        d = daemon._Daemon(None)
        a, b, unscoped, newer = [
            PlayRequest(notes=[(0, 0.9, 0.25)], lineage=[100, 50], session=s) for s in ("a", "b", None, "a")
        ]
        with patch.object(daemon.hostwin, "anchors", side_effect=lambda lines: [100] * len(lines)):
            for req in (a, b, unscoped, newer):
                d.enqueue(req)
            self.assertTrue(a.superseded)
            self.assertFalse(b.superseded)
            self.assertFalse(unscoped.superseded)
            self.assertEqual(d.clear({"lineage": [100], "session": "a"})[0], 200)
            self.assertTrue(newer.superseded)
            self.assertFalse(b.superseded)
            self.assertFalse(unscoped.superseded)
            self.assertEqual((a.phase, newer.phase, b.phase), ("replaced", "cleared", "waiting"))

    def test_status_logs_beeps_newest_first(self):
        d = daemon._Daemon(None)
        notes = [request.parse_note(t) for t in MELODIES["done"]]
        d.enqueue(PlayRequest(notes=notes, lineage=[100, 50], session="a", cwd="/work/proj"))
        d.enqueue_dashboard(PlayRequest(notes=[(4, 0.9, 0.25)]))
        with patch.object(daemon, "idle_seconds", return_value=None):
            log = d.status()["log"]
        self.assertEqual(
            [(r["melody"], r["session"], r["status"]) for r in log],
            [
                ("1 notes", "dashboard", "waiting"),
                ("done", "a", "waiting"),
            ],
        )
        self.assertEqual(log[1]["folder"], "proj")
        self.assertGreater(log[1]["starts_in_s"], 0)

    def test_reject_invalid_session(self):
        d = daemon._Daemon(None)
        for session in (None, True, "", " ", "x" * 257):
            with self.subTest(session=session):
                self.assertEqual(d.clear({"session": session})[0], 400)
                self.assertEqual(d.play({"session": session, "melody": "done"})[0], 400)

    def test_supersede_and_enqueue(self):
        d = daemon._Daemon(lambda _req: (0.0, 0.0, 0))
        r1 = PlayRequest(notes=[(0, 0.9, 0.25)], lineage=[100, 50])
        r2 = PlayRequest(notes=[(4, 0.9, 0.25)], lineage=[200, 50])
        r3 = PlayRequest(notes=[(7, 0.9, 0.25)], lineage=[300, 50])

        with patch("conso_beep.daemon.hostwin.anchors", return_value=[50]):
            d.enqueue(r1)
            self.assertEqual(len(d.waiting), 1)
            self.assertEqual(d.activity["pending"], 1)
            r1.queued_at -= 9
            d.enqueue(r2)

        self.assertTrue(r1.superseded)
        self.assertFalse(r2.superseded)
        self.assertGreater(r2.queued_at, r1.queued_at + 8)
        self.assertEqual(d.activity["pending"], 2)

        r2.started = True
        with patch("conso_beep.daemon.hostwin.anchors", return_value=[50]):
            d.supersede(r3)
        self.assertFalse(r2.superseded)

        r2.started = False
        with patch("conso_beep.daemon.hostwin.anchors", return_value=[999]):
            d.supersede(r3)
        self.assertFalse(r2.superseded)

    def test_clear_only_named_melody(self):
        d = daemon._Daemon(None)
        perm, fail = (
            PlayRequest(notes=[request.parse_note(t) for t in MELODIES[m]], lineage=[100, 50])
            for m in ("permission", "tool-fail")
        )
        d.waiting.extend([perm, fail])
        with patch.object(daemon.hostwin, "anchors", side_effect=lambda lines: [50] * len(lines)):
            self.assertEqual(d.clear({"lineage": [300, 50], "melody": "permission"})[0], 200)
        self.assertEqual((perm.phase, fail.phase), ("cleared", "waiting"))
        self.assertEqual(d.clear({"lineage": [300, 50], "melody": "nope"})[0], 400)
        self.assertEqual(d.clear({"lineage": [300, 50], "melody": "permission", "version": "0.0.0"})[0], 409)
        self.assertEqual(fail.phase, "waiting")

    def test_clear_supersedes_same_session(self):
        d = daemon._Daemon(lambda _req: (0.0, 0.0, 0))
        r1 = PlayRequest(notes=[(0, 0.9, 0.25)], lineage=[100, 50])
        with patch("conso_beep.daemon.hostwin.anchors", return_value=[50]):
            d.enqueue(r1)
            self.assertEqual(d.clear({"lineage": [300, 77]}), (200, {"ok": True}))
            self.assertFalse(r1.superseded)
        with patch("conso_beep.daemon.hostwin.anchors", return_value=[50]):
            self.assertEqual(d.clear({"lineage": [300, 50]}), (200, {"ok": True}))
        self.assertTrue(r1.superseded)
        self.assertEqual(d.clear({})[0], 200)
        self.assertEqual(d.clear({"lineage": ["x"]})[0], 400)
        self.assertEqual(d.clear([])[0], 400)

    def test_cooldown_delays_each_beep(self):
        d = daemon._Daemon(lambda _req: (0.0, 0.0, 0))
        delayed = PlayRequest(notes=[(0, 0.9, 0.25)], lineage=[100, 50], cooldown=5.0)
        instant = PlayRequest(notes=[(0, 0.9, 0.25)], cooldown=0.0)
        d.enqueue(delayed)
        d.enqueue(instant)
        self.assertGreater(d.cooldown_left(delayed), 4.0)
        self.assertEqual(d.cooldown_left(instant), 0.0)
        with patch("conso_beep.daemon.hostwin.anchors", side_effect=lambda lines: [50] * len(lines)):
            d.clear({"lineage": [300, 50]})
        with patch("conso_beep.daemon.synth.play_notes") as play_mock:
            d.play_request(delayed)
        play_mock.assert_not_called()
        self.assertEqual(delayed.phase, "cleared")

    def test_cooldown_reports_clear_from_final_sleep(self):
        d = daemon._Daemon(lambda _req: (0.0, 0.0, 0))
        req = PlayRequest(notes=[(0, 0.9, 0.25)], cooldown=0.0)
        req.queued_at = time.monotonic()
        req.superseded = True
        self.assertFalse(d.wait_cooldown(req))

    def test_startup_loser_forwards_to_running_daemon(self):
        req = PlayRequest(notes=[(0, 0.9, 0.25)])
        with (
            patch("conso_beep.beep.send_to_daemon", return_value=True) as send_mock,
            patch("conso_beep.daemon.synth.play_notes") as play_mock,
        ):
            daemon._play_fallback(req, lambda _req: (0.0, 0.0, 0), 47999)
        send_mock.assert_called_once_with(req, port=47999, strict=True)
        play_mock.assert_not_called()

    def test_live_gain_and_gain_override(self):
        d = daemon._Daemon(lambda _req: (0.0, 0.0, 0))
        d.update_controls({"gain_override": 0.42})
        captured: list[Callable[[], float]] = []

        def fake_play_notes(*_args, **kwargs):
            captured.append(kwargs["get_gain"])

        req = PlayRequest(notes=[(0, 0.9, 0.25)], root=440.0)
        with (
            patch.object(d.mic, "resolve_for_args", return_value=(440.0, 0.42, "sine")) as resolve_mock,
            patch("conso_beep.daemon.haptics.with_taps", side_effect=lambda gate, _ticks: gate),
            patch("conso_beep.daemon.synth.play_notes", side_effect=fake_play_notes),
        ):
            d.play_request(req)

        self.assertEqual(resolve_mock.call_args.kwargs["gain_override"], 0.42)
        self.assertEqual(len(captured), 1)
        get_gain = captured[0]
        self.assertAlmostEqual(get_gain(), 0.42)
        d.update_controls({"gain_override": 0.75})
        self.assertAlmostEqual(get_gain(), 0.75)
        d.update_controls({"gain_override": None})
        self.assertAlmostEqual(get_gain(), 0.42)

    def test_serve_shutdown_joins_active_threads_before_mic_close(self):
        ready_event = threading.Event()
        bound_port_out: list[int] = []
        play_started = threading.Event()
        allow_finish = threading.Event()
        mic_closed = threading.Event()
        events: list[str] = []

        def fake_play_notes(*_args, **_kwargs):
            play_started.set()
            allow_finish.wait(timeout=3.0)
            events.append("play_finished")

        def fake_mic_close(_self):
            events.append("mic_closed")
            mic_closed.set()

        req = PlayRequest(notes=[(0, 0.9, 0.25)], root=440.0, cooldown=0.0)
        with (
            patch("conso_beep.daemon.haptics.warm"),
            patch("conso_beep.daemon.haptics.with_taps", side_effect=lambda gate, _ticks: gate),
            patch("conso_beep.daemon.close_idle"),
            patch("conso_beep.daemon.synth.play_notes", side_effect=fake_play_notes),
            patch("conso_beep.daemon.mic.MicRing.close", new=fake_mic_close),
        ):
            serve_thread = threading.Thread(
                target=daemon.serve,
                args=(req, lambda _r: (0.0, 0.0, 0)),
                kwargs={"port": 0, "ready_event": ready_event, "bound_port_out": bound_port_out},
                daemon=True,
            )
            serve_thread.start()
            try:
                self.assertTrue(ready_event.wait(timeout=3.0))
                self.assertTrue(play_started.wait(timeout=3.0))
                port = bound_port_out[0]

                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
                try:
                    conn.request("GET", "/")
                    html = conn.getresponse().read().decode("utf-8")
                    match = re.search(r'const TOKEN = "([0-9a-f]+)"', html)
                    self.assertIsNotNone(match)
                    assert match is not None
                    token = match.group(1)

                    conn.request(
                        "POST",
                        "/api/stop",
                        body=b"{}",
                        headers={"Content-Type": "application/json", "X-Conso-Token": token},
                    )
                    stop_resp = conn.getresponse()
                    stop_resp.read()
                    self.assertEqual(stop_resp.status, 200)
                finally:
                    conn.close()

                time.sleep(0.25)
                self.assertFalse(mic_closed.is_set())
            finally:
                allow_finish.set()
                serve_thread.join(timeout=3.0)

        self.assertFalse(serve_thread.is_alive())
        self.assertTrue(mic_closed.is_set())
        self.assertEqual(events, ["play_finished", "mic_closed"])

    def test_serve_exits_on_idle_expiry(self):
        ready_event = threading.Event()
        with (
            patch.object(daemon, "DAEMON_IDLE_S", 0.05),
            patch("conso_beep.daemon.haptics.warm"),
            patch("conso_beep.daemon.close_idle"),
            patch("conso_beep.daemon.mic.MicRing.close"),
        ):
            serve_thread = threading.Thread(
                target=daemon.serve,
                args=(None, lambda _r: (0.0, 0.0, 0)),
                kwargs={"port": 0, "ready_event": ready_event},
                daemon=True,
            )
            serve_thread.start()
            self.assertTrue(ready_event.wait(timeout=2.0))
            serve_thread.join(timeout=3.0)

        self.assertFalse(serve_thread.is_alive())

    def test_play_request_stops_daemon_when_reset_device_fails(self):
        d = daemon._Daemon(lambda _req: (0.0, 0.0, 0))
        req = PlayRequest(notes=[(0, 0.9, 0.25)], root=440.0)
        with (
            patch("conso_beep.daemon.haptics.with_taps", side_effect=lambda gate, _ticks: gate),
            patch("conso_beep.daemon.synth.play_notes", side_effect=synth.PortAudioError("boom")),
            patch("conso_beep.daemon.synth.reset_device", return_value=False),
            patch.object(d.mic, "close"),
        ):
            d.play_request(req)

        self.assertTrue(d.stop_event.is_set())
        self.assertTrue(d.wake_event.is_set())


class TestEntryPoint(unittest.TestCase):
    def test_session_round_trip_and_shutdown_retry(self):
        with (
            patch.object(beep, "http_post_json", return_value=(409, {})) as post,
            patch.object(beep, "spawn_detached") as spawn,
            patch.object(beep, "lineage", return_value=[100]),
        ):
            beep.main(["--session", "tab", "--melody", "done"])
            self.assertEqual(post.call_args.args[1]["session"], "tab")
            initial = spawn.call_args.kwargs["init_payload"]
            self.assertEqual(PlayRequest.from_payload(initial).session, "tab")
            beep.main(["--session", "tab", "--clear"])
            self.assertEqual(
                post.call_args.args, ("/api/clear", {"lineage": [100], "version": __version__, "session": "tab"})
            )
            beep.main(["--clear", "--melody", "permission"])
            self.assertEqual(
                post.call_args.args, ("/api/clear", {"lineage": [100], "version": __version__, "melody": "permission"})
            )

    def test_verbose_dispatch_survives_deleted_cwd(self):
        with (
            patch.object(beep.os, "getcwd", side_effect=FileNotFoundError),
            patch.object(beep, "send_to_daemon", return_value=True) as send,
        ):
            self.assertEqual(beep.main(["--verbose", "--melody", "done"]), 0)
            self.assertIsNone(send.call_args.args[0].cwd)

    def test_runs_as_script_path_without_site(self):
        main_py = daemon.pathlib.Path(daemon.__file__).with_name("__main__.py")
        out = subprocess.run([sys.executable, "-S", str(main_py), "--help"], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("--clear", out.stdout)

    def test_verbose_does_not_freeze_placement_for_daemon(self):
        with (
            patch.object(beep, "resolve_spatial", return_value=(-0.5, 0.0, 0)) as resolve_mock,
            patch.object(beep, "dispatch_play") as dispatch_mock,
        ):
            rc = beep.main(["--verbose", "--melody", "done"])

        self.assertEqual(rc, 0)
        resolve_mock.assert_called_once()
        self.assertIsNone(dispatch_mock.call_args.kwargs["placement"])
