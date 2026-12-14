import math
import sys

import numpy as np
import sounddevice as sd

from .constants import DEFAULT_GAIN, DEFAULT_ROOT_HZ, MAX_ROOT_HZ, TIMBRES
from .synth import DEFAULT_TIMBRE, DIATONIC_MASK, SAMPLE_RATE, fold_root

AMBIENT_DB = (-55.0, -25.0)
AMBIENT_GAIN = (0.25, 1.0)
AMBIENT_FRAME_S = 0.05
AMBIENT_PERCENTILE = 50
MUSIC_CONFIDENCE_THRESHOLD = 0.4
CHROMA_FMIN, CHROMA_FMAX = 130.0, 2100.0
CHROMA_FFT = 8192
CHROMA_HOP = 4096
TONAL_SMOOTH_HZ = 150.0
TONAL_NOISE_GATE = 1.2
QUIET_SMOOTH_HZ = 30.0
TEMPO_FRAME = 1024
TEMPO_BPM_RANGE = (70.0, 180.0)

KEY_SIGNATURES = [
    "C / Am",
    "Db / Bbm",
    "D / Bm",
    "Eb / Cm",
    "E / C#m",
    "F / Dm",
    "F# / D#m",
    "G / Em",
    "Ab / Fm",
    "A / F#m",
    "Bb / Gm",
    "B / G#m",
]
DIATONIC_WEIGHTS = np.array([1.04, 0.0, 0.96, 0.0, 1.00, 0.98, 0.0, 1.02, 0.0, 1.01, 0.0, 0.95], dtype=float)


def record_audio(seconds, sample_rate=SAMPLE_RATE):
    print(f"[beep] recording {seconds:.1f}s...", file=sys.stderr)
    try:
        buf = sd.rec(int(seconds * sample_rate), samplerate=sample_rate, channels=1, dtype="float32")
        sd.wait()
    except sd.PortAudioError:
        print("[beep] no mic available; skipping recording", file=sys.stderr)
        return None
    return buf[:, 0]


def compute_chroma(buffer, sample_rate, fmin=CHROMA_FMIN, fmax=CHROMA_FMAX):
    if len(buffer) == 0:
        return np.zeros(12)
    buf = buffer.astype(np.float64, copy=False)
    sig_rms = float(np.sqrt(np.mean(buf**2)))
    if sig_rms < 1e-7:
        return np.zeros(12)
    buf = buf / sig_rms

    if len(buf) < CHROMA_FFT:
        frames = buf[None, :]
        win = np.hanning(len(buf))
    else:
        n_frames = 1 + (len(buf) - CHROMA_FFT) // CHROMA_HOP
        idx = np.arange(CHROMA_FFT)[None, :] + (np.arange(n_frames) * CHROMA_HOP)[:, None]
        frames = buf[idx]
        win = np.hanning(CHROMA_FFT)

    mag = np.abs(np.fft.rfft(frames * win, axis=1))
    freqs = np.fft.rfftfreq(frames.shape[1], 1 / sample_rate)
    df = sample_rate / frames.shape[1]
    k_smooth = max(3, min(mag.shape[1], int(round(TONAL_SMOOTH_HZ / df)) | 1))
    pad_left = (k_smooth + 1) // 2
    pad_right = k_smooth - pad_left
    cs = np.cumsum(np.pad(mag, ((0, 0), (pad_left, pad_right)), mode="edge"), axis=1, dtype=np.float64)
    baseline = (cs[:, k_smooth:] - cs[:, :-k_smooth]) / k_smooth
    excess = np.maximum(mag - TONAL_NOISE_GATE * baseline, 0.0) / (baseline + 1e-9)
    tonal_log = np.log1p(2.0 * excess)

    mask = (freqs >= fmin) & (freqs <= fmax)
    f, v = freqs[mask], tonal_log[:, mask]
    if len(f) == 0:
        return np.zeros(12)

    pc = np.round(69 + 12 * np.log2(f / 440.0)).astype(int) % 12
    w = 1.0 / f
    frame_chroma = np.zeros((v.shape[0], 12), dtype=np.float64)
    for k in range(12):
        cols = pc == k
        if cols.any():
            wk = w[cols]
            frame_chroma[:, k] = (v[:, cols] @ wk) / wk.sum()

    totals = frame_chroma.sum(axis=1)
    med = float(np.median(totals))
    active = frame_chroma[totals > max(med * 0.2, 1e-12)]
    if len(active) == 0:
        return np.zeros(12)

    normed = active / active.sum(axis=1, keepdims=True)
    chroma = normed.mean(axis=0)
    total = chroma.sum()
    return chroma / total if total > 0 else chroma


