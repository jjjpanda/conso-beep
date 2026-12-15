import math
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from conso_beep import mic, room, synth


class TestSynth(unittest.TestCase):
    def test_snap_to_scale(self):
        cases = [
            (0, 0),
            (1, 0),
            (2, 2),
            (3, 2),
            (4, 4),
            (5, 5),
            (6, 5),
            (7, 7),
            (11, 11),
            (12, 12),
            (-1, -1),
            (-2, -3),
            (-12, -12),
        ]
        for semitones, expected in cases:
            with self.subTest(semitones=semitones):
                self.assertEqual(synth.snap_to_scale(semitones), expected)

    def test_fold_root(self):
        self.assertEqual(synth.fold_root(440.0), 440.0)
        self.assertEqual(synth.fold_root(220.0), 440.0)
        self.assertEqual(synth.fold_root(420.0), 840.0)
        self.assertEqual(synth.fold_root(840.0), 840.0)
        self.assertEqual(synth.fold_root(880.0), 440.0)
        self.assertEqual(synth.fold_root(1760.0), 440.0)
        self.assertEqual(synth.fold_root(110.0), 440.0)
        self.assertEqual(synth.fold_root(500.0, max_hz=400.0), 250.0)

    def test_pan_gains(self):
        gl_c, gr_c = synth.pan_gains(0.0)
        self.assertAlmostEqual(gl_c, math.cos(math.pi / 4.0), places=7)
        self.assertAlmostEqual(gr_c, math.sin(math.pi / 4.0), places=7)

        gl_l, gr_l = synth.pan_gains(-1.0)
        self.assertAlmostEqual(gl_l, 1.0, places=7)
        self.assertAlmostEqual(gr_l, 0.0, places=7)

        gl_r, gr_r = synth.pan_gains(1.0)
        self.assertAlmostEqual(gl_r, 0.0, places=7)
        self.assertAlmostEqual(gr_r, 1.0, places=7)

        self.assertEqual(synth.pan_gains(-5.0), synth.pan_gains(-1.0))
        self.assertEqual(synth.pan_gains(5.0), synth.pan_gains(1.0))

        for pan in (-1.0, -0.5, 0.0, 0.5, 1.0):
            gl, gr = synth.pan_gains(pan)
            self.assertAlmostEqual(gl * gl + gr * gr, 1.0, places=7)

    def test_render_phrase_rest_only(self):
        self.assertIsNone(synth.render_phrase(440.0, []))
        self.assertIsNone(synth.render_phrase(440.0, [(0, 0.0, 1 / 8), (4, 0.0, 1 / 8)]))

    def test_render_phrase_stereo_multi_note(self):
        out = synth.render_phrase(440.0, [(0, 0.8, 1 / 8), (4, 0.9, 1 / 6)], timbre="marimba")
        self.assertIsNotNone(out)
        assert out is not None
        self.assertEqual(out.ndim, 2)
        self.assertEqual(out.shape[1], 2)
        self.assertGreater(out.shape[0], 0)
        self.assertTrue(np.isfinite(out).all())
        self.assertGreater(float(np.abs(out).max()), 0.0)
        self.assertFalse(np.allclose(out[:, 0], out[:, 1]))

    def test_beat_length_snaps_room_beat_near_default(self):
        self.assertEqual(synth.beat_length(), 625.0)
        self.assertEqual(synth.beat_length(500.0), 500.0)
        self.assertEqual(synth.beat_length(250.0), 500.0)
        self.assertEqual(synth.beat_length(1000.0), 500.0)
        self.assertEqual(synth.beat_length(400.0), 800.0)
        self.assertAlmostEqual(synth.beat_length(440.0), 625.0 * synth.TEMPO_FIT[1])
        self.assertAlmostEqual(synth.beat_length(450.0), 625.0 * synth.TEMPO_FIT[0])

    def test_render_phrase_spaces_notes_by_beat_fraction(self):
        for beat_ms, gap_ms in ((None, 78.125), (400.0, 100.0)):
            with self.subTest(beat_ms=beat_ms), patch.object(synth, "place") as place:
                synth.render_phrase(440.0, [(0, 1, 1 / 8), (4, 1, 1 / 8)], beat_ms=beat_ms)
                first, second = (c.args[2] for c in place.call_args_list)
                self.assertEqual(second - first, round(synth.SAMPLE_RATE * gap_ms / 1000))

    def test_reset_device_handles_missing_private_hooks(self):
        with patch.object(synth, "sd", SimpleNamespace()):
            self.assertFalse(synth.reset_device())

        term = MagicMock()
        init = MagicMock()
        with patch.object(synth, "sd", SimpleNamespace(_terminate=term, _initialize=init)):
            self.assertTrue(synth.reset_device())
        term.assert_called_once_with()
        init.assert_called_once_with()


