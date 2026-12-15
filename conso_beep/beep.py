import argparse
import http.client
import json
import os
import pathlib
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
from .request import (
    DEFAULT_AUTO_KEY_SECONDS,
    DEFAULT_AVOID_SPEECH_SECONDS,
    DEFAULT_MIC_SECONDS,
    MAX_INPUT_ROOT_HZ,
    MELODIES,
    PlayRequest,
    parse_clamped_float,
    parse_note,
    parse_port,
    parse_positive_float,
    parse_root,
    parse_session,
)

DAEMON_TIMEOUT_S = 0.25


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
        "Use -- before negative semitones, e.g. conso-beep --root 440 -- -3,0.7,1/6",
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
        "auto-detect music vs talking and use --auto-key behavior or the default root",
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
    parser.add_argument("--session", type=parse_session, help="scope queue and clear within this terminal")
    parser.add_argument(
        "--cooldown",
        type=parse_clamped_float(0.0, 60.0, "--cooldown"),
        default=None,
        metavar="SECONDS",
        help="seconds a beep waits before playing, so a clear can cancel it (default 10, 0 disables)",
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
        "--clear",
        action="store_true",
        help="drop queued beeps from this terminal session, e.g. on prompt submit; with --melody, only that melody",
    )
    parser.add_argument(
        "--port", type=parse_port, default=None, help=f"daemon port (default {DAEMON_PORT}, or CONSO_BEEP_PORT)"
    )
    parser.add_argument(
        "notes",
        nargs="*",
        type=parse_note,
        metavar="semitones,vol,beats",
        help="semitones from root (-48 to 48), snapped to the root's major scale; vol 0-1, 0 is a rest; "
        "beats until the next note (0-16, e.g. 1/8 or 0.125) at 96 BPM, or the room's tempo (daemon only) folded by octaves into 72-128 BPM; notes ring past it",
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
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    conn.connect()
    try:
        conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        status = resp.status
        resp_body = resp.read()
    except (OSError, http.client.HTTPException):
        return (None, None)
    finally:
        conn.close()
    try:
        parsed = json.loads(resp_body.decode("utf-8")) if resp_body else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = None
    return (status, parsed)


def send_to_daemon(request: PlayRequest, port=DAEMON_PORT, strict=False):
    try:
        status, _ = http_post_json(
            "/api/play", {**request.to_payload(), "version": __version__}, port=port, timeout=DAEMON_TIMEOUT_S
        )
    except OSError:
        return False
    if strict:
        return status is not None and 200 <= status < 300
    return status is None or not 400 <= status < 500


def lineage():
    from . import hostwin

    return hostwin.lineage(os.getppid())


def _safe_getcwd():
    try:
        return os.getcwd()
    except OSError:
        return None


def build_request(args, placement=None, notes=None) -> PlayRequest:
    cwd = None
    term = None
    console_hwnd = None
    if placement is not None:
        pan, muffle, ticks = placement
    else:
        pan, muffle, ticks = args.pan, args.muffle, args.ticks
        if None in (pan, muffle, ticks):
            from . import hostwin

            cwd = _safe_getcwd()
            term = hostwin.term_hint()
            if sys.platform == "win32":
                from . import spatial_win

                console_hwnd = spatial_win.console_hwnd() or None
    return PlayRequest(
        notes=args.notes if notes is None else notes,
        root=args.root,
        auto_key=args.auto_key,
        avoid_speech=args.avoid_speech,
        mic=args.mic,
        default_root=args.default_root,
        volume=args.volume,
        tone=args.tone,
        pan=pan,
        muffle=muffle,
        ticks=ticks,
        wait_idle=args.wait_idle,
        cooldown=args.cooldown,
        lineage=lineage(),
        session=args.session,
        cwd=cwd,
        term=term,
        console_hwnd=console_hwnd,
        verbose=args.verbose,
    )


def spawn_detached(beep_args: list[str], init_payload: dict | None = None) -> None:
    root = str(pathlib.Path(__file__).resolve().parent.parent)
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{root}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else root
    if init_payload is not None:
        env["CONSO_BEEP_INIT"] = json.dumps(init_payload)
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
        from . import haptics, room, synth

        pan, muffle, ticks = resolve_spatial(args) if placement is None else placement
        if args.wait_idle:
            from .input_idle import wait_for_idle

            gate = wait_for_idle
        else:

            def gate() -> bool:
                return True

        root_hz, gain, timbre = room.resolve_mic(args)
        synth.play_notes(
            root_hz, gain, notes, pan, muffle, ticks, timbre=timbre, before_play=haptics.with_taps(gate, ticks)
        )
        return
    request = build_request(args, notes=notes, placement=placement)
    if not send_to_daemon(request, port=port):
        spawn_detached(
            ["--listen", *([f"--port={port}"] if port != DAEMON_PORT else [])],
            init_payload=request.to_payload(),
        )


def _clear_daemon(args, parser, port):
    if args.listen or args.sync or args.notes:
        parser.error("--clear cannot be combined with --listen, --sync or notes")
    try:
        payload: dict = {"lineage": lineage(), "version": __version__}
        if args.session is not None:
            payload["session"] = args.session
        if args.melody is not None:
            payload["melody"] = args.melody
        http_post_json("/api/clear", payload, port=port)
    except OSError:
        pass
    return 0


def _resolve_cli_placement(args):
    if args.sync:
        return resolve_spatial(args)
    if args.verbose:
        resolve_spatial(args)
    return None


def main(argv=None):
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.listen and args.sync:
        parser.error("--listen cannot be combined with --sync")
    port = resolve_port(args, parser)
    if args.clear:
        return _clear_daemon(args, parser, port)
    if args.melody:
        if args.notes:
            parser.error("--melody cannot be combined with positional notes")
        args.notes = [parse_note(m) for m in MELODIES[args.melody]]
    if args.listen:
        from . import daemon

        return daemon.serve(build_request(args) if args.notes else None, resolve_spatial, MELODIES, port=port)
    if not args.notes:
        parser.error("at least one note or --melody is required unless --listen is set")

    dispatch_play(args, args.notes, placement=_resolve_cli_placement(args), port=port)
    return 0