def key_signature_candidates(chroma):
    if chroma.sum() == 0:
        return [(t, 0.0) for t in range(12)]
    results = []
    for t in range(12):
        in_scale = float(np.dot(chroma, np.roll(DIATONIC_MASK, t)))
        conf = max(0.0, min(1.0, (in_scale - 7.0 / 12.0) / (5.0 / 12.0)))
        tie = float(np.dot(chroma, np.roll(DIATONIC_WEIGHTS, t)))
        results.append((t, conf, tie))
    results.sort(key=lambda x: (round(x[1], 4), x[2]), reverse=True)
    return [(t, conf) for t, conf, _ in results]


def format_key_candidates(candidates, n=3):
    return ", ".join(f"{KEY_SIGNATURES[t]} ({c:.2f})" for t, c in candidates[:n])


def detect_tempo(buffer, sample_rate):
    n = len(buffer) // TEMPO_FRAME
    rate = sample_rate / TEMPO_FRAME
    min_lag, max_lag = (int(60 * rate / bpm) for bpm in reversed(TEMPO_BPM_RANGE))
    if n < 2 * max_lag + 2:
        return None, 0.0
    frames = buffer[: n * TEMPO_FRAME].reshape(n, TEMPO_FRAME) * np.hanning(TEMPO_FRAME)
    flux = np.maximum(np.diff(np.log1p(np.abs(np.fft.rfft(frames, axis=1))), axis=0), 0.0).sum(axis=1)
    flux -= flux.mean()
    acf = np.fft.irfft(np.abs(np.fft.rfft(flux, 2 * len(flux))) ** 2)[: len(flux)]
    if acf[0] <= 1e-12:
        return None, 0.0
    acf /= acf[0]
    lag = min_lag + int(np.argmax(acf[min_lag : max_lag + 1]))
    a, b, c = acf[lag - 1], acf[lag], acf[lag + 1]
    bend = 2 * b - a - c
    exact = lag + (0.5 * (c - a) / bend if bend > 0 else 0.0)
    return float(60 * rate / exact), max(0.0, float(b))


def key_root_hz(pc):
    return 440.0 * 2 ** ((pc - 9) / 12)


def best_key(buffer, sample_rate, quiet=False, default=DEFAULT_ROOT_HZ):
    chroma = compute_chroma(buffer, sample_rate)
    if chroma.sum() == 0:
        if not quiet:
            print(f"[beep] no signal detected; falling back to {default:g} Hz", file=sys.stderr)
        return None
    candidates = key_signature_candidates(chroma)
    if not quiet:
        print(f"[beep] key signatures: {format_key_candidates(candidates)}", file=sys.stderr)
    return candidates[0]


def detect_key(buffer, sample_rate, default=DEFAULT_ROOT_HZ):
    key = best_key(buffer, sample_rate, default=default)
    if key is None:
        return default, DEFAULT_TIMBRE, "silence"
    pc, _ = key
    return key_root_hz(pc), "sine", f"detected key={KEY_SIGNATURES[pc]}"


def detect_quiet_region(buffer, sample_rate, default=DEFAULT_ROOT_HZ):
    return detect_quiet_freq(buffer, sample_rate, default=default), "marimba", "quietest region"


def detect_quiet_freq(
    buffer,
    sample_rate,
    band=(MAX_ROOT_HZ / 2, MAX_ROOT_HZ),
    smooth_hz=QUIET_SMOOTH_HZ,
    quiet=False,
    default=DEFAULT_ROOT_HZ,
):
    windowed = buffer * np.hanning(len(buffer))
    mag = np.abs(np.fft.rfft(windowed))
    freqs = np.fft.rfftfreq(len(buffer), 1 / sample_rate)
    freq_res = sample_rate / len(buffer)
    k = max(1, round(smooth_hz / freq_res))
    smoothed = np.convolve(mag, np.ones(k) / k, mode="same")

    mask = (freqs > band[0]) & (freqs <= band[1])
    band_freqs = freqs[mask]
    if len(band_freqs) == 0:
        if not quiet:
            print(f"[beep] no signal detected; falling back to {default:g} Hz", file=sys.stderr)
        return default

    score = np.zeros_like(band_freqs)
    for p in TIMBRES["marimba"].partials:
        score += p.weight * np.interp(band_freqs * p.ratio, freqs, smoothed)
    if score.max() < 1e-6:
        if not quiet:
            print(f"[beep] no signal detected; falling back to {default:g} Hz", file=sys.stderr)
        return default
    if score.min() > 0.8 * score.mean():
        if not quiet:
            print(f"[beep] no clear spectral gap; falling back to {default:g} Hz", file=sys.stderr)
        return default
    return float(band_freqs[np.argmin(score)])


