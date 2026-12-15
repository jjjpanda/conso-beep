import argparse
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from .constants import MAX_RECORD_SECONDS, MAX_TICKS, TIMBRES

DEFAULT_AUTO_KEY_SECONDS = 2.0
DEFAULT_AVOID_SPEECH_SECONDS = 1.5
DEFAULT_MIC_SECONDS = 2.0
MAX_INPUT_ROOT_HZ = 20000.0
NOTE_LIMITS = ((-48.0, 48.0, "semitones"), (0.0, 1.0, "vol"), (0.0, 16.0, "beats"))

NOTE_LETTER_SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
NOTE_NAME_RE = re.compile(r"^([A-Ga-g])([#b]?)(-?\d+)$")

MELODIES: dict[str, tuple[str, ...]] = {
    "done": ("0,0.9,1/6",),
    "fail": ("0,0.9,1/8", "-3,0.95,1/8", "-7,1,1/3"),
    "tool-fail": ("5,0.7,1/8", "-1,0.7,1/3"),
    "permission": ("0,0.8,1/8", "7,0.9,1/8", "4,1,1/3"),
    "question": ("2,0.85,1/8", "5,0.95,1/6", "4,1,1/3"),
    "idle": ("0,0.9,1/8", "0,0.9,1/6", "-5,0.95,1/8"),
    "auth": ("0,1,1/12", "7,1,1/12", "5,1,3/8"),
    "alert": ("7,1,1/8", "2,1,1/8", "7,1,3/8"),
}

_PAYLOAD_FIELDS = (
    "root",
    "auto_key",
    "avoid_speech",
    "mic",
    "default_root",
    "volume",
    "tone",
    "pan",
    "muffle",
    "ticks",
    "cooldown",
    "lineage",
    "session",
    "cwd",
    "term",
    "console_hwnd",
)


def parse_note_name(name: str) -> float:
    m = NOTE_NAME_RE.match(name)
    if not m:
        raise ValueError(f"not a note name: {name!r}")
    letter, accidental, octave = m.groups()
    semitone = NOTE_LETTER_SEMITONES[letter.upper()]
    if accidental == "#":
        semitone += 1
    elif accidental == "b":
        semitone -= 1
    midi = 12 * (int(octave) + 1) + semitone
    return 440.0 * 2 ** ((midi - 69) / 12)


def parse_root(root_arg: str) -> float:
    try:
        hz = float(root_arg)
    except ValueError:
        try:
            hz = parse_note_name(root_arg)
        except (ValueError, OverflowError):
            hz = math.nan
    if not 0 < hz <= MAX_INPUT_ROOT_HZ:
        raise argparse.ArgumentTypeError(
            f"--root must be a Hz number in (0, {MAX_INPUT_ROOT_HZ:g}] or note name (e.g. 523.25, C5, F#4): got {root_arg!r}"
        )
    return hz


def parse_clamped_float(
    lo: float, hi: float, name: str, convert: Callable[[str], Any] = float
) -> Callable[[str], float]:
    def _parse(arg: str) -> float:
        try:
            val = float(convert(arg))
        except (ValueError, ZeroDivisionError, OverflowError):
            raise argparse.ArgumentTypeError(f"{name} must be a number between {lo} and {hi}: got {arg!r}") from None
        if not math.isfinite(val) or val < lo or val > hi:
            raise argparse.ArgumentTypeError(f"{name} must be between {lo} and {hi}: got {arg!r}")
        return val

    return _parse


def parse_positive_float(hi: float, name: str) -> Callable[[str], float]:
    def _parse(arg: str) -> float:
        try:
            val = float(arg)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a number in (0, {hi}]: got {arg!r}") from None
        if not math.isfinite(val) or val <= 0.0 or val > hi:
            raise argparse.ArgumentTypeError(f"{name} must be in (0, {hi}]: got {arg!r}")
        return val

    return _parse


def parse_note(arg: str) -> tuple[float, float, float]:
    parts = arg.split(",")
    if len(parts) != 3:
        raise argparse.ArgumentTypeError(f"expected semitones,vol,beats: got {arg!r}")
    converts = (float, float, Fraction)
    s, v, beats = (
        parse_clamped_float(*limits, convert)(p)
        for limits, convert, p in zip(NOTE_LIMITS, converts, parts, strict=True)
    )
    return (s, v, beats)


