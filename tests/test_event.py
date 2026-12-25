import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from conso_beep import __version__, beep, event
from conso_beep.request import MELODIES, PlayRequest

MAIN = Path(event.__file__).with_name("__main__.py")
BASE = {"agent": "claude", "session": "s", "cwd": "/work/proj", "window": 7, "text": "", "time": 1.5}


class TestEvent(unittest.TestCase):
    def run_event(self, data, *argv):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        with (
            patch.dict(os.environ, {"CONSO_BEEP_PORT": "1"}),
            patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw))),
            patch.object(sys, "stderr", io.StringIO()),
            patch.object(beep, "spawn_detached") as spawn,
            patch.object(beep, "http_post_json", return_value=(200, {})) as post,
        ):
            self.assertEqual(event.main(list(argv)), 0)
        spawn.assert_not_called()
        return [(*call.args, call.kwargs["port"]) for call in post.call_args_list]

    def test_alerts_play_their_melody(self):
        for name, melody in event.MELODY_OF.items():
            with self.subTest(name=name):
                [(path, payload, port)] = self.run_event(BASE | {"event": name})
                self.assertEqual((path, port), ("/api/play", 1))
                request = PlayRequest.from_payload(payload)
                self.assertEqual(request.notes, beep.melody_notes(melody))
                self.assertEqual((request.session, request.cwd, request.window), ("claude:s", "/work/proj", 7))
                self.assertIsNotNone(request.mic)

    def test_window_decides_placement(self):
        placed = (-0.6, 0.7, 1, "x")
        for window, expected in ((7, placed[:3]), ("0xab", placed[:3]), (None, (0.0, 0.0, 0)), ([1], (0.0, 0.0, 0))):
            [(_path, payload, _port)] = self.run_event(BASE | {"event": "done", "window": window})
            with self.subTest(window=window), patch("conso_beep.spatial.detect_spatial", return_value=placed) as detect:
                self.assertEqual(beep.resolve_spatial(PlayRequest.from_payload(payload)), expected)
                self.assertEqual([call.args for call in detect.call_args_list], [(window,)] if any(expected) else [])

    def test_answered_clears_known_melodies(self):
        answered = BASE | {"event": "answered"}
        [(path, payload, _port)] = self.run_event(answered | {"clears": ["failed", "signed-in", "new", ["x"]]})
        self.assertEqual(path, "/api/clear")
        self.assertEqual(payload, {"session": "claude:s", "melodies": ["fail", "auth"], "version": __version__})
        for clears in ([], ["new"], None, "done", 4):
            with self.subTest(clears=clears):
                self.assertEqual(self.run_event(answered | {"clears": clears}), [])

    def test_agents_do_not_share_a_session(self):
        keys = {event.session_key({"agent": agent, "session": "s"}) for agent in ("claude", "codex")}
        self.assertEqual(keys, {"claude:s", "codex:s"})
        key = event.session_key({"agent": "claude", "session": "s" * 999})
        self.assertIsNotNone(key)
        assert key is not None
        self.assertEqual(len(key), 256)

    def test_missing_or_empty_agent_or_session_ignored(self):
        bad_events = (
            {},
            {"agent": "claude"},
            {"session": "s"},
            {"agent": None, "session": None},
            {"agent": "", "session": "s"},
            {"agent": "claude", "session": ""},
            {"agent": "   ", "session": "s"},
            {"agent": "claude", "session": "   "},
            {"agent": 1, "session": "s"},
            {"agent": "claude", "session": ["s"]},
        )
        for bad in bad_events:
            with self.subTest(bad=bad):
                self.assertIsNone(event.session_key(bad))
                self.assertEqual(self.run_event(bad | {"event": "done"}), [])
                self.assertEqual(self.run_event(bad | {"event": "answered", "clears": ["done"]}), [])

    def test_flags_pass_through(self):
        [(_path, payload, port)] = self.run_event(BASE | {"event": "done"}, "--port", "2", "--volume", "0.1")
        self.assertEqual((port, payload["volume"]), (2, 0.1))

    def test_root_flags_replace_the_default_mic(self):
        for argv, expected in (
            (["--root", "440"], (440.0, None, None, None)),
            (["--auto-key"], (None, beep.DEFAULT_AUTO_KEY_SECONDS, None, None)),
            (["--avoid-speech"], (None, None, beep.DEFAULT_AVOID_SPEECH_SECONDS, None)),
            (["--mic", "5"], (None, None, None, 5.0)),
        ):
            with self.subTest(argv=argv):
                [(_path, payload, _port)] = self.run_event(BASE | {"event": "done"}, *argv)
                request = PlayRequest.from_payload(payload)
                self.assertEqual((request.root, request.auto_key, request.avoid_speech, request.mic), expected)

    def test_unknown_and_bad_input_do_nothing(self):
        for data in ({"event": "new"}, {"event": ["done"]}, {}, [], 5, b"", b"{bad", b"\xff"):
            with self.subTest(data=data):
                self.assertEqual(self.run_event(data), [])
        self.assertEqual(self.run_event(BASE | {"event": "done"}, "--bogus"), [])

    def test_script_exits_zero_without_site_packages(self):
        env = os.environ | {"CONSO_BEEP_PORT": "1"}
        for data in (b"{bad", b'{"event": "answered", "clears": ["done"]}'):
            command = [sys.executable, "-S", str(MAIN), "event"]
            done = subprocess.run(command, input=data, env=env, capture_output=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)

    def test_every_melody_exists(self):
        self.assertLessEqual(set(event.MELODY_OF.values()), set(MELODIES))


if __name__ == "__main__":
    unittest.main()
