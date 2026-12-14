import threading
import time

import numpy as np
import sounddevice as sd

from .constants import DEFAULT_GAIN, DEFAULT_ROOT_HZ, MAX_RECORD_SECONDS
from .room import (
    KEY_SIGNATURES,
    MUSIC_CONFIDENCE_THRESHOLD,
    ambient_level,
    analyze_mic,
    compute_chroma,
    detect_quiet_freq,
    detect_tempo,
    key_root_hz,
    key_signature_candidates,
    pick_from_key,
    resolve_mic,
)
from .synth import SAMPLE_RATE, fold_root

KEY_WINDOW_S = 15.0
MUSIC_EXIT_THRESHOLD = 0.25
TEMPO_CONFIDENCE_THRESHOLD = 0.2
KEY_SWITCH_MARGIN = 0.06
DAEMON_MIN_MIC_S = 0.5
DAEMON_COLD_WAIT_S = 0.6
PLAYBACK_MUTE_TAIL_S = 0.15
STATUS_CACHE_TTL_S = 1.0


class MicRing:
    def __init__(self):
        self.ring = np.zeros(int(MAX_RECORD_SECONDS * SAMPLE_RATE), dtype=np.float32)
        self.pos = 0
        self.filled = 0
        self.stream = None
        self.mute_until = 0.0
        self.lock = threading.Lock()
        self._cond = threading.Condition(self.lock)
        self._state_lock = threading.Lock()
        self._waiters = 0
        self._status_cache = None
        self._status_ts = 0.0
        self._mode = "idle"
        self._locked_key = None

    def close(self):
        with self._state_lock:
            self._close_locked()

    def _close_locked(self):
        with self._cond:
            stream = self.stream
            self.stream = None
            self._status_cache = None
            self._cond.notify_all()
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass

    def _on_audio(self, indata, frames, _time, _status):
        if time.monotonic() < self.mute_until:
            return
        src = indata[:, 0]
        if frames >= len(self.ring):
            src = src[-len(self.ring) :]
            frames = len(self.ring)
        if not self._cond.acquire(blocking=False):
            return
        try:
            pos = self.pos
            first = min(frames, len(self.ring) - pos)
            self.ring[pos : pos + first] = src[:first]
            if first < frames:
                self.ring[: frames - first] = src[first:]
            self.pos = (pos + frames) % len(self.ring)
            self.filled = min(len(self.ring), self.filled + frames)
            if self._waiters:
                self._cond.notify_all()
        finally:
            self._cond.release()

    def ensure_stream(self):
        with self._state_lock:
            stream = self.stream
            if stream is not None and stream.active:
                return True
            self._close_locked()
            with self.lock:
                self.pos = 0
                self.filled = 0
            self._mode = "idle"
            self._locked_key = None
            try:
                stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=self._on_audio)
                stream.start()
                self.stream = stream
                return True
            except sd.PortAudioError:
                return False

    def mute_playback(self):
        self.mute_until = float("inf")

    def unmute_playback(self):
        self.mute_until = time.monotonic() + PLAYBACK_MUTE_TAIL_S

    def _slice_tail_locked(self, seconds):
        filled = self.filled
        n = min(int(seconds * SAMPLE_RATE), filled)
        if n <= 0:
            return None
        pos = self.pos
        if pos >= n:
            return self.ring[pos - n : pos].copy()
        head = n - pos
        return np.concatenate((self.ring[len(self.ring) - head :], self.ring[:pos]))

    def _slice_tail(self, seconds):
        with self.lock:
            return self._slice_tail_locked(seconds)

    def recent(self, seconds):
        if not self.ensure_stream():
            return None
        min_samples = max(1, int(min(seconds, DAEMON_MIN_MIC_S) * SAMPLE_RATE))
        deadline = time.monotonic() + DAEMON_COLD_WAIT_S
        while True:
            with self._state_lock:
                stream = self.stream
            if stream is None or not stream.active:
                return None
            with self._cond:
                if self.filled >= min_samples:
                    return self._slice_tail_locked(seconds)
                if self.stream is None:
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._waiters += 1
                try:
                    self._cond.wait(timeout=remaining)
                finally:
                    self._waiters -= 1

    def recent_gain(self, seconds):
        buffer = self._slice_tail(seconds)
        return DEFAULT_GAIN if buffer is None else ambient_level(buffer)[1]

    def _analyze_key_state(self, key_buf, *, update=True):
        chroma = compute_chroma(key_buf, SAMPLE_RATE)
        if chroma.sum() == 0:
            if update:
                with self._state_lock:
                    self._mode = "silence"
                    self._locked_key = None
            return ("silence", None, 0.0)

        candidates = key_signature_candidates(chroma)
        top_pc, top_conf = candidates[0]
        with self._state_lock:
            if self._mode == "music":
                next_mode = "music" if top_conf >= MUSIC_EXIT_THRESHOLD else "talking"
            else:
                next_mode = "music" if top_conf >= MUSIC_CONFIDENCE_THRESHOLD else "talking"

            if next_mode != "music":
                next_key = None
                result = (next_mode, top_pc, top_conf)
            elif self._locked_key is None:
                next_key = top_pc
                result = ("music", next_key, top_conf)
            else:
                locked_conf = next((c for pc, c in candidates if pc == self._locked_key), top_conf)
                if top_conf >= locked_conf + KEY_SWITCH_MARGIN:
                    next_key = top_pc
                    result = ("music", next_key, top_conf)
                else:
                    next_key = self._locked_key
                    result = ("music", next_key, locked_conf)

            if update:
                self._mode = next_mode
                self._locked_key = next_key
            return result

    def _analyze(self, flag, seconds, short_buf, default_root):
        if flag == "--avoid-speech":
            return analyze_mic(flag, short_buf, default_root=default_root)
        key_buf = self._slice_tail(max(seconds, KEY_WINDOW_S))
        mode, pc, conf = self._analyze_key_state(key_buf if key_buf is not None else short_buf)
        level_db, gain = ambient_level(short_buf)
        root_hz, timbre, what = pick_from_key(flag, short_buf, SAMPLE_RATE, default_root, mode, pc, conf)
        return root_hz, gain, timbre, f"{what}, ambient {level_db:.0f} dBFS"

    def _tempo(self):
        buf = self._slice_tail(KEY_WINDOW_S)
        return (None, 0.0) if buf is None else detect_tempo(buf, SAMPLE_RATE)

    def room_beat_ms(self):
        with self._state_lock:
            if self._mode != "music":
                return None
        bpm, conf = self._tempo()
        return 60000 / bpm if bpm and conf >= TEMPO_CONFIDENCE_THRESHOLD else None

    def resolve_for_args(self, args, gain_override=None, timbre_override=None):
        return resolve_mic(args, self.recent, gain_override, timbre_override, self._analyze)

    def snapshot_status(self, seconds=2.0):
        now = time.monotonic()
        with self._state_lock:
            if self.stream is None or not self.stream.active:
                return {
                    "active": False,
                    "ambient_db": None,
                    "key": None,
                    "key_confidence": None,
                    "bpm": None,
                    "bpm_confidence": None,
                    "quiet_hz": None,
                    "root_hz": None,
                    "gain": DEFAULT_GAIN,
                    "mode": "idle",
                }
            if self._status_cache is not None and now - self._status_ts < STATUS_CACHE_TTL_S:
                return dict(self._status_cache)

        short_buf = self._slice_tail(seconds)
        if short_buf is None or len(short_buf) == 0:
            return {
                "active": True,
                "ambient_db": None,
                "key": None,
                "key_confidence": None,
                "bpm": None,
                "bpm_confidence": None,
                "quiet_hz": None,
                "root_hz": DEFAULT_ROOT_HZ,
                "gain": DEFAULT_GAIN,
                "mode": "silence",
            }

        level_db, gain = ambient_level(short_buf)
        quiet_hz = detect_quiet_freq(short_buf, SAMPLE_RATE, quiet=True)
        key_buf = self._slice_tail(max(seconds, KEY_WINDOW_S))
        mode, pc, conf = self._analyze_key_state(key_buf if key_buf is not None else short_buf, update=False)
        if pc is None:
            key_str, key_conf, raw_root = None, 0.0, DEFAULT_ROOT_HZ
        else:
            key_str = KEY_SIGNATURES[pc]
            key_conf = round(float(conf), 3)
            raw_root = key_root_hz(pc) if mode == "music" else quiet_hz

        bpm, bpm_conf = self._tempo()
        snapshot = {
            "active": True,
            "ambient_db": round(float(level_db), 1),
            "key": key_str,
            "key_confidence": key_conf,
            "bpm": None if bpm is None else round(bpm),
            "bpm_confidence": round(bpm_conf, 3),
            "quiet_hz": round(float(quiet_hz), 1),
            "root_hz": round(float(fold_root(raw_root)), 2),
            "gain": round(float(gain), 3),
            "mode": mode,
        }
        with self._state_lock:
            if self.stream is not None and self.stream.active:
                self._status_cache = snapshot
                self._status_ts = time.monotonic()
        return dict(snapshot)