def pick_from_key(flag, buffer, sample_rate, default, mode, pc, conf):
    if pc is None:
        return default, DEFAULT_TIMBRE, "silence"
    if flag == "--auto-key" or mode == "music":
        label = "detected key=" if flag == "--auto-key" else "music: "
        return key_root_hz(pc), "sine", f"{label}{KEY_SIGNATURES[pc]} (confidence {conf:.2f})"
    return (
        detect_quiet_freq(buffer, sample_rate, default=default),
        "marimba",
        f"talking: no clear key signature (confidence {conf:.2f}), using quietest region",
    )


def classify_mic(buffer, sample_rate, default=DEFAULT_ROOT_HZ):
    key = best_key(buffer, sample_rate, default=default)
    if key is None:
        return default, DEFAULT_TIMBRE, "silence"
    pc, conf = key
    mode = "music" if conf >= MUSIC_CONFIDENCE_THRESHOLD else "talking"
    return pick_from_key("--mic", buffer, sample_rate, default, mode, pc, conf)


MIC_ANALYZERS = {"--auto-key": detect_key, "--avoid-speech": detect_quiet_region, "--mic": classify_mic}


def ambient_level(buffer):
    frame = int(SAMPLE_RATE * AMBIENT_FRAME_S)
    if len(buffer) < frame:
        floor_rms = float(np.sqrt(np.mean(buffer**2))) if len(buffer) else 0.0
    else:
        frames = buffer[: len(buffer) // frame * frame].reshape(-1, frame)
        floor_rms = float(np.percentile(np.sqrt(np.mean(frames**2, axis=1)), AMBIENT_PERCENTILE))
    level_db = 20 * math.log10(max(floor_rms, 1e-9))
    gain = float(np.interp(level_db, AMBIENT_DB, AMBIENT_GAIN))
    return level_db, gain


def analyze_mic(flag, buffer, default_root=DEFAULT_ROOT_HZ):
    root_hz, timbre, what = MIC_ANALYZERS[flag](buffer, SAMPLE_RATE, default=default_root)
    level_db, gain = ambient_level(buffer)
    return root_hz, gain, timbre, f"{what}, ambient {level_db:.0f} dBFS"


def _overrides(args, gain, timbre, desc, gain_override, timbre_override):
    if getattr(args, "volume", None) is not None:
        gain, desc = args.volume, f"{desc}, --volume"
    if gain_override is not None:
        gain = max(0.0, min(1.0, float(gain_override)))
        desc = f"{desc}, override"
    timbre = next((t for t in (timbre_override, getattr(args, "tone", None)) if t in TIMBRES), timbre)
    return gain, timbre, desc


def _default_root(args):
    return getattr(args, "default_root", None) or DEFAULT_ROOT_HZ


def resolve_mic(args, source=record_audio, gain_override=None, timbre_override=None, analyzer=None):
    mic_modes = (("--auto-key", args.auto_key), ("--avoid-speech", args.avoid_speech), ("--mic", args.mic))
    for flag, seconds in mic_modes:
        if seconds is None:
            continue
        buf = source(seconds)
        if buf is None:
            root_hz, gain, timbre, what = _default_root(args), DEFAULT_GAIN, DEFAULT_TIMBRE, "default (no mic)"
        else:
            if analyzer is None:
                root_hz, gain, timbre, what = analyze_mic(flag, buf, default_root=_default_root(args))
            else:
                root_hz, gain, timbre, what = analyzer(flag, seconds, buf, _default_root(args))
            if what.startswith("silence"):
                root_hz = _default_root(args)
        desc = f"{what} ({flag} {seconds:.1f}s)"
        break
    else:
        root_hz, desc = (args.root, "--root") if args.root is not None else (_default_root(args), "default")
        gain, timbre = DEFAULT_GAIN, DEFAULT_TIMBRE

    gain, timbre, desc = _overrides(args, gain, timbre, desc, gain_override, timbre_override)

    root_hz = fold_root(root_hz)
    print(f"[beep] root={root_hz:.2f} Hz gain={gain:.2f} tone={timbre} ({desc})", file=sys.stderr)
    return root_hz, gain, timbre