class TestMicRing(unittest.TestCase):
    def test_on_audio_skips_when_lock_held(self):
        ring = mic.MicRing()
        samples = np.ones((128, 1), dtype=np.float32)
        with ring._cond:
            ring._on_audio(samples, 128, None, None)
        self.assertEqual(ring.filled, 0)
        self.assertEqual(ring.pos, 0)


class TestRoom(unittest.TestCase):
    def test_compute_chroma_and_key_signature_c_major(self):
        t = np.arange(synth.SAMPLE_RATE) / synth.SAMPLE_RATE
        tones = [261.63, 293.66, 329.63, 349.23, 392.00, 440.00, 493.88]
        buf = np.sum([np.sin(2 * np.pi * f * t) for f in tones], axis=0).astype(np.float32)
        chroma = room.compute_chroma(buf, synth.SAMPLE_RATE)
        self.assertAlmostEqual(float(chroma.sum()), 1.0, places=5)
        candidates = room.key_signature_candidates(chroma)
        self.assertEqual(candidates[0][0], 0)
        self.assertEqual(room.KEY_SIGNATURES[candidates[0][0]], "C / Am")
        self.assertGreater(candidates[0][1], 0.8)

    def test_detect_tempo(self):
        sr = synth.SAMPLE_RATE
        rng = np.random.default_rng(0)
        x = 0.05 * rng.standard_normal(15 * sr)
        hit = np.sin(2 * np.pi * 440 * np.arange(2000) / sr) * np.exp(-np.arange(2000) / sr * 60)
        for onset in np.arange(0, 14.5, 0.4):
            x[int(onset * sr) : int(onset * sr) + 2000] += hit
        bpm, conf = room.detect_tempo(x.astype(np.float32), sr)
        assert bpm is not None
        self.assertAlmostEqual(bpm, 150, delta=3)
        self.assertGreater(conf, mic.TEMPO_CONFIDENCE_THRESHOLD)
        self.assertLess(room.detect_tempo(rng.standard_normal(15 * sr), sr)[1], mic.TEMPO_CONFIDENCE_THRESHOLD)
        self.assertEqual(room.detect_tempo(np.zeros(sr), sr), (None, 0.0))

    def test_compute_chroma_silence_and_empty(self):
        empty = np.array([], dtype=np.float32)
        silent = np.zeros(synth.SAMPLE_RATE, dtype=np.float32)
        self.assertTrue(np.all(room.compute_chroma(empty, synth.SAMPLE_RATE) == 0.0))
        self.assertTrue(np.all(room.compute_chroma(silent, synth.SAMPLE_RATE) == 0.0))

    def test_detect_quiet_freq_notched(self):
        t = np.arange(synth.SAMPLE_RATE) / synth.SAMPLE_RATE
        tones = [f for f in range(420, 845, 10) if not (560 <= f <= 640)]
        buf = np.sum([np.sin(2 * np.pi * f * t) for f in tones], axis=0).astype(np.float32)
        freq = room.detect_quiet_freq(buf, synth.SAMPLE_RATE, quiet=True)
        self.assertGreaterEqual(freq, 555.0)
        self.assertLessEqual(freq, 645.0)

    def test_detect_quiet_freq_silence_fallback(self):
        silent = np.zeros(synth.SAMPLE_RATE, dtype=np.float32)
        self.assertEqual(room.detect_quiet_freq(silent, synth.SAMPLE_RATE, quiet=True, default=512.0), 512.0)

    def test_talking_uses_default_root_and_music_uses_key(self):
        self.assertEqual(room.pick_from_key("--mic", 512.0, "talking", 7, 0.2)[0], 512.0)
        self.assertEqual(room.pick_from_key("--mic", 512.0, "music", 7, 0.6)[0], room.key_root_hz(7))

    def test_ambient_level(self):
        silent_db, silent_gain = room.ambient_level(np.zeros(synth.SAMPLE_RATE, dtype=np.float32))
        self.assertLess(silent_db, -100.0)
        self.assertEqual(silent_gain, room.AMBIENT_GAIN[0])

        loud_db, loud_gain = room.ambient_level(np.full(synth.SAMPLE_RATE, 0.5, dtype=np.float32))
        self.assertAlmostEqual(loud_db, 20.0 * math.log10(0.5), places=3)
        self.assertEqual(loud_gain, room.AMBIENT_GAIN[1])

        mid_db, mid_gain = room.ambient_level(np.full(synth.SAMPLE_RATE, 0.01, dtype=np.float32))
        self.assertAlmostEqual(mid_db, -40.0, places=2)
        self.assertAlmostEqual(mid_gain, 0.625, places=2)

        short_db, short_gain = room.ambient_level(np.full(100, 0.01, dtype=np.float32))
        self.assertAlmostEqual(short_db, -40.0, places=2)
        self.assertAlmostEqual(short_gain, 0.625, places=2)