def parse_port(arg: str) -> int:
    try:
        port = int(arg)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"--port must be an integer between 1 and 65535: got {arg!r}")
    return port


def _as_float(val: object, name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} must be a number")
    result = float(val)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _check_clamped_float(val: object, lo: float, hi: float, name: str) -> float:
    result = _as_float(val, name)
    if result < lo or result > hi:
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return result


def _check_positive_float(val: object, hi: float, name: str) -> float:
    result = _as_float(val, name)
    if result <= 0.0 or result > hi:
        raise ValueError(f"{name} must be in (0, {hi}]")
    return result


def _check_int(val: object, name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{name} must be an integer")
    return val


def _parse_root_value(val: object, name: str) -> float:
    if isinstance(val, str):
        try:
            return parse_root(val)
        except argparse.ArgumentTypeError as e:
            raise ValueError(str(e)) from e
    return _check_positive_float(val, MAX_INPUT_ROOT_HZ, name)


def _parse_note_token(token: str) -> tuple[float, float, float]:
    try:
        return parse_note(token)
    except argparse.ArgumentTypeError as e:
        raise ValueError(str(e)) from e


def _parse_note_item(item: object) -> tuple[float, float, float]:
    if isinstance(item, str):
        return _parse_note_token(item)
    if not isinstance(item, (list, tuple)) or len(item) != 3:
        raise ValueError("each note must be 'semitones,vol,beats' or [semitones, vol, beats]")
    s, v, beats = (
        _check_clamped_float(val, lo, hi, name) for val, (lo, hi, name) in zip(item, NOTE_LIMITS, strict=True)
    )
    return (s, v, beats)


def _parse_notes(
    body: dict[str, Any], melodies: dict[str, tuple[str, ...]]
) -> tuple[list[tuple[float, float, float]], bool]:
    melody_name = body.get("melody")
    raw_notes = body.get("notes")
    is_dashboard = (
        melody_name is not None
        or isinstance(raw_notes, str)
        or (isinstance(raw_notes, list) and bool(raw_notes) and isinstance(raw_notes[0], str))
    )
    if melody_name is not None:
        if not isinstance(melody_name, str) or melody_name not in melodies:
            raise ValueError("unknown melody")
        notes = [_parse_note_token(token) for token in melodies[melody_name]]
    elif isinstance(raw_notes, str):
        notes = [_parse_note_token(token) for token in raw_notes.split()]
    elif isinstance(raw_notes, list):
        notes = [_parse_note_item(item) for item in raw_notes]
    elif raw_notes is None:
        raise ValueError("at least one note is required")
    else:
        raise ValueError("notes must be a string or list")
    if not notes:
        raise ValueError("at least one note is required")
    return notes, is_dashboard


def _parse_tone(body: dict[str, Any]) -> str | None:
    tone = body.get("tone")
    if tone is not None and (not isinstance(tone, str) or tone not in TIMBRES):
        raise ValueError(f"unknown tone: {tone!r}")
    timbre = body.get("timbre")
    if timbre is not None and timbre != "auto":
        if not isinstance(timbre, str) or timbre not in TIMBRES:
            raise ValueError(f"unknown timbre: {timbre!r}")
        if tone is None:
            tone = timbre
    return tone


def parse_session(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError("session must be a nonblank string of at most 256 characters")
    return value


def parse_lineage(raw_lineage: object) -> list[int] | None:
    if raw_lineage is None:
        return None
    if not isinstance(raw_lineage, list):
        raise ValueError("lineage must be a list of PIDs")
    lineage: list[int] = []
    for pid in raw_lineage:
        pid_int = _check_int(pid, "lineage pid")
        if not 1 < pid_int < 2**31:
            raise ValueError(f"invalid lineage pid: {pid!r}")
        lineage.append(pid_int)
    return lineage


@dataclass
class PlayRequest:
    notes: list[tuple[float, float, float]]
    root: float | None = None
    auto_key: float | None = None
    avoid_speech: float | None = None
    mic: float | None = None
    default_root: float | None = None
    volume: float | None = None
    tone: str | None = None
    pan: float | None = None
    muffle: float | None = None
    ticks: int | None = None
    wait_idle: bool = False
    cooldown: float | None = None
    lineage: list[int] | None = None
    session: str | None = None
    cwd: str | None = None
    term: str | None = None
    console_hwnd: int | None = None
    verbose: bool = False
    queued_at: float = 0.0
    superseded: bool = False
    started: bool = False
    phase: str = "waiting"
    played_at: float = 0.0
    snapshot: dict[str, Any] | None = None

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"notes": [[s, v, beats] for s, v, beats in self.notes]}
        for field in _PAYLOAD_FIELDS:
            val = getattr(self, field)
            if val is not None:
                payload[field] = val
        if self.wait_idle:
            payload["wait_idle"] = True
        return payload

    @classmethod
    def from_payload(cls, body: object, melodies: dict[str, tuple[str, ...]] = MELODIES) -> "PlayRequest":
        if not isinstance(body, dict):
            raise ValueError("expected JSON object")
        notes, is_dashboard = _parse_notes(body, melodies)

        root = _parse_root_value(body["root"], "root") if body.get("root") is not None else None
        auto_key = (
            _check_positive_float(body["auto_key"], MAX_RECORD_SECONDS, "auto_key")
            if body.get("auto_key") is not None
            else None
        )
        avoid_speech = (
            _check_positive_float(body["avoid_speech"], MAX_RECORD_SECONDS, "avoid_speech")
            if body.get("avoid_speech") is not None
            else None
        )
        mic = _check_positive_float(body["mic"], MAX_RECORD_SECONDS, "mic") if body.get("mic") is not None else None
        modes = [v for v in (root, auto_key, avoid_speech, mic) if v is not None]
        if len(modes) > 1:
            raise ValueError("at most one of root, auto_key, avoid_speech, mic may be set")

        if "use_mic" in body:
            use_mic = body["use_mic"]
            if not isinstance(use_mic, bool):
                raise ValueError("use_mic must be boolean")
        else:
            use_mic = is_dashboard
        if not modes and use_mic:
            mic = DEFAULT_MIC_SECONDS

        default_root = (
            _parse_root_value(body["default_root"], "default_root") if body.get("default_root") is not None else None
        )
        volume = _check_clamped_float(body["volume"], 0.0, 1.0, "volume") if body.get("volume") is not None else None
        tone = _parse_tone(body)
        pan = _check_clamped_float(body["pan"], -1.0, 1.0, "pan") if body.get("pan") is not None else None
        muffle = _check_clamped_float(body["muffle"], 0.0, 1.0, "muffle") if body.get("muffle") is not None else None

        ticks: int | None = None
        if body.get("ticks") is not None:
            ticks = _check_int(body["ticks"], "ticks")
            if not 0 <= ticks <= MAX_TICKS:
                raise ValueError(f"ticks must be between 0 and {MAX_TICKS}")

        if "wait_idle" in body:
            wait_idle = body["wait_idle"]
            if not isinstance(wait_idle, bool):
                raise ValueError("wait_idle must be boolean")
        else:
            wait_idle = False

        cooldown = (
            _check_clamped_float(body["cooldown"], 0.0, 60.0, "cooldown") if body.get("cooldown") is not None else None
        )
        lineage = parse_lineage(body.get("lineage"))

        cwd = body.get("cwd")
        if cwd is not None and not isinstance(cwd, str):
            raise ValueError("cwd must be a string")
        term = body.get("term")
        if term is not None and not isinstance(term, str):
            raise ValueError("term must be a string")
        console_hwnd = (
            _check_int(body["console_hwnd"], "console_hwnd") if body.get("console_hwnd") is not None else None
        )

        return cls(
            notes=notes,
            root=root,
            auto_key=auto_key,
            avoid_speech=avoid_speech,
            mic=mic,
            default_root=default_root,
            volume=volume,
            tone=tone,
            pan=pan,
            muffle=muffle,
            ticks=ticks,
            wait_idle=wait_idle,
            cooldown=cooldown,
            lineage=lineage,
            session=parse_session(body["session"]) if "session" in body else None,
            cwd=cwd,
            term=term,
            console_hwnd=console_hwnd,
        )
