import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "conso-beep"))
from conso_beep import beep

FAILURE_REASONS = ("ERROR", "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED")


def resolve_event(payload: dict) -> tuple[str | None, dict]:
    event = payload.get("hookEventName", "")
    if event == "PreInvocation":
        return ("clear" if payload.get("invocationNum") == 0 else "clear-done", {})
    if event == "PreToolUse":
        tool_name = (payload.get("toolCall") or {}).get("name")
        return ("question" if tool_name == "ask_question" else None, {"decision": "allow"})
    if event == "PostToolUse":
        if payload.get("error"):
            return ("tool-fail", {})
        tool_name = (payload.get("toolCall") or {}).get("name")
        return ("clear" if tool_name == "ask_question" else None, {})
    if event == "Stop":
        reason = payload.get("terminationReason", "")
        if reason in FAILURE_REASONS or payload.get("error"):
            return ("fail", {"decision": "allow"})
        if reason == "USER_CANCELED" or payload.get("fullyIdle") is False:
            return (None, {"decision": "allow"})
        return ("done", {"decision": "allow"})
    return (None, {})


def extract_cwd(payload: dict) -> str | None:
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd:
        return cwd
    workspace_paths = payload.get("workspacePaths")
    if isinstance(workspace_paths, list):
        for item in workspace_paths:
            if isinstance(item, str) and item:
                return item
    return None


def main() -> int:
    response: dict = {}
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace").strip() or "{}")
        if not isinstance(payload, dict):
            payload = {}
        melody, response = resolve_event(payload)
        if melody == "clear":
            beep.main(["--clear"])
        elif melody == "clear-done":
            beep.main(["--clear", "--melody", "done"])
        elif melody:
            cwd = extract_cwd(payload)
            if cwd:
                try:
                    os.chdir(cwd)
                except OSError:
                    pass
            beep.main(["--mic", "--melody", melody])
    except Exception as e:
        print(f"[beep_hook] error: {e!r}", file=sys.stderr)

    print(json.dumps(response))
    return 0


if __name__ == "__main__":
    sys.exit(main())
