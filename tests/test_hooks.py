import io
import json
import tempfile
import unittest
from unittest.mock import patch

from conso_beep import hooks


def calls(harness, payload):
    return hooks.HARNESSES[harness](payload)


class TestClaudeHook(unittest.TestCase):
    def test_events_map_to_beeps(self):
        cases = [
            ({"hook_event_name": "UserPromptSubmit"}, [["--clear"]]),
            ({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion"}, [["--mic", "--melody", "question"]]),
            ({"hook_event_name": "PreToolUse", "tool_name": "Bash"}, []),
            ({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion"}, [["--clear"]]),
            (
                {"hook_event_name": "PostToolUse", "tool_name": "Bash"},
                [["--clear", "--melody", "permission"], ["--clear", "--melody", "done"]],
            ),
            ({"hook_event_name": "PostToolUseFailure"}, [["--mic", "--melody", "tool-fail"]]),
            ({"hook_event_name": "StopFailure"}, [["--mic", "--melody", "fail"]]),
            ({"hook_event_name": "Stop"}, [["--mic", "--melody", "done"]]),
            ({"hook_event_name": "ElicitationResult"}, [["--clear"]]),
            ({"hook_event_name": "Notification", "notification_type": "auth_success"}, [["--mic", "--melody", "auth"]]),
            ({"hook_event_name": "Notification", "notification_type": "idle_prompt"}, []),
        ]
        for payload, expected in cases:
            with self.subTest(payload=payload):
                self.assertEqual(calls("claude", payload), (expected, None))


class TestCodexHook(unittest.TestCase):
    def test_events_map_to_beeps(self):
        cleared = [["--clear", "--melody", "permission"], ["--clear", "--melody", "done"]]
        cases = [
            ({"hook_event_name": "UserPromptSubmit"}, [["--clear"]]),
            ({"hook_event_name": "PermissionRequest"}, [["--mic", "--melody", "permission"]]),
            ({"hook_event_name": "PostToolUse", "tool_response": {"exit_code": 0}}, cleared),
            ({"hook_event_name": "PostToolUse", "tool_response": "ok"}, cleared),
            (
                {"hook_event_name": "PostToolUse", "tool_response": {"exit_code": 1}},
                [*cleared, ["--mic", "--melody", "tool-fail"]],
            ),
            ({"hook_event_name": "Stop"}, [["--mic", "--melody", "done"]]),
            ({"hook_event_name": "SessionStart"}, []),
        ]
        for payload, expected in cases:
            with self.subTest(payload=payload):
                self.assertEqual(calls("codex", payload), (expected, None))


class TestAntigravityHook(unittest.TestCase):
    def test_events_map_to_beeps(self):
        allow = {"decision": "allow"}
        ask = {"toolCall": {"name": "ask_question"}}
        cleared = [["--clear", "--melody", "permission"], ["--clear", "--melody", "done"]]
        cases = [
            ({"hookEventName": "PreInvocation", "invocationNum": 0}, [["--clear"]], {}),
            ({"hookEventName": "PreInvocation", "invocationNum": 2}, [["--clear", "--melody", "done"]], {}),
            ({"hookEventName": "PreToolUse"} | ask, [["--mic", "--melody", "question"]], allow),
            ({"hookEventName": "PostToolUse", "error": "x"} | ask, [["--clear"]], {}),
            ({"hookEventName": "PostToolUse", "error": "x"}, [*cleared, ["--mic", "--melody", "tool-fail"]], {}),
            ({"hookEventName": "PostToolUse"}, cleared, {}),
            ({"hookEventName": "Stop", "terminationReason": "ERROR"}, [["--mic", "--melody", "fail"]], allow),
            ({"hookEventName": "Stop", "terminationReason": "USER_CANCELED"}, [["--clear"]], allow),
            ({"hookEventName": "Stop", "fullyIdle": False}, [], allow),
            ({"hookEventName": "Stop"}, [["--mic", "--melody", "done"]], allow),
        ]
        for payload, expected, response in cases:
            with self.subTest(payload=payload):
                self.assertEqual(calls("antigravity", payload), (expected, response))

    def test_status_beeps_once_per_prompt(self):
        closed = {"conversation_id": "c1"}
        opened = closed | {"tool_confirmation_pending": True}
        beep, quiet = [["--mic", "--melody", "permission"]], [["--clear", "--melody", "permission"]]
        with tempfile.TemporaryDirectory() as tmp, patch.object(hooks.tempfile, "gettempdir", return_value=tmp):
            self.assertEqual(calls("antigravity-status", closed), ([], None))
            self.assertEqual(calls("antigravity-status", opened), (beep, None))
            self.assertEqual(calls("antigravity-status", opened), ([], None))
            calls("antigravity", {"hookEventName": "PostToolUse", "conversationId": "c1"})
            self.assertEqual(calls("antigravity-status", opened), (beep, None))
            self.assertEqual(calls("antigravity-status", opened | {"conversation_id": "c2"}), (beep, None))
            self.assertEqual(calls("antigravity-status", closed), (quiet, None))
            self.assertEqual(calls("antigravity-status", closed), ([], None))

    def test_status_handles_missing_marker_during_read(self):
        opened = {"conversation_id": "c1", "tool_confirmation_pending": True}
        beep = [["--mic", "--melody", "permission"]]
        with tempfile.TemporaryDirectory() as tmp, patch.object(hooks.tempfile, "gettempdir", return_value=tmp):
            with patch.object(hooks.Path, "read_text", side_effect=FileNotFoundError):
                self.assertEqual(calls("antigravity-status", opened), (beep, None))
            self.assertEqual(hooks.prompt_marker("c1").read_text(encoding="utf-8"), "open")
            with patch.object(hooks.Path, "read_text", side_effect=FileNotFoundError):
                self.assertEqual(calls("antigravity-status", {"conversation_id": "c1"}), ([], None))
            self.assertFalse(hooks.prompt_marker("c1").exists())

    def test_rearm_updates_only_existing_marker(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(hooks.tempfile, "gettempdir", return_value=tmp):
            marker = hooks.prompt_marker("c1")
            hooks.rearm({"conversationId": "c1"})
            self.assertFalse(marker.exists())
            marker.parent.mkdir()
            marker.write_text("open", encoding="utf-8")
            hooks.rearm({"conversationId": "c1"})
            self.assertEqual(marker.read_text(encoding="utf-8"), "rearm")
            marker.unlink()
            with patch.object(hooks.Path, "exists", return_value=True):
                hooks.rearm({"conversationId": "c1"})
            self.assertFalse(marker.exists())

    def test_main_prints_response_even_when_beep_fails(self):
        for error in (OSError("x"), SystemExit(1)):
            stdin = io.TextIOWrapper(io.BytesIO(json.dumps({"hookEventName": "Stop"}).encode()))
            with (
                self.subTest(error=error),
                patch.object(hooks.sys, "stdin", stdin),
                patch.object(hooks.beep, "main", side_effect=error),
                patch("builtins.print") as printed,
            ):
                self.assertEqual(hooks.main(["antigravity"]), 0)
            self.assertEqual(printed.call_args_list[-1].args, ('{"decision": "allow"}',))

    def test_working_dir_prefers_workspace_current_dir(self):
        self.assertEqual(
            hooks.working_dir({"workspace": {"current_dir": "/ws"}, "cwd": "/cwd", "workspacePaths": ["/p"]}),
            "/ws",
        )
        self.assertEqual(hooks.working_dir({"workspace": "bad", "cwd": "/cwd", "workspacePaths": ["/p"]}), "/cwd")
        self.assertEqual(hooks.working_dir({"workspace": {}, "cwd": "", "workspacePaths": ["/p"]}), "/p")
        self.assertIsNone(hooks.working_dir({"workspacePaths": "/proj"}))
        self.assertIsNone(hooks.working_dir({"workspacePaths": 123}))
        self.assertIsNone(hooks.working_dir({}))


if __name__ == "__main__":
    unittest.main()
