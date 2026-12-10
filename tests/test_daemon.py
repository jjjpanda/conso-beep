import contextlib
import http.client
import http.server
import json
import re
import threading
import time
import unittest
from unittest import mock

import numpy as np

from conso_beep import audio, beep, daemon, haptics, hostwin, input_idle, spatial


class DaemonHttpTest(unittest.TestCase):
    @contextlib.contextmanager
    def running_daemon(self, play_errors=(), typing_wait=None, notes=(), spatial_fn=None):
        played = []
        play_errors = list(play_errors)
        self.spatial_calls = []
        played_event = threading.Event()
        ready = threading.Event()
        ports = []
        parser = beep.build_arg_parser()
        args = parser.parse_args(["--listen", "--", *notes])

        class FakeStream:
            active = True

            def start(self):
                pass

            def close(self):
                pass

        def fake_play(data, sr, latency=None):
            if play_errors:
                raise play_errors.pop(0)
            played.append(data)
            played_event.set()

        def fake_spatial(req):
            placement = (req.pan or 0.0, req.muffle or 0.0, req.ticks or 0)
            self.spatial_calls.append((placement, list(req.notes)))
            return placement

        with (
            mock.patch.object(audio.sd, "InputStream", return_value=FakeStream()),
            mock.patch.object(audio.sd, "play", side_effect=fake_play),
            mock.patch.object(audio.sd, "wait"),
            mock.patch.object(daemon, "wait_for_idle", side_effect=typing_wait or (lambda stop=None, **kw: True)),
            mock.patch.object(audio, "supports_stereo_output", return_value=True),
        ):
            t = threading.Thread(
                target=daemon.serve,
                args=(args, parser.parse_args, spatial_fn or fake_spatial, beep.MELODIES),
                kwargs={"port": 0, "ready_event": ready, "bound_port_out": ports},
                daemon=True,
            )
            t.start()
            self.daemon_thread = t
            self.assertTrue(ready.wait(timeout=2.0))
            port = ports[0]
            status, html = self._http("GET", port, "/")
            self.assertEqual(status, 200)
            m = re.search(r'const TOKEN = "([0-9a-f]+)";', html.decode("utf-8"))
            assert m is not None
            token = m.group(1)
            try:
                yield port, token, played, played_event
            finally:
                with contextlib.suppress(OSError):
                    self._http("POST", port, "/api/stop", {}, {"X-Conso-Token": token})
                t.join(timeout=3.0)

    def _http(self, method, port, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
        hdrs = dict(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def test_dashboard_status_and_controls(self):
        with self.running_daemon() as (port, token, played, played_event):
            status, body = self._http("GET", port, "/api/status")
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertIn("mic", data)
            self.assertIn("controls", data)
            self.assertEqual(data["queue"], 0)
            self.assertIn("idle", data["input"])
            self.assertEqual(data["melodies"], list(beep.MELODIES.keys()))

            self.assertTrue(
                beep.send_to_daemon(
                    ["--root", "440", "--pan=0", "--muffle=0", "--ticks=0", "--", "0,0.8,50"], port=port
                )
            )
            self.assertTrue(played_event.wait(timeout=2.0))
            self.assertEqual(len(played), 1)

            played_event.clear()
            st, _ = self._http(
                "POST", port, "/api/controls", {"muted": True, "keep_alive": True}, {"X-Conso-Token": token}
            )
            self.assertEqual(st, 200)
            self.assertTrue(
                beep.send_to_daemon(
                    ["--root", "440", "--pan=0", "--muffle=0", "--ticks=0", "--", "0,0.8,50"], port=port
                )
            )
            self.assertFalse(played_event.wait(timeout=0.15))
            self.assertEqual(len(played), 1)

            st, ctrl_raw = self._http(
                "POST", port, "/api/controls", {"muted": False, "gain_override": 0.75}, {"X-Conso-Token": token}
            )
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(ctrl_raw)["controls"]["gain_override"], 0.75)
            self.assertTrue(
                beep.send_to_daemon(
                    ["--root", "440", "--pan=0", "--muffle=0", "--ticks=0", "--", "0,0.8,50"], port=port
                )
            )
            self.assertTrue(played_event.wait(timeout=2.0))
            self.assertEqual(len(played), 2)
            self.assertAlmostEqual(float(np.max(np.abs(played[1]))), 0.75, places=4)

            played_event.clear()
            st, play_res = self._http(
                "POST", port, "/api/play", {"melody": "question", "use_mic": False, "timbre": "marimba"}
            )
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(play_res)["ok"])
            self.assertTrue(played_event.wait(timeout=2.0))
            played_event.clear()

            st, _ = self._http("POST", port, "/api/play", {"notes": "0,0.8,50 4,0.8,50", "use_mic": False})
            self.assertEqual(st, 200)
            self.assertTrue(played_event.wait(timeout=2.0))
            self.assertEqual(len(played), 4)

            st, _ = self._http("POST", port, "/api/play", {"notes": "badnote", "use_mic": False})
            self.assertEqual(st, 400)

    def test_idle_exit_unless_keep_alive(self):
        with mock.patch.object(daemon, "DAEMON_IDLE_S", 1.0), self.running_daemon() as (port, token, _played, _ev):
            auth = {"X-Conso-Token": token}
            self._http("POST", port, "/api/controls", {"keep_alive": True}, auth)
            time.sleep(1.6)
            self.assertTrue(self.daemon_thread.is_alive())

            self._http("POST", port, "/api/controls", {"keep_alive": False}, auth)
            self.daemon_thread.join(timeout=3.0)
            self.assertFalse(self.daemon_thread.is_alive())

    def test_dashboard_play_spatial_reaches_playback(self):
        with self.running_daemon() as (port, _token, _played, played_event):
            st, _ = self._http(
                "POST",
                port,
                "/api/play",
                {"notes": "0,0.8,50", "use_mic": False, "pan": -0.5, "muffle": 0.7, "ticks": 2},
            )
            self.assertEqual(st, 200)
            self.assertTrue(played_event.wait(timeout=2.0))
            self.assertEqual(self.spatial_calls[-1][0], (-0.5, 0.7, 2))

    def test_daemon_resolves_spatial_from_cwd_lineage_and_term(self):
        with (
            mock.patch.object(spatial, "detect_spatial", return_value=(-0.6, 0.7, 1, "ok")) as detect,
            self.running_daemon(spatial_fn=beep.resolve_spatial) as (port, _token, played, played_event),
        ):
            st, _ = self._http(
                "POST",
                port,
                "/api/play",
                {"argv": ["--cwd=/work/foo", "--lineage=42,7", "--term=vscode", "--", "0,0.8,50"]},
            )
            self.assertEqual(st, 200)
            self.assertTrue(played_event.wait(timeout=2.0))
        detect.assert_called_once_with("/work/foo", lineage=[42, 7], term="vscode", console_hwnd=None)
        self.assertGreater(len(played[0]), int(audio.SAMPLE_RATE * audio.TIMBRES["sine"].ring_s))

    def test_port_audio_error_reinitializes_and_retries(self):
        with (
            mock.patch.object(audio, "reset_device") as reset,
            mock.patch.object(haptics, "tap") as tap,
            self.running_daemon(play_errors=[audio.sd.PortAudioError("device lost")]) as (
                port,
                _token,
                played,
                played_event,
            ),
        ):
            self.assertTrue(beep.send_to_daemon(["--root", "440", "--ticks=2", "--", "0,0.8,50"], port=port))
            self.assertTrue(played_event.wait(timeout=2.0))
            self.assertEqual(len(played), 1)
            reset.assert_called_once_with()
            tap.assert_called_once_with(2)

    def test_typing_holds_queue_then_plays_in_order(self):
        waiting = threading.Event()
        quiet = threading.Event()

        def typing_wait(stop, *, since=None):
            waiting.set()
            while not quiet.wait(0.01):
                if stop():
                    return False
            return not stop()

        with self.running_daemon(typing_wait=typing_wait) as (port, _token, played, played_event):
            for notes in ("0,0.8,50", "0,0.8,50 4,0.8,50"):
                st, _ = self._http("POST", port, "/api/play", {"argv": ["--wait-idle", "--", *notes.split()]})
                self.assertEqual(st, 200)
            self.assertTrue(waiting.wait(2.0))
            self.assertEqual(played, [])
            quiet.set()
            deadline = time.monotonic() + 2.0
            while len(played) < 2 and time.monotonic() < deadline:
                played_event.wait(0.01)
                played_event.clear()
            self.assertEqual(len(played), 2)
            self.assertLess(len(played[0]), len(played[1]))

    def test_newer_sound_from_same_live_ancestor_drops_older(self):
        waiting = threading.Event()
        quiet = threading.Event()

        def typing_wait(stop, *, since=None):
            waiting.set()
            while not quiet.wait(0.01):
                if stop():
                    return False
            return not stop()

        requests = (("11,5", "0,0.8,50"), ("12,5", "0,0.8,50 4,0.8,50"), ("13,7", "0,0.8,50 4,0.8,50 7,0.8,50"))
        with (
            mock.patch.object(hostwin, "parent_map", return_value={}),
            mock.patch.object(hostwin, "_alive", side_effect=lambda line, i, _p: line[i] in (5, 7)),
            self.running_daemon(typing_wait=typing_wait) as (port, _token, played, played_event),
        ):
            for lineage, notes in requests:
                self._http(
                    "POST", port, "/api/play", {"argv": [f"--lineage={lineage}", "--wait-idle", "--", *notes.split()]}
                )
                if lineage != "13,7":
                    self.assertTrue(waiting.wait(2.0))
                    waiting.clear()
            quiet.set()
            deadline = time.monotonic() + 2.0
            while len(played) < 2 and time.monotonic() < deadline:
                played_event.wait(0.01)
                played_event.clear()
            time.sleep(0.1)
            self.assertEqual(len(played), 2)
            self.assertLess(len(played[0]), len(played[1]))

    def test_superseded_queued_mic_request_skips_mic_resolution(self):
        waiting = threading.Event()
        quiet = threading.Event()

        def typing_wait(stop, *, since=None):
            waiting.set()
            while not quiet.wait(0.01):
                if stop():
                    return False
            return not stop()

        with (
            mock.patch.object(hostwin, "parent_map", return_value={}),
            mock.patch.object(hostwin, "_alive", side_effect=lambda line, i, _p: line[i] in (5, 7)),
            mock.patch.object(audio.MicRing, "ensure_stream", return_value=False) as ensure_stream,
            self.running_daemon(typing_wait=typing_wait) as (port, _token, played, played_event),
        ):
            self._http("POST", port, "/api/play", {"argv": ["--lineage=11,5", "--wait-idle", "--", "0,0.8,50"]})
            self.assertTrue(waiting.wait(2.0))
            self._http("POST", port, "/api/play", {"argv": ["--lineage=12,7", "--mic", "--", "0,0.8,50", "4,0.8,50"]})
            self._http(
                "POST", port, "/api/play", {"argv": ["--lineage=13,7", "--", "0,0.8,50", "4,0.8,50", "7,0.8,50"]}
            )
            quiet.set()
            deadline = time.monotonic() + 2.0
            while len(played) < 2 and time.monotonic() < deadline:
                played_event.wait(0.01)
                played_event.clear()
            time.sleep(0.1)
            self.assertEqual(len(played), 2)
            self.assertLess(len(played[0]), len(played[1]))
            ensure_stream.assert_not_called()

    def test_play_skips_typing_gate_without_flag(self):
        typing_wait = mock.Mock(return_value=False)
        with self.running_daemon(typing_wait=typing_wait) as (port, _token, _played, played_event):
            self._http("POST", port, "/api/play", {"argv": ["--", "0,0.8,50"]})
            self.assertTrue(played_event.wait(2.0))
            typing_wait.assert_not_called()

    def test_version_mismatch_rejects_and_stops_daemon(self):
        with self.running_daemon() as (port, _token, played, _played_event):
            st, body = self._http("POST", port, "/api/play", {"argv": ["--", "0,0.8,50"], "version": "0.0.0"})
            self.assertEqual(st, 409)
            self.assertEqual(json.loads(body)["version"], daemon.__version__)
            self.daemon_thread.join(timeout=3.0)
            self.assertFalse(self.daemon_thread.is_alive())
        self.assertEqual(played, [])

    def test_listener_plays_the_sound_that_started_it(self):
        with self.running_daemon(notes=["0,0.8,50"]) as (_port, _token, _played, played_event):
            self.assertTrue(played_event.wait(2.0))

    def test_dashboard_play_skips_typing_gate(self):
        typing_wait = mock.Mock(return_value=False)
        with self.running_daemon(typing_wait=typing_wait) as (port, _token, played, played_event):
            self._http("POST", port, "/api/play", {"melody": "done", "use_mic": False})
            self.assertTrue(played_event.wait(2.0))
            typing_wait.assert_not_called()

    def test_dashboard_play_bypasses_held_queue(self):
        waiting = threading.Event()
        quiet = threading.Event()

        def typing_wait(stop, *, since=None):
            waiting.set()
            while not quiet.wait(0.01):
                if stop():
                    return False
            return not stop()

        with self.running_daemon(typing_wait=typing_wait) as (port, _token, played, played_event):
            self._http("POST", port, "/api/play", {"argv": ["--wait-idle", "--", *beep.MELODIES["done"]]})
            self.assertTrue(waiting.wait(2.0))
            self._http("POST", port, "/api/play", {"melody": "done", "use_mic": False})
            self.assertTrue(played_event.wait(2.0))
            self.assertEqual(len(played), 1)
            _, body = self._http("GET", port, "/api/status")
            self.assertEqual(json.loads(body)["queue"], 1)
            quiet.set()

    def test_pending_sound_uses_volume_changes_including_auto(self):
        for override, expected in ((0.0, 0.0), (0.65, 0.65), (None, 0.8)):
            with self.subTest(override=override):
                waiting = threading.Event()
                quiet = threading.Event()

                def typing_wait(stop, *, since=None, waiting=waiting, quiet=quiet):
                    waiting.set()
                    while not quiet.wait(0.01):
                        if stop():
                            return False
                    return not stop()

                with (
                    mock.patch.object(audio.MicRing, "resolve_for_args", return_value=(440, 0.25, "sine")),
                    mock.patch.object(audio.MicRing, "recent_gain", return_value=0.8) as auto_gain,
                    self.running_daemon(typing_wait=typing_wait) as (port, token, played, played_event),
                ):
                    auth = {"X-Conso-Token": token}
                    self._http("POST", port, "/api/controls", {"gain_override": 0.9}, auth)
                    self._http(
                        "POST", port, "/api/play", {"argv": ["--mic", "--wait-idle", "--", *beep.MELODIES["done"]]}
                    )
                    self.assertTrue(waiting.wait(2.0))
                    auto_gain.assert_not_called()
                    st, _ = self._http("POST", port, "/api/controls", {"gain_override": override}, auth)
                    self.assertEqual(st, 200)
                    quiet.set()
                    self.assertTrue(played_event.wait(2.0))
                    self.assertAlmostEqual(float(np.max(np.abs(played[0]))), expected, places=4)
                    self.assertEqual(auto_gain.call_count, int(override is None))

    def test_pending_sound_prevents_idle_exit_and_restarts_timer(self):
        waiting = threading.Event()
        quiet = threading.Event()
        ages = []

        def typing_wait(stop, *, since=None):
            ages.append(since)
            waiting.set()
            while not quiet.wait(0.01):
                if stop():
                    return False
            return not stop()

        with (
            mock.patch.object(daemon, "DAEMON_IDLE_S", 0.5),
            self.running_daemon(typing_wait=typing_wait) as (port, _token, played, played_event),
        ):
            self._http("POST", port, "/api/play", {"argv": ["--wait-idle", "--", *beep.MELODIES["done"]]})
            self.assertTrue(waiting.wait(2.0))
            time.sleep(0.7)
            self.assertTrue(self.daemon_thread.is_alive())
            self.assertEqual(played, [])
            self.assertIsNotNone(ages[0])
            _, body = self._http("GET", port, "/api/status")
            self.assertEqual(json.loads(body)["controls"]["idle_remaining_s"], 0.5)
            self.assertEqual(json.loads(body)["queue"], 1)
            quiet.set()
            self.assertTrue(played_event.wait(2.0))
            self.assertTrue(self.daemon_thread.is_alive())
            self.daemon_thread.join(timeout=2.0)
            self.assertFalse(self.daemon_thread.is_alive())

    def _wait_for_queue_clear(self, port):
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            _, body = self._http("GET", port, "/api/status")
            if json.loads(body)["queue"] == 0:
                return 0
            time.sleep(0.01)
        _, body = self._http("GET", port, "/api/status")
        return json.loads(body)["queue"]

    def _run_mute_or_shutdown_while_waiting(self, mute):
        waiting = threading.Event()
        quiet = threading.Event()

        def typing_wait(stop, *, since=None, waiting=waiting, quiet=quiet):
            waiting.set()
            while not quiet.wait(0.01):
                if stop():
                    return False
            return not stop()

        with self.running_daemon(typing_wait=typing_wait) as (port, token, played, _ev):
            self._http("POST", port, "/api/play", {"argv": ["--wait-idle", "--", *beep.MELODIES["done"]]})
            self.assertTrue(waiting.wait(2.0))
            if mute:
                self._http("POST", port, "/api/controls", {"muted": True}, {"X-Conso-Token": token})
                self.assertEqual(self._wait_for_queue_clear(port), 0)
                self.assertEqual(played, [])
            self._http("POST", port, "/api/stop", {}, {"X-Conso-Token": token})
            self.daemon_thread.join(timeout=2.0)
            self.assertFalse(self.daemon_thread.is_alive())
            self.assertEqual(played, [])

    def test_mute_and_shutdown_while_waiting_for_typing(self):
        for mute in (False, True):
            with self.subTest(mute=mute):
                self._run_mute_or_shutdown_while_waiting(mute)

    def _assert_serialized_playback(self, first_payload, second_payload):
        first_started = threading.Event()
        release_first = threading.Event()
        active = 0
        max_active = 0
        order = []
        lock = threading.Lock()

        def blocking_play(data, _sr, latency=None):
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
                idx = len(order)
                order.append(len(data))
            try:
                if idx == 0:
                    first_started.set()
                    release_first.wait(2.0)
            finally:
                with lock:
                    active -= 1

        with (
            self.running_daemon() as (port, _token, _played, _ev),
            mock.patch.object(audio.sd, "play", side_effect=blocking_play),
        ):
            self._http("POST", port, "/api/play", first_payload)
            self.assertTrue(first_started.wait(2.0))
            self._http("POST", port, "/api/play", second_payload)
            time.sleep(0.05)
            self.assertEqual(len(order), 1)
            release_first.set()
            deadline = time.monotonic() + 2.0
            while len(order) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(max_active, 1)
        self.assertEqual(len(order), 2)
        self.assertLess(order[0], order[1])

    def test_dashboard_play_waits_for_active_queued_playback(self):
        self._assert_serialized_playback(
            {"argv": ["--root", "440", "--", "0,0.8,50"]},
            {"notes": "0,0.8,50 4,0.8,50", "use_mic": False},
        )

    def test_dashboard_plays_serialize_without_overlap(self):
        self._assert_serialized_playback(
            {"notes": "0,0.8,50", "use_mic": False},
            {"notes": "0,0.8,50 4,0.8,50", "use_mic": False},
        )

    def test_pending_dashboard_play_blocks_idle_expiry(self):
        state = daemon._Daemon(None, None, {})
        stale = time.monotonic() - daemon.DAEMON_IDLE_S - 1
        state.enqueue_dashboard(mock.Mock(notes=[(0, 0.8, 50)]))
        state.activity["ts"] = stale
        with mock.patch.object(daemon, "idle_seconds", return_value=None):
            self.assertFalse(state.idle_expired())
            self.assertEqual(state.status()["controls"]["idle_remaining_s"], daemon.DAEMON_IDLE_S)
            state.dashboard_queue.put(None)
            with mock.patch.object(state, "play_request"):
                state.dashboard_loop()
            self.assertEqual(state.activity["playing"], 0)
            state.activity["ts"] = stale
            self.assertTrue(state.idle_expired())

    def test_daemon_without_wait_idle_or_status_does_not_init_input_idle(self):
        with (
            mock.patch.object(input_idle, "_idle_source", None),
            mock.patch.object(input_idle, "_platform_idle_seconds", return_value=lambda: 10.0) as init,
            self.running_daemon(notes=["0,0.8,50"]) as (_port, _token, _played, played_event),
        ):
            self.assertTrue(played_event.wait(2.0))
        init.assert_not_called()

    def test_bind_failure_plays_in_process(self):
        for flags, waits in (([], 0), (["--wait-idle"], 1)):
            with self.subTest(flags=flags):
                parser = beep.build_arg_parser()
                args = parser.parse_args(["--listen", "--root", "440", *flags, "--", "0,0.8,50"])
                holder = daemon._DaemonHTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
                try:
                    with (
                        mock.patch.object(audio, "play_notes") as play,
                        mock.patch.object(daemon, "wait_for_idle", return_value=True) as wait,
                    ):
                        rc = daemon.serve(
                            args, parser.parse_args, lambda req: (0.25, 0.0, 0), beep.MELODIES, port=holder.server_port
                        )
                        self.assertTrue(play.call_args.kwargs["before_play"]())
                finally:
                    holder.server_close()
                self.assertEqual(rc, 0)
                play.assert_called_once()
                self.assertEqual(play.call_args.args[2], args.notes)
                self.assertEqual(play.call_args.args[3:6], (0.25, 0.0, 0))
                self.assertEqual(wait.call_count, waits)

    def test_security(self):
        with self.running_daemon() as (port, token, _played, _played_event):
            st, _ = self._http("GET", port, "/api/status", headers={"Host": "evil.example:80"})
            self.assertEqual(st, 403)

            st, _ = self._http("GET", port, "/api/status", headers={"Origin": "http://evil.example"})
            self.assertEqual(st, 403)

            for protected in ("/api/controls", "/api/stop"):
                st, _ = self._http("POST", port, protected, {})
                self.assertEqual(st, 403)
                st, _ = self._http("POST", port, protected, {}, {"X-Conso-Token": "wrong"})
                self.assertEqual(st, 403)

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            conn.putrequest("POST", "/api/play")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(daemon.DAEMON_MAX_MSG_BYTES + 100))
            conn.endheaders()
            resp = conn.getresponse()
            resp.read()
            conn.close()
            self.assertEqual(resp.status, 413)
