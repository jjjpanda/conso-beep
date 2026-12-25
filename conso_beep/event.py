import json
import sys

from . import beep
from .request import DEFAULT_MIC_SECONDS

MELODY_OF = {
    "permission": "permission",
    "question": "question",
    "done": "done",
    "failed": "fail",
    "tool-failed": "tool-fail",
    "signed-in": "auth",
}


def session_key(event: dict) -> str | None:
    agent = event.get("agent")
    session = event.get("session")
    if not isinstance(agent, str) or not agent.strip():
        return None
    if not isinstance(session, str) or not session.strip():
        return None
    return f"{agent}:{session}"[:256]


def window_of(event: dict) -> int | str | None:
    window = event.get("window")
    return window if isinstance(window, (int, str)) and not isinstance(window, bool) else None


def handle(event: dict, argv: list[str]) -> None:
    key = session_key(event)
    if key is None:
        return
    parser = beep.build_arg_parser()
    name = event.get("event")
    if name == "answered":
        clears = event.get("clears")
        melodies = [melody for name, melody in MELODY_OF.items() if isinstance(clears, list) and name in clears]
        if melodies:
            beep.clear(key, melodies, beep.resolve_port(parser.parse_args(argv), parser))
    elif isinstance(name, str) and name in MELODY_OF:
        args = parser.parse_args([*argv, f"--session={key}"])
        if (args.root, args.auto_key, args.avoid_speech, args.mic) == (None,) * 4:
            args.mic = DEFAULT_MIC_SECONDS
        args.window = window_of(event)
        args.cwd = event["cwd"] if isinstance(event.get("cwd"), str) else None
        beep.dispatch_play(args, beep.melody_notes(MELODY_OF[name]), port=beep.resolve_port(args, parser))


def main(argv: list[str]) -> int:
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
        if isinstance(event, dict):
            handle(event, argv)
    except (Exception, SystemExit) as error:
        print(f"[conso-beep event] error: {error!r}", file=sys.stderr)
    return 0
