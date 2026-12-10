import contextlib
import io
import threading
import time
import unittest
import warnings
from unittest import mock

import numpy as np

from conso_beep import audio, beep, constants


class AudioDspTest(unittest.TestCase):
    def test_timbres_use_named_tuples(self):
        sine = constants.TIMBRES["sine"]
        self.assertIsInstance(sine, constants.Timbre)
        self.assertIsInstance(sine.partials[0], constants.Partial)
        self.assertEqual(sine.ring_s, 0.34)
        self.assertGreater(sine.partials[0].weight, 0.0)

    def test_reset_device_reinitializes_sounddevice(self):
        order = []
        with (
            mock.patch.object(audio.sd, "_terminate", side_effect=lambda: order.append("terminate")),
            mock.patch.object(audio.sd, "_initialize", side_effect=lambda: order.append("initialize")),
        ):
            audio.reset_device()
        self.assertEqual(order, ["terminate", "initialize"])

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
        ring = int(audio.SAMPLE_RATE * audio.TIMBRES["sine"].ring_s)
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
