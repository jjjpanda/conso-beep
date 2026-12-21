import getpass
import json
import os
import re
import sys
import tempfile
from pathlib import Path

from . import beep

CLEAR = ["--clear"]
AGY_FAILURES = ("ERROR", "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED")
CLAUDE_NOTICES = {"permission_prompt": "permission", "auth_success": "auth", "elicitation_dialog": "question"}


def play(melody: str) -> list[str]:
    return ["--mic", "--melody", melody]


def clear(melody: str) -> list[str]:
    return ["--clear", "--melody", melody]


def claude(payload: dict) -> tuple[list[list[str]], dict | None]:
    event = payload.get("hook_event_name", "")
    asks = payload.get("tool_name") == "AskUserQuestion"
    if event in ("UserPromptSubmit", "ElicitationResult"):
        return [CLEAR], None
    if event == "PreToolUse":
        return ([play("question")] if asks else []), None
    if event == "PostToolUse":
        return ([CLEAR] if asks else [clear("permission"), clear("done")]), None
    if event == "PostToolUseFailure":
        return [play("tool-fail")], None
    if event == "StopFailure":
        return [play("fail")], None
    if event == "Stop":
        return [play("done")], None
    if event == "Notification":
        melody = CLAUDE_NOTICES.get(payload.get("notification_type", ""))
        return ([play(melody)] if melody else []), None
    return [], None


def antigravity(payload: dict) -> tuple[list[list[str]], dict | None]:
    event = payload.get("hookEventName", "")
    asks = (payload.get("toolCall") or {}).get("name") == "ask_question"
    if event == "PreInvocation":
        return ([CLEAR] if payload.get("invocationNum") == 0 else [clear("done")]), {}
    if event == "PreToolUse":
        return ([play("question")] if asks else []), {"decision": "allow"}
    if event == "PostToolUse":
        rearm(payload)
        if asks:
            return [CLEAR], {}
        cleared = [clear("permission"), clear("done")]
        return cleared + ([play("tool-fail")] if payload.get("error") else []), {}
    if event == "Stop":
        reason = payload.get("terminationReason", "")
        if reason in AGY_FAILURES or payload.get("error"):
            return [play("fail")], {"decision": "allow"}
        if reason == "USER_CANCELED":
            return [CLEAR], {"decision": "allow"}
        if payload.get("fullyIdle") is False:
            return [], {"decision": "allow"}
        return [play("done")], {"decision": "allow"}
    return [], {}


def prompt_marker(conversation: object) -> Path:
    name = re.sub(r"[^\w-]", "", str(conversation or "")) or "none"
    return Path(tempfile.gettempdir()) / f"conso-beep-{getpass.getuser()}" / f"agy-{name}"


def rearm(payload: dict) -> None:
    marker = prompt_marker(payload.get("rootConversationId") or payload.get("conversationId"))
    try:
        with marker.open("r+", encoding="utf-8") as file:
            file.write("rearm")
            file.truncate()
    except FileNotFoundError:
        pass


def antigravity_status(payload: dict) -> tuple[list[list[str]], dict | None]:
    marker = prompt_marker(payload.get("conversation_id"))
    try:
        state = marker.read_text(encoding="utf-8")
    except FileNotFoundError:
        state = ""
    if payload.get("tool_confirmation_pending"):
        if state == "open":
            return [], None
        marker.parent.mkdir(exist_ok=True)
        marker.write_text("open", encoding="utf-8")
        return [play("permission")], None
    marker.unlink(missing_ok=True)
    return ([clear("permission")] if state else []), None


def tool_failed(payload: dict) -> bool:
    result = payload.get("tool_response")
    if not isinstance(result, dict):
        return bool(payload.get("error"))
    return bool(payload.get("error") or result.get("is_error") or result.get("exit_code") or result.get("exitCode"))


def codex(payload: dict) -> tuple[list[list[str]], dict | None]:
    event = payload.get("hook_event_name", "")
    if event == "UserPromptSubmit":
        return [CLEAR], None
    if event == "PermissionRequest":
        return [play("permission")], None
    if event == "PostToolUse":
        cleared = [clear("permission"), clear("done")]
        return cleared + ([play("tool-fail")] if tool_failed(payload) else []), None
    if event == "Stop":
        return [play("done")], None
    return [], None


HARNESSES = {
    "claude": claude,
    "antigravity": antigravity,
    "antigravity-status": antigravity_status,
    "codex": codex,
}


def working_dir(payload: dict) -> str | None:
    workspace = payload.get("workspace")
    current = workspace.get("current_dir") if isinstance(workspace, dict) else None
    paths = payload.get("workspacePaths")
    for path in (current, payload.get("cwd"), *(paths if isinstance(paths, list) else [])):
        if isinstance(path, str) and path:
            return path
    return None


def play_all(calls: list[list[str]], payload: dict) -> None:
    cwd = working_dir(payload)
    if cwd and any("--mic" in call for call in calls):
        try:
            os.chdir(cwd)
        except OSError:
            pass
    for call in calls:
        beep.main(call)


def main(argv: list[str]) -> int:
    harness = argv[0] if argv else ""
    response = {} if harness == "antigravity" else None
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace").strip() or "{}")
        payload = payload if isinstance(payload, dict) else {}
        calls, response = HARNESSES[harness](payload)
        play_all(calls, payload)
    except (Exception, SystemExit) as error:
        print(f"[conso-beep hook] error: {error!r}", file=sys.stderr)
    if response is not None:
        print(json.dumps(response))
    return 0
