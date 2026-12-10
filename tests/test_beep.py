import contextlib
import http.client
import http.server
import io
import json
import re
import sys
import threading
import time
import unittest
import warnings
from unittest import mock

import numpy as np

from conso_beep import (
    audio,
    beep,
    daemon,
    haptics,
    hostwin,
    spatial,
    spatial_linux,
    spatial_mac,
    typing_idle,
)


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
        argv = beep.play_argv(args, (0.0, 0.0, 0), args.notes)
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
        self.assertIn("--volume=0.8", beep.play_argv(args, (0.0, 0.0, 0), args.notes))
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


class AudioDspTest(unittest.TestCase):
    def test_fold_root(self):
        self.assertAlmostEqual(audio.fold_root(110.0), 440.0)
        self.assertAlmostEqual(audio.fold_root(840.0), 840.0)
        self.assertAlmostEqual(audio.fold_root(1680.0), 840.0)
        self.assertAlmostEqual(audio.fold_root(420.0), 840.0)
        self.assertAlmostEqual(audio.fold_root(400.0), 800.0)
        self.assertAlmostEqual(audio.fold_root(900.0), 450.0)

    def test_compute_chroma_unbiased_and_sine(self):
        rng = np.random.default_rng(0)
        noise = rng.standard_normal(audio.SAMPLE_RATE * 2).astype(np.float32)
        noise_chroma = audio.compute_chroma(noise, audio.SAMPLE_RATE)
        self.assertLess(noise_chroma.max() / noise_chroma.min(), 1.35)

        t = np.arange(audio.SAMPLE_RATE) / audio.SAMPLE_RATE
        sine = np.sin(2 * np.pi * 440.0 * t).astype(np.float32)
        sine_chroma = audio.compute_chroma(sine, audio.SAMPLE_RATE)
        self.assertEqual(int(np.argmax(sine_chroma)), 9)

    def test_key_signature_uniform_chroma_no_nan(self):
        uniform = np.ones(12) / 12.0
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            candidates = audio.key_signature_candidates(uniform)
        self.assertEqual(len(caught), 0)
        self.assertTrue(all(score == 0.0 for _, score in candidates))

    def test_detect_quiet_freq_in_band_and_avoids_tone(self):
        t = np.arange(audio.SAMPLE_RATE) / audio.SAMPLE_RATE
        tone = (np.sin(2 * np.pi * 500.0 * t) + 0.01 * np.sin(2 * np.pi * 700.0 * t)).astype(np.float32)
        freq = audio.detect_quiet_freq(tone, audio.SAMPLE_RATE)
        self.assertGreater(freq, audio.MAX_ROOT_HZ / 2)
        self.assertLessEqual(freq, audio.MAX_ROOT_HZ)
        self.assertGreater(abs(freq - 500.0), 50.0)

    def test_analyze_mic_short_buffer(self):
        short = np.full(441, 0.05, dtype=np.float32)
        root_hz, gain, timbre, _ = audio.analyze_mic("--mic", short)
        self.assertTrue(0 < root_hz <= 20000)
        self.assertTrue(0.25 <= gain <= 1.0)
        self.assertIn(timbre, audio.TIMBRES)

    def test_render_phrase_single_note_centered_and_compact(self):
        out = audio.render_phrase(440.0, [(0.0, 0.9, 99.0)])
        assert out is not None
        np.testing.assert_allclose(out[:, 0], out[:, 1])
        ring = int(audio.SAMPLE_RATE * audio.TIMBRES["sine"][2])
        lead = int(audio.SAMPLE_RATE * audio.LEAD_S)
        self.assertEqual(len(out), lead + ring)

        marimba_out = audio.render_phrase(440.0, [(0.0, 0.9, 99.0)], timbre="marimba")
        assert marimba_out is not None
        self.assertLess(len(marimba_out), len(out))

    def test_play_notes_constant_power_pan_and_mono_fallback(self):
        played = []
        notes = [(0.0, 0.9, 99.0)]
        with (
            mock.patch.object(audio, "supports_stereo_output", return_value=True),
            mock.patch.object(audio.sd, "play", side_effect=lambda data, sr, latency=None: played.append(data)),
        ):
            for pan in (-1.0, 0.0, 1.0):
                audio.play_notes(440.0, 0.25, notes, pan=pan, muffle=0.0, ticks=0, wait=False)
        energies = [float(np.sum(buf**2)) for buf in played]
        self.assertAlmostEqual(energies[0], energies[1], delta=energies[1] * 0.02)
        self.assertAlmostEqual(energies[2], energies[1], delta=energies[1] * 0.02)
        self.assertAlmostEqual(float(np.max(np.abs(played[0][:, 1]))), 0.0, places=5)
        self.assertAlmostEqual(float(np.max(np.abs(played[2][:, 0]))), 0.0, places=5)

        mono_played = []
        with (
            mock.patch.object(audio, "supports_stereo_output", return_value=False),
            mock.patch.object(audio.sd, "play", side_effect=lambda data, sr, latency=None: mono_played.append(data)),
        ):
            audio.play_notes(440.0, 0.25, notes, pan=-1.0, muffle=0.0, ticks=0, wait=False)
        self.assertEqual(mono_played[0].ndim, 1)
        self.assertAlmostEqual(float(np.max(np.abs(mono_played[0]))), 0.25, places=5)

    def test_play_notes_ticks_peak_and_length(self):
        played = []
        notes = [(0.0, 0.9, 99.0)]
        with (
            mock.patch.object(audio, "supports_stereo_output", return_value=True),
            mock.patch.object(audio.sd, "play", side_effect=lambda data, sr, latency=None: played.append(data)),
        ):
            audio.play_notes(440.0, 0.5, notes, ticks=0, wait=False)
            audio.play_notes(440.0, 0.5, notes, ticks=2, wait=False)
        tick_n = int(audio.SAMPLE_RATE * audio.TICK_MS / 1000)
        gap_n = len(audio.silence(audio.CLICK_GAP_MS))
        lead_n = len(audio.silence(audio.CLICK_LEAD_MS))
        self.assertEqual(len(played[1]) - len(played[0]), 2 * (tick_n + gap_n) + lead_n)
        np.testing.assert_allclose(played[1][:, 0], played[1][:, 1])
        self.assertAlmostEqual(float(np.max(np.abs(played[1][:tick_n]))), 0.5 * audio.TICK_VOL, places=4)
        self.assertEqual(float(np.max(np.abs(played[1][tick_n : tick_n + gap_n]))), 0.0)

    def test_play_notes_waits_before_output_and_honors_cancellation(self):
        def make_gate(lst, value):
            def gate():
                lst.append("gate")
                return value

            return gate

        for allowed in (False, True):
            order = []
            with (
                mock.patch.object(audio, "supports_stereo_output", return_value=True),
                mock.patch.object(audio.sd, "play", side_effect=lambda *a, o=order, **kw: o.append("play")),
                mock.patch.object(audio.sd, "wait") as wait,
            ):
                audio.play_notes(440, 0.25, [(0, 1, 50)], before_play=make_gate(order, allowed))
            self.assertEqual(order, ["gate", "play"] if allowed else ["gate"])
            self.assertEqual(wait.call_count, int(allowed))

    def test_gain_is_resolved_after_typing_gate(self):
        volume = [0.75]

        def gate():
            volume[0] = 0.0
            return True

        with (
            mock.patch.object(audio, "supports_stereo_output", return_value=True),
            mock.patch.object(audio.sd, "play") as play,
            mock.patch.object(audio.sd, "wait"),
        ):
            audio.play_notes(440, volume[0], [(0, 1, 50)], before_play=gate, get_gain=lambda: volume[0])
        self.assertEqual(float(np.max(np.abs(play.call_args.args[0]))), 0.0)

    def test_recent_gain_uses_latest_samples(self):
        ring = audio.MicRing()
        self.assertEqual(ring.recent_gain(1.0), audio.DEFAULT_GAIN)
        for level in (0.001, 0.1):
            samples = np.full((audio.SAMPLE_RATE, 1), level, dtype=np.float32)
            ring._on_audio(samples, len(samples), None, None)
            self.assertAlmostEqual(ring.recent_gain(1.0), audio.ambient_level(samples[:, 0])[1])

    def test_mic_ring_resolve_for_args_modes(self):
        parser = beep.build_arg_parser()
        sr = audio.SAMPLE_RATE
        rng = np.random.default_rng(3)
        ring = audio.MicRing()
        ring._on_audio((0.05 * rng.standard_normal((sr * 20, 1))).astype(np.float32), sr * 20, None, None)
        short = ring._slice_tail(1.0)
        quiet_root = audio.fold_root(audio.detect_quiet_freq(short, sr))
        _, ambient_gain = audio.ambient_level(short)
        analyzed = []

        def resolve(argv, state, **kw):
            def fake_state(buf):
                analyzed.append(len(buf))
                return state

            with (
                mock.patch.object(ring, "ensure_stream", return_value=True),
                mock.patch.object(ring, "_analyze_key_state", side_effect=fake_state),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                return ring.resolve_for_args(parser.parse_args(argv + ["--melody", "done"]), **kw)

        self.assertEqual(resolve(["--mic", "1"], ("talking", 0, 0.1)), (quiet_root, ambient_gain, "marimba"))
        self.assertEqual(analyzed[-1], int(audio.KEY_WINDOW_S * sr))
        self.assertEqual(resolve(["--mic", "1"], ("music", 9, 0.8)), (440.0, ambient_gain, "sine"))
        self.assertEqual(
            resolve(["--auto-key", "1"], ("talking", 7, 0.1)),
            (audio.fold_root(audio.key_root_hz(7)), ambient_gain, "sine"),
        )
        self.assertEqual(resolve(["--mic", "1"], ("silence", None, 0.0)), (440.0, ambient_gain, "sine"))
        self.assertEqual(
            resolve(["--mic", "1"], ("music", 9, 0.8), gain_override=0.6, timbre_override="marimba"),
            (440.0, 0.6, "marimba"),
        )

        self.assertEqual(
            resolve(["--mic", "1", "--tone", "marimba", "--default-root", "500"], ("silence", None, 0.0)),
            (500.0, ambient_gain, "marimba"),
        )

        root_hz, gain, timbre, _ = audio.analyze_mic("--avoid-speech", ring._slice_tail(1.5))
        self.assertEqual(resolve(["--avoid-speech", "1.5"], None), (audio.fold_root(root_hz), gain, timbre))

        with mock.patch.object(ring, "ensure_stream", return_value=False), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(
                ring.resolve_for_args(parser.parse_args(["--mic", "1", "--melody", "done"])),
                (440.0, audio.DEFAULT_GAIN, audio.DEFAULT_TIMBRE),
            )

    def test_framed_chroma_song_progression_and_noise_rejection(self):
        sr = audio.SAMPLE_RATE
        rng = np.random.default_rng(7)

        def chord(freqs, dur):
            t = np.arange(int(sr * dur)) / sr
            return sum(np.sin(2 * np.pi * f * t) + 0.5 * np.sin(4 * np.pi * f * t) for f in freqs) / len(freqs)

        song = np.concatenate(
            [
                chord([261.63, 329.63, 392.00], 3.0),
                chord([196.00, 246.94, 293.66], 3.0),
                chord([220.00, 261.63, 329.63], 3.0),
                chord([174.61, 220.00, 261.63], 3.0),
            ]
        ) + 0.5 * rng.standard_normal(sr * 12)
        for beat in range(24):
            i = int(beat * 0.5 * sr)
            song[i : i + 1500] += 2.5 * rng.standard_normal(1500) * np.exp(-np.arange(1500) / 350)

        pc, conf = audio.key_signature_candidates(audio.compute_chroma(song.astype(np.float32), sr))[0]
        self.assertEqual(audio.KEY_SIGNATURES[pc], "C / Am")
        self.assertGreaterEqual(conf, 0.55)

        noise = rng.standard_normal(sr * 12).astype(np.float32)
        _, noise_conf = audio.key_signature_candidates(audio.compute_chroma(noise, sr))[0]
        self.assertLess(noise_conf, 0.15)

    def test_mic_ring_hysteresis_mode_and_key(self):
        ring = audio.MicRing()
        dummy = np.ones(1024, dtype=np.float32)

        seq = [
            [(0, 0.70), (7, 0.65)],
            [(7, 0.28), (0, 0.25)],
            [(7, 0.73), (0, 0.70)],
            [(7, 0.80), (0, 0.65)],
            [(7, 0.18), (0, 0.12)],
        ]
        with (
            mock.patch.object(audio, "compute_chroma", return_value=np.ones(12) / 12),
            mock.patch.object(audio, "key_signature_candidates", side_effect=seq),
        ):
            self.assertEqual(ring._analyze_key_state(dummy), ("music", 0, 0.70))
            self.assertEqual(ring._analyze_key_state(dummy), ("music", 0, 0.25))
            self.assertEqual(ring._analyze_key_state(dummy), ("music", 0, 0.70))
            self.assertEqual(ring._analyze_key_state(dummy), ("music", 7, 0.80))
            self.assertEqual(ring._analyze_key_state(dummy)[0], "talking")

    def test_mic_ring_concurrent_stream_and_status(self):
        ring = audio.MicRing()
        ring._on_audio(np.full((audio.SAMPLE_RATE, 1), 0.05, dtype=np.float32), audio.SAMPLE_RATE, None, None)
        opened = []

        class FakeStream:
            active = True

            def start(self):
                opened.append(self)

            def close(self):
                self.active = False

        def slow_stream(**_kw):
            time.sleep(0.02)
            return FakeStream()

        barrier = threading.Barrier(4)
        errors = []

        def worker():
            try:
                barrier.wait()
                ring.ensure_stream()
            except Exception as exc:
                errors.append(exc)

        with mock.patch.object(audio.sd, "InputStream", side_effect=slow_stream):
            threads = [threading.Thread(target=worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(opened), 1)

        with ring.lock:
            ring.filled = 0
        with (
            mock.patch.object(ring, "ensure_stream", return_value=True),
            mock.patch.object(audio.time, "sleep", side_effect=lambda _s: ring.close()),
        ):
            self.assertIsNone(ring.recent(audio.DAEMON_MIN_MIC_S))
        self.assertFalse(ring.snapshot_status()["active"])

    def test_snapshot_status_does_not_mutate_key_state(self):
        ring = audio.MicRing()
        ring.stream = mock.Mock(active=True)
        sr = audio.SAMPLE_RATE
        t = np.arange(sr * 2) / sr
        ring._on_audio((0.05 * np.sin(2 * np.pi * 440.0 * t)[:, None]).astype(np.float32), sr * 2, None, None)

        snap = ring.snapshot_status()
        self.assertTrue(snap["active"])
        self.assertEqual((ring._mode, ring._locked_key), ("idle", None))

        ring._mode = "music"
        ring._locked_key = 0
        ring._status_cache = None
        with mock.patch.object(audio, "compute_chroma", return_value=np.zeros(12)):
            self.assertEqual(ring.snapshot_status()["mode"], "silence")
        self.assertEqual((ring._mode, ring._locked_key), ("music", 0))

        ring._status_cache = None
        with (
            mock.patch.object(audio, "compute_chroma", return_value=np.ones(12) / 12),
            mock.patch.object(audio, "key_signature_candidates", return_value=[(7, 0.1), (0, 0.05)]),
        ):
            self.assertEqual(ring.snapshot_status()["mode"], "talking")
        self.assertEqual((ring._mode, ring._locked_key), ("music", 0))

        ring._status_cache = None
        with (
            mock.patch.object(audio, "compute_chroma", return_value=np.ones(12) / 12),
            mock.patch.object(audio, "key_signature_candidates", return_value=[(7, 0.9), (0, 0.5)]),
        ):
            self.assertEqual(ring.snapshot_status()["key"], audio.KEY_SIGNATURES[7])
        self.assertEqual((ring._mode, ring._locked_key), ("music", 0))


class DaemonHttpTest(unittest.TestCase):
    @contextlib.contextmanager
    def running_daemon(self, play_errors=(), typing_wait=None, notes=()):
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
            mock.patch.object(daemon.sd, "InputStream", return_value=FakeStream(), create=True),
            mock.patch.object(audio.sd, "InputStream", return_value=FakeStream()),
            mock.patch.object(audio.sd, "play", side_effect=fake_play),
            mock.patch.object(audio.sd, "wait"),
            mock.patch.object(daemon, "wait_for_idle", side_effect=typing_wait or (lambda stop=None, **kw: True)),
            mock.patch.object(audio, "supports_stereo_output", return_value=True),
        ):
            t = threading.Thread(
                target=daemon.serve,
                args=(args, parser.parse_args, fake_spatial, beep.MELODIES),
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

    def test_port_audio_error_reinitializes_and_retries(self):
        with (
            mock.patch.object(daemon.sd, "_terminate") as term,
            mock.patch.object(daemon.sd, "_initialize") as init,
            mock.patch.object(haptics, "tap") as tap,
            self.running_daemon(play_errors=[daemon.sd.PortAudioError("device lost")]) as (
                port,
                _token,
                played,
                played_event,
            ),
        ):
            self.assertTrue(beep.send_to_daemon(["--root", "440", "--ticks=2", "--", "0,0.8,50"], port=port))
            self.assertTrue(played_event.wait(timeout=2.0))
            self.assertEqual(len(played), 1)
            term.assert_called_once()
            init.assert_called_once()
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

    def test_daemon_without_wait_idle_or_status_does_not_init_typing_idle(self):
        with (
            mock.patch.object(typing_idle, "_idle_source", None),
            mock.patch.object(typing_idle, "_platform_idle_seconds", return_value=lambda: 10.0) as init,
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
                    beep.dispatch_play(args, (0, 0, 2), args.notes)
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
                beep.dispatch_play(args, (0, 0, 0), args.notes)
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
                    argv = beep.play_argv(args, (0.0, 0.0, 0), args.notes)
                self.assertEqual("--wait-idle" in argv, expected)
                self.assertEqual(parser.parse_args(argv).wait_idle, expected)

    def test_fallback_spawns_listener_when_daemon_unavailable(self):
        args = beep.build_arg_parser().parse_args(["--root", "440", "--", "0,0.8,50"])
        placement = (0.5, 0.0, 0)
        with mock.patch.object(beep, "lineage", return_value=[42, 7]):
            expected = ["--listen", *beep.play_argv(args, placement, args.notes)]
            self.assertIn("--lineage=42,7", expected)
            with (
                mock.patch.object(beep.socket, "create_connection", side_effect=ConnectionRefusedError),
                mock.patch.object(beep, "spawn_detached") as spawn,
            ):
                beep.dispatch_play(args, placement, args.notes)
            spawn.assert_called_once_with(expected)

            conn = mock.MagicMock()
            conn.__enter__.return_value = conn
            conn.recv.side_effect = TimeoutError
            with (
                mock.patch.object(beep.socket, "create_connection", return_value=conn),
                mock.patch.object(beep, "spawn_detached") as spawn,
            ):
                beep.dispatch_play(args, placement, args.notes)
            conn.sendall.assert_called_once()
            spawn.assert_not_called()

            for status in (None, 500, 200):
                with (
                    mock.patch.object(beep, "http_post_json", return_value=(status, None)),
                    mock.patch.object(beep, "spawn_detached") as spawn,
                ):
                    beep.dispatch_play(args, placement, args.notes)
                spawn.assert_not_called()

            for status in (400, 404):
                with (
                    mock.patch.object(beep, "http_post_json", return_value=(status, None)),
                    mock.patch.object(beep, "spawn_detached") as spawn,
                ):
                    beep.dispatch_play(args, placement, args.notes)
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
            expected = beep.play_argv(args, placement, args.notes)
            with (
                mock.patch.object(beep, "http_post_json", side_effect=ConnectionRefusedError) as post,
                mock.patch.object(beep, "spawn_detached") as spawn,
            ):
                beep.dispatch_play(args, placement, args.notes, port=51234)
            self.assertEqual(post.call_args.kwargs["port"], 51234)
            spawn.assert_called_once_with(["--listen", "--port=51234", *expected])

        with mock.patch.object(daemon, "serve", return_value=0) as serve:
            self.assertEqual(beep.main(["--listen", "--port", "51234"]), 0)
        self.assertEqual(serve.call_args.kwargs["port"], 51234)

    def test_main_scans_process_table_once_for_spatial_and_lineage(self):
        with (
            mock.patch.object(hostwin, "parent_map", return_value={77: 10}) as parent_map,
            mock.patch.object(spatial, "detect_spatial", return_value=(0.0, 0.0, 0, "ok")) as detect,
            mock.patch.object(beep, "dispatch_play") as dispatch,
        ):
            self.assertEqual(beep.main(["--", "0,0.8,50"]), 0)
        parent_map.assert_called_once_with()
        self.assertEqual(detect.call_args.kwargs["parents"], {77: 10})
        self.assertEqual(dispatch.call_args.kwargs["parents"], {77: 10})


class SpatialTest(unittest.TestCase):
    def test_compute_monitor_pan_layouts(self):
        self.assertEqual(spatial.compute_monitor_pan([(1, 0, 0, 1920, 1080)], 1), (0.0, 1, 1))

        side_by_side = [(1, -1920, 0, 0, 1080), (2, 0, 0, 1920, 1080), (3, 1920, 0, 3840, 1080)]
        self.assertEqual(spatial.compute_monitor_pan(side_by_side, 1), (-0.6, 1, 3))
        self.assertEqual(spatial.compute_monitor_pan(side_by_side, 2), (0.0, 2, 3))
        self.assertEqual(spatial.compute_monitor_pan(side_by_side, 3), (0.6, 3, 3))

        stacked = [(1, 0, 0, 1920, 1080), (2, 0, 1080, 3440, 2520)]
        self.assertEqual(spatial.compute_monitor_pan(stacked, 1), (0.0, 1, 1))
        self.assertEqual(spatial.compute_monitor_pan(stacked, 2), (0.0, 1, 1))

    def test_pick_best_window(self):
        candidates = [(10, "README.md - foo - Visual Studio Code"), (20, "index.ts - bar - Visual Studio Code")]
        self.assertEqual(spatial.pick_best_window(candidates, "C:/work/foo"), 10)
        tie = [(10, "foo - Code"), (20, "foo - Code")]
        self.assertIsNone(spatial.pick_best_window(tie, "C:/work/foo"))

    def test_resolve_spatial_values(self):
        self.assertEqual(spatial.resolve_spatial_values(-0.6, 0, True, "monitor 1/3"), (-0.6, 0.0, 0, "monitor 1/3"))
        self.assertEqual(spatial.resolve_spatial_values(0.0, -2, False), (-1.0, 0.85, 2, "desktop -2"))
        self.assertEqual(spatial.resolve_spatial_values(0.3, None, False), (0.3, 0.70, 1, "other desktop"))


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
            self.assertEqual(hostwin.lineage(789), [789, 123])
        for exc in (FileNotFoundError(), hostwin.subprocess.TimeoutExpired("ps", 0.3)):
            with (
                mock.patch.object(hostwin.sys, "platform", "linux"),
                mock.patch.object(hostwin.subprocess, "run", side_effect=exc),
            ):
                self.assertEqual(hostwin.parent_map(), {})

    def test_lineage_flag_drops_invalid_pids(self):
        args = beep.build_arg_parser().parse_args([f"--lineage=0,1,{2**31},-4,,42", "--", "0,0.8,50"])
        self.assertEqual(args.lineage, [42])

    def test_find_host_prefers_ancestor_then_term_program(self):
        windows = [(1, 99, "Firefox", "foo"), (2, 30, "Terminal", "foo"), (3, 77, "Code", "foo - Code")]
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

        def find(self, env, parents=None, console=None, pid=99):
            with (
                mock.patch.object(spatial_win, "_enum_app_windows", return_value=self.WINDOWS),
                mock.patch.object(spatial_win, "snapshot_processes", return_value=self.PROCS),
                mock.patch.object(spatial_win, "_console_host_hwnd", return_value=console),
                mock.patch.object(spatial_win.os, "getpid", return_value=pid),
                mock.patch.dict(spatial_win.os.environ, env, clear=True),
            ):
                return spatial_win._find_host_hwnd("C:/work/foo", parents=parents if parents is not None else {})

        def test_ancestor_beats_console_and_env_hint(self):
            self.assertEqual(self.find({"TERM_PROGRAM": "vscode"}, parents={99: 30, 30: 1}, console=3), 4)

        def test_console_host_beats_env_hint(self):
            self.assertEqual(self.find({"TERM_PROGRAM": "vscode"}, console=3), 3)

        def test_tied_vscode_hint_stays_within_hinted_windows(self):
            self.assertIsNone(self.find({"TERM_PROGRAM": "vscode"}))

        def test_windows_terminal_hint_picks_terminal_window(self):
            self.assertEqual(self.find({"WT_SESSION": "x"}), 3)

        def test_no_hint_picks_best_of_all_windows(self):
            self.assertEqual(self.find({}), 4)


class MacBackendTest(unittest.TestCase):
    SPACES = [
        {"Current Space": {"id64": 3}, "Spaces": [{"id64": 3}, {"id64": 4}, {"id64": 9}]},
        {"Current Space": {"ManagedSpaceID": 7}, "Spaces": [{"ManagedSpaceID": 7}]},
    ]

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

    def test_unsupported_wayland_and_backend_errors_fall_back(self):
        with mock.patch.dict(
            "os.environ", {"WAYLAND_DISPLAY": "wayland-0", "SWAYSOCK": "", "HYPRLAND_INSTANCE_SIGNATURE": ""}
        ):
            self.assertEqual(spatial_linux.detect(None)[:3], (0.0, 0.0, 0))
        with (
            mock.patch.object(spatial.sys, "platform", "linux"),
            mock.patch.object(spatial_linux, "detect", side_effect=OSError),
        ):
            self.assertEqual(spatial.detect_spatial("/x"), (0.0, 0.0, 0, "fallback"))


class HapticsTest(unittest.TestCase):
    def test_taps_follow_gate(self):
        hits = []
        with (
            mock.patch.object(haptics, "actuator", return_value=lambda: hits.append(1)),
            mock.patch.object(haptics.threading, "Thread", side_effect=lambda target, daemon: mock.Mock(start=target)),
            mock.patch.object(haptics.time, "sleep"),
        ):
            self.assertFalse(haptics.with_taps(lambda: False, 3)())
            self.assertTrue(haptics.with_taps(lambda: True, 3)())
            self.assertTrue(haptics.with_taps(lambda: True, 0)())
        self.assertEqual(len(hits), 3)

    def test_taps_fire_once_per_gate(self):
        with mock.patch.object(haptics, "tap") as tap:
            before_play = haptics.with_taps(lambda: True, 2)
            self.assertTrue(before_play())
            self.assertTrue(before_play())
        tap.assert_called_once_with(2)

    def test_no_actuator_off_mac(self):
        haptics._load_actuator.cache_clear()
        with mock.patch.object(haptics.sys, "platform", "linux"):
            self.assertIsNone(haptics.actuator())
            with mock.patch.object(haptics.threading, "Thread") as thread:
                haptics.warm()
            thread.assert_not_called()
        haptics._load_actuator.cache_clear()


if __name__ == "__main__":
    unittest.main()
