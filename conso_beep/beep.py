import argparse
import json
import math
import os
import pathlib
import re
import socket
import subprocess
import sys

from . import __version__
from .constants import (
    DAEMON_PORT,
    DEFAULT_GAIN,
    DEFAULT_ROOT_HZ,
    MAX_RECORD_SECONDS,
    MAX_ROOT_HZ,
    MAX_TICKS,
    TONES,
)

DEFAULT_AUTO_KEY_SECONDS = 2.0
DEFAULT_AVOID_SPEECH_SECONDS = 1.5
DEFAULT_MIC_SECONDS = 2.0
MAX_INPUT_ROOT_HZ = 20000.0
NOTE_LIMITS = ((-48.0, 48.0, "semitones"), (0.0, 1.0, "vol"), (0.0, 10000.0, "ms"))
DAEMON_TIMEOUT_S = 0.25

NOTE_LETTER_SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
NOTE_NAME_RE = re.compile(r"^([A-Ga-g])([#b]?)(-?\d+)$")

MELODIES: dict[str, tuple[str, ...]] = {
    "done": ("0,0.9,99",),
    "fail": ("0,0.9,84", "-3,0.95,84", "-7,1,185"),
    "tool-fail": ("5,0.7,90", "-1,0.7,220"),
    "permission": ("0,0.8,79", "7,0.9,89", "4,1,190"),
    "question": ("2,0.85,74", "5,0.95,94", "4,1,190"),
    "idle": ("0,0.9,66", "0,0.9,101", "-5,0.95,72"),
    "auth": ("0,1,60", "7,1,60", "5,1,240"),
    "alert": ("7,1,84", "2,1,84", "7,1,260"),
}


def parse_note_name(name):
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


def parse_root(root_arg):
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


def parse_clamped_float(lo, hi, name):
    def _parse(arg):
        try:
            val = float(arg)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a number between {lo} and {hi}: got {arg!r}") from None
        if not math.isfinite(val) or val < lo or val > hi:
            raise argparse.ArgumentTypeError(f"{name} must be between {lo} and {hi}: got {arg!r}")
        return val

    return _parse


def parse_positive_float(hi, name):
    def _parse(arg):
        try:
            val = float(arg)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a number in (0, {hi}]: got {arg!r}") from None
        if not math.isfinite(val) or val <= 0.0 or val > hi:
            raise argparse.ArgumentTypeError(f"{name} must be in (0, {hi}]: got {arg!r}")
        return val

    return _parse


def parse_note(arg):
    parts = arg.split(",")
    if len(parts) != 3:
        raise argparse.ArgumentTypeError(f"expected semitones,vol,ms: got {arg!r}")
    return tuple(parse_clamped_float(*limits)(p) for limits, p in zip(NOTE_LIMITS, parts, strict=True))


def parse_port(arg):
    try:
        port = int(arg)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"--port must be an integer between 1 and 65535: got {arg!r}")
    return port


def resolve_port(args, parser):
    if args.port is not None:
        return args.port
    env_port = os.environ.get("CONSO_BEEP_PORT")
    if env_port:
        try:
            return parse_port(env_port)
        except argparse.ArgumentTypeError as e:
            parser.error(str(e))
    return DAEMON_PORT


class BeepArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def build_arg_parser():
    parser = BeepArgumentParser(
        prog="conso-beep",
        epilog=f"Mic SECONDS is capped at {MAX_RECORD_SECONDS:g}: a fresh recording with --sync, "
        f"otherwise a lookback over audio the daemon already heard. Without a mic mode or --volume, volume is {DEFAULT_GAIN:g}. "
        "Use -- before negative semitones, e.g. conso-beep --root 440 -- -3,0.7,90",
    )
    root_group = parser.add_mutually_exclusive_group(required=False)
    root_group.add_argument(
        "--root",
        type=parse_root,
        default=None,
        help=f"Hz number (523.25) or note name (C5, F#4, Bb3); default {DEFAULT_ROOT_HZ:g}, max {MAX_INPUT_ROOT_HZ:g}, "
        f"folded by octaves into {MAX_ROOT_HZ / 2:g}-{MAX_ROOT_HZ:g} Hz",
    )
    root_group.add_argument(
        "--auto-key",
        nargs="?",
        type=parse_positive_float(MAX_RECORD_SECONDS, "--auto-key"),
        const=DEFAULT_AUTO_KEY_SECONDS,
        default=None,
        metavar="SECONDS",
        help=f"analyze SECONDS (default {DEFAULT_AUTO_KEY_SECONDS}) of mic audio, use detected key signature's root",
    )
    root_group.add_argument(
        "--avoid-speech",
        nargs="?",
        type=parse_positive_float(MAX_RECORD_SECONDS, "--avoid-speech"),
        const=DEFAULT_AVOID_SPEECH_SECONDS,
        default=None,
        metavar="SECONDS",
        help=f"analyze SECONDS (default {DEFAULT_AVOID_SPEECH_SECONDS}) of mic audio, "
        f"use quietest region in {MAX_ROOT_HZ / 2:g}-{MAX_ROOT_HZ:g} Hz as root",
    )
    root_group.add_argument(
        "--mic",
        nargs="?",
        type=parse_positive_float(MAX_RECORD_SECONDS, "--mic"),
        const=DEFAULT_MIC_SECONDS,
        default=None,
        metavar="SECONDS",
        help=f"analyze SECONDS (default {DEFAULT_MIC_SECONDS}) of mic audio, "
        "auto-detect music vs talking and use --auto-key or --avoid-speech behavior",
    )
    parser.add_argument(
        "--pan",
        type=parse_clamped_float(-1.0, 1.0, "--pan"),
        default=None,
        help="stereo pan from -1.0 (left) to 1.0 (right); overrides auto-detection",
    )
    parser.add_argument(
        "--muffle",
        type=parse_clamped_float(0.0, 1.0, "--muffle"),
        default=None,
        help="muffle amount from 0.0 (clear) to 1.0 (behind a wall); overrides auto-detection",
    )
    parser.add_argument(
        "--ticks",
        type=int,
        choices=range(MAX_TICKS + 1),
        default=None,
        help="clicks before the melody (off-desktop or background-tab distance); overrides auto-detection",
    )
    parser.add_argument(
        "--default-root",
        type=parse_root,
        default=None,
        metavar="ROOT",
        help="fallback root: with no mic mode and no --root, or when the mic is unavailable, "
        f"silent, or has no clear quiet region; default {DEFAULT_ROOT_HZ:g}",
    )
    parser.add_argument("--tone", choices=TONES, default=None, help="tone to play; overrides the automatic choice")
    parser.add_argument(
        "--volume",
        type=parse_clamped_float(0.0, 1.0, "--volume"),
        default=None,
        help="volume from 0.0 to 1.0; overrides the default and mic-derived volume",
    )
    parser.add_argument("--verbose", action="store_true", help="detect and log spatial settings to stderr")
    parser.add_argument("--wait-idle", action="store_true", help="wait for a pause in typing before playing")
    parser.add_argument(
        "--cooldown",
        type=parse_clamped_float(0.0, 60.0, "--cooldown"),
        default=None,
        metavar="SECONDS",
        help="minimum seconds between beeps from the same terminal session (default 5, 0 disables)",
    )
    parser.add_argument(
        "--sync",
        action="store_true",
        help="play audio synchronously in-process (with stderr logs) instead of via daemon",
    )
    parser.add_argument(
        "--melody", choices=MELODIES, default=None, help="play a named melody instead of positional notes"
    )
    parser.add_argument("--listen", action="store_true", help="run the HTTP dashboard and rolling-buffer mic daemon")
    parser.add_argument(
        "--port", type=parse_port, default=None, help=f"daemon port (default {DAEMON_PORT}, or CONSO_BEEP_PORT)"
    )
    parser.add_argument(
        "--lineage",
        default=None,
        type=lambda s: [pid for pid in map(int, filter(None, s.split(","))) if 1 < pid < 2**31],
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--cwd", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--term", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--console-hwnd", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument(
        "notes",
        nargs="*",
        type=parse_note,
        metavar="semitones,vol,ms",
        help="semitones from root (-48 to 48), snapped to the root's major scale; vol 0-1, 0 is a rest; "
        "ms until the next note (0-10000), notes ring past it",
    )
    return parser


def resolve_spatial(args, cwd=None):
    if None in (args.pan, args.muffle, args.ticks):
        from . import spatial

        pan, muffle, ticks, desc = spatial.detect_spatial(
            cwd or getattr(args, "cwd", None),
            lineage=getattr(args, "lineage", None),
            term=getattr(args, "term", None),
            console_hwnd=getattr(args, "console_hwnd", None),
        )
    else:
        pan, muffle, ticks, desc = 0.0, 0.0, 0, "manual"
    pan = pan if args.pan is None else args.pan
    muffle = muffle if args.muffle is None else args.muffle
    ticks = ticks if args.ticks is None else args.ticks
    if args.verbose:
        print(f"[beep] spatial pan={pan:.2f} muffle={muffle:.2f} ticks={ticks} ({desc})", file=sys.stderr)
        if sys.platform == "darwin":
            from . import spatial_mac

            for hint in spatial_mac.permission_hints():
                print(f"[beep] {hint}", file=sys.stderr)
    return pan, muffle, ticks


