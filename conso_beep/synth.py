import math

import numpy as np
import sounddevice as sd

from .constants import MAX_ROOT_HZ, TIMBRES, Partial

PortAudioError = sd.PortAudioError

SAMPLE_RATE = 44100
DEFAULT_TIMBRE = "sine"
RELEASE_S = 0.025
TAIL_S = 0.04
TEMPO = 0.93
TEMPO_FIT = (0.75, 1.33)
LEAD_S = 0.002
STEREO_SPREAD = 0.24
TICK_HZ = 2200.0
TICK_VOL = 1.0
TICK_MS = 12
LOW_CUT_HZ = 467.0
CLICK_GAP_MS = 85
CLICK_LEAD_MS = 60

DIATONIC_MASK = np.array([1, 0, 1, 0, 1, 1, 0, 1, 0, 1, 0, 1], dtype=float)
SCALE_DEGREES = (*np.flatnonzero(DIATONIC_MASK).tolist(), 12)


def snap_to_scale(semitones):
    octave, offset = divmod(semitones, 12)
    return 12 * octave + min(SCALE_DEGREES, key=lambda d: (abs(d - offset), d))


def semitone_to_hz(root_hz, semitones):
    return root_hz * 2 ** (semitones / 12)


def fold_root(freq, max_hz=MAX_ROOT_HZ):
    while freq > max_hz:
        freq /= 2
    while freq <= max_hz / 2:
        freq *= 2
    return freq


def spectral_filter(mono, response, sample_rate=SAMPLE_RATE):
    freqs = np.fft.rfftfreq(len(mono), 1 / sample_rate)
    return np.fft.irfft(np.fft.rfft(mono) * response(freqs), len(mono))


def low_cut(mono, cutoff=LOW_CUT_HZ):
    return spectral_filter(mono, lambda f: (f / cutoff) ** 2 / (1 + (f / cutoff) ** 2))


def apply_muffle(mono, amount):
    if amount <= 0.0 or not mono.any():
        return mono

    cutoff = 1500.0 - 1000.0 * amount
    out = spectral_filter(mono, lambda f: 1 / (1 + (f / cutoff) ** 2))
    out_peak = np.abs(out).max()
    if out_peak <= 0.0:
        return np.zeros_like(mono, dtype=np.float32)
    return (out * (np.abs(mono).max() / out_peak)).astype(np.float32)


def pan_gains(pan):
    clamped = max(-1.0, min(1.0, float(pan)))
    theta = (clamped + 1.0) * (math.pi / 4.0)
    return (math.cos(theta), math.sin(theta))


def pan_stereo(mono, pan):
    gl, gr = pan_gains(pan)
    return np.column_stack((mono * gl, mono * gr)).astype(np.float32)


def supports_stereo_output():
    try:
        dev = sd.query_devices(kind="output")
        if isinstance(dev, dict):
            return dev.get("max_output_channels", 2) >= 2
    except Exception:
        pass
    return True


def reset_device() -> bool:
    terminate = getattr(sd, "_terminate", None)
    initialize = getattr(sd, "_initialize", None)
    if not callable(terminate) or not callable(initialize):
        return False
    try:
        terminate()
        initialize()
        return True
    except Exception:
        return False


def bell(freq, num_samples, partials, attack_s):
    t = np.arange(num_samples) / SAMPLE_RATE
    body = sum(p.weight * np.sin(2 * np.pi * freq * p.ratio * t) * np.exp(-t / p.decay_s) for p in partials)
    att_n = max(1, min(num_samples, int(SAMPLE_RATE * attack_s)))
    env = np.ones(num_samples, dtype=np.float64)
    env[:att_n] = 0.5 * (1 - np.cos(np.pi * np.arange(att_n) / att_n))
    rel_n = min(num_samples, int(SAMPLE_RATE * RELEASE_S))
    env[num_samples - rel_n :] *= 0.5 * (1 + np.cos(np.pi * np.arange(rel_n) / rel_n))
    return body * env


def place(out, mono, onset, pan):
    n = min(len(mono), len(out) - onset)
    if n > 0:
        out[onset : onset + n] += pan_stereo(mono[:n], pan)


def tempo_scale(notes, beat_ms=None):
    gaps = [ms for *_, ms in notes[:-1] if ms > 0]
    if not beat_ms or not gaps:
        return TEMPO
    step = TEMPO * sum(gaps) / len(gaps)
    grid = beat_ms * 2 ** round(math.log2(step / beat_ms))
    return TEMPO * min(max(grid / step, TEMPO_FIT[0]), TEMPO_FIT[1])


def render_phrase(root_hz, notes, timbre=DEFAULT_TIMBRE, beat_ms=None):
    spec = TIMBRES.get(timbre, TIMBRES[DEFAULT_TIMBRE])
    ring = int(SAMPLE_RATE * spec.ring_s)
    lead = int(SAMPLE_RATE * LEAD_S)
    scale = tempo_scale(notes, beat_ms)
    starts = [lead + round(SAMPLE_RATE * ms * scale / 1000) for ms in np.cumsum([0] + [ms for *_, ms in notes])]
    voiced = [(semi, vol, start) for (semi, vol, _), start in zip(notes, starts[:-1], strict=True) if vol > 0]
    if not voiced:
        return None

    total = max(starts[-1], voiced[-1][2] + ring)
    out = np.zeros((total, 2))
    spread = STEREO_SPREAD if len(voiced) > 1 else 0.0
    for k, (semi, vol, onset) in enumerate(voiced):
        freq, pan = semitone_to_hz(root_hz, snap_to_scale(semi)), spread * (-1) ** k
        place(out, vol * bell(freq, ring, spec.partials, spec.attack_s), onset, pan)
    return out


def silence(ms):
    return np.zeros(int(SAMPLE_RATE * ms / 1000), dtype=np.float32)


def play_notes(
    root_hz,
    gain,
    notes,
    pan=0.0,
    muffle=0.0,
    ticks=0,
    wait=True,
    timbre=DEFAULT_TIMBRE,
    before_play=None,
    get_gain=None,
    beat_ms=None,
):
    audio = render_phrase(root_hz, notes, timbre=timbre, beat_ms=beat_ms)
    if audio is None:
        return
    audio = np.stack([apply_muffle(low_cut(channel), muffle) for channel in audio.T], axis=1)
    audio /= max(np.abs(audio).max(), 1e-9)
    if ticks:
        tick_s = TICK_MS / 1000
        tick = bell(TICK_HZ, int(SAMPLE_RATE * tick_s), (Partial(1, 1.0, tick_s / 3),), tick_s / 6)
        tick *= TICK_VOL / max(np.abs(tick).max(), 1e-9)
        click = np.concatenate([tick, silence(CLICK_GAP_MS)] * ticks + [silence(CLICK_LEAD_MS)])
        audio = np.concatenate([np.column_stack((click, click)), audio])
    if supports_stereo_output():
        gl, gr = pan_gains(pan)
        audio = audio * (np.array([gl, gr], dtype=np.float32) * math.sqrt(2))
    else:
        audio = audio.mean(axis=1)
        audio = audio / max(np.abs(audio).max(), 1e-9)
    tail_n = int(SAMPLE_RATE * TAIL_S)
    if audio.ndim == 2:
        audio = np.concatenate([audio, np.zeros((tail_n, audio.shape[1]), dtype=np.float32)])
    else:
        audio = np.concatenate([audio, np.zeros(tail_n, dtype=np.float32)])
    if before_play is not None and not before_play():
        return
    if get_gain is not None:
        gain = get_gain()
    audio = np.clip(audio * gain, -1.0, 1.0)
    sd.play(audio.astype(np.float32), SAMPLE_RATE, latency="low")
    if wait:
        sd.wait()