def http_post_json(path, payload, port=DAEMON_PORT, timeout=DAEMON_TIMEOUT_S):
    body = json.dumps(payload).encode("utf-8")
    req = (
        f"POST {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii") + body
    conn = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        with conn:
            conn.settimeout(timeout)
            conn.sendall(req)
            chunks = []
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
    except OSError:
        return (None, None)

    raw = b"".join(chunks)
    if b"\r\n\r\n" not in raw:
        return (None, None)
    head, resp_body = raw.split(b"\r\n\r\n", 1)
    try:
        status = int(head.split(b"\r\n", 1)[0].split()[1])
    except (IndexError, ValueError):
        return (None, None)
    try:
        parsed = json.loads(resp_body.decode("utf-8")) if resp_body else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = None
    return (status, parsed)


def send_to_daemon(argv, port=DAEMON_PORT):
    try:
        status, _ = http_post_json(
            "/api/play", {"argv": argv, "version": __version__}, port=port, timeout=DAEMON_TIMEOUT_S
        )
    except OSError:
        return False
    return status is None or not 400 <= status < 500


def build_root_flags(args) -> list[str]:
    if args.auto_key is not None:
        return ["--auto-key", str(args.auto_key)]
    if args.avoid_speech is not None:
        return ["--avoid-speech", str(args.avoid_speech)]
    if args.mic is not None:
        return ["--mic", str(args.mic)]
    if args.root is not None:
        return ["--root", str(args.root)]
    return []


def lineage():
    from . import hostwin

    return hostwin.lineage(os.getppid())


def _safe_getcwd():
    try:
        return os.getcwd()
    except OSError:
        return None


def _spatial_argv(args, placement):
    if placement is not None:
        pan, muffle, ticks = placement
        return [f"--pan={pan:.4f}", f"--muffle={muffle:.4f}", f"--ticks={ticks}"]
    flags = [
        f"--{flag}={val:.4f}" if flag != "ticks" else f"--ticks={val}"
        for flag, val in (("pan", args.pan), ("muffle", args.muffle), ("ticks", args.ticks))
        if val is not None
    ]
    if None in (args.pan, args.muffle, args.ticks):
        from . import hostwin

        cwd = getattr(args, "cwd", None) or _safe_getcwd()
        if cwd:
            flags.append(f"--cwd={cwd}")
        term = hostwin.term_hint() if getattr(args, "term", None) is None else args.term
        flags.append(f"--term={term}")
        if sys.platform == "win32":
            con_hwnd = getattr(args, "console_hwnd", None)
            if con_hwnd is None:
                from . import spatial_win

                con_hwnd = spatial_win.console_hwnd()
            if con_hwnd:
                flags.append(f"--console-hwnd={con_hwnd}")
    return flags


def play_argv(args, notes, placement=None):
    extra = [
        f"--{flag}={value}"
        for flag, value in (
            ("volume", args.volume),
            ("tone", args.tone),
            ("default-root", args.default_root),
            ("cooldown", args.cooldown),
        )
        if value is not None
    ]
    if args.wait_idle:
        extra.append("--wait-idle")
    spatial_flags = _spatial_argv(args, placement)
    pids = lineage() if args.lineage is None else args.lineage
    return [
        *build_root_flags(args),
        *extra,
        *spatial_flags,
        f"--lineage={','.join(map(str, pids))}",
        "--",
        *(f"{s:g},{v:g},{ms:g}" for s, v, ms in notes),
    ]


def spawn_detached(beep_args: list[str]) -> None:
    root = str(pathlib.Path(__file__).resolve().parent.parent)
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{root}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else root
    cmd = [sys.executable, "-m", "conso_beep", *beep_args]
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "env": env,
        "cwd": root,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


def dispatch_play(args, notes, placement=None, port=DAEMON_PORT):
    if args.sync:
        from . import audio, haptics

        pan, muffle, ticks = resolve_spatial(args) if placement is None else placement
        if args.wait_idle:
            from .input_idle import wait_for_idle

            gate = wait_for_idle
        else:

            def gate() -> bool:
                return True

        root_hz, gain, timbre = audio.resolve_mic(args)
        audio.play_notes(
            root_hz, gain, notes, pan, muffle, ticks, timbre=timbre, before_play=haptics.with_taps(gate, ticks)
        )
        return
    argv = play_argv(args, notes, placement=placement)
    if not send_to_daemon(argv, port=port):
        spawn_detached(["--listen", *([f"--port={port}"] if port != DAEMON_PORT else []), *argv])


def main(argv=None):
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.listen and args.sync:
        parser.error("--listen cannot be combined with --sync")
    port = resolve_port(args, parser)
    if args.melody:
        if args.notes:
            parser.error("--melody cannot be combined with positional notes")
        args.notes = [parse_note(m) for m in MELODIES[args.melody]]
    if args.listen:
        from . import daemon

        return daemon.serve(args, parser.parse_args, resolve_spatial, MELODIES, port=port)
    if not args.notes:
        parser.error("at least one note or --melody is required unless --listen is set")

    placement = resolve_spatial(args) if (args.sync or args.verbose) else None
    dispatch_play(args, args.notes, placement=placement, port=port)
    return 0
