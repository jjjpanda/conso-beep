import hmac
import http.server
import json
import math
import pathlib
import queue
import secrets
import socket
import sys
import threading
import time
from typing import cast

from . import __version__, audio, haptics, hostwin
from .constants import DAEMON_PORT
from .input_idle import INPUT_IDLE_S, idle_seconds, wait_for_idle

DAEMON_IDLE_S = 600
DEFAULT_COOLDOWN_S = 5.0
MAX_COOLDOWN_S = 60.0
COOLDOWN_POLL_S = 0.1
DAEMON_MAX_MSG_BYTES = 65536
DASHBOARD_HTML = pathlib.Path(__file__).with_name("dashboard.html")


class _DaemonHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"
    state: "_Daemon"

    def server_bind(self):
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()


class _Daemon:
    def __init__(self, parse_request, resolve_spatial_fn, melodies):
        self.parse_request = parse_request
        self.resolve_spatial_fn = resolve_spatial_fn
        self.melodies = melodies
        self.token = secrets.token_hex(16)
        self.controls = {"muted": False, "gain_override": None, "keep_alive": False}
        self.state_lock = threading.Lock()
        self.playback_lock = threading.Lock()
        self.activity = {"ts": time.monotonic(), "pending": 0, "playing": 0}
        self.stop_event = threading.Event()
        self.mic = audio.MicRing()
        self.play_queue: queue.Queue = queue.Queue()
        self.dashboard_queue: queue.Queue = queue.Queue()
        self.waiting = []
        self.played = []

    def supersede(self, request):
        held = [older for older in self.waiting if not older.started]
        chain = request.lineage or []
        for older, anchor in zip(held, hostwin.anchors([older.lineage or [] for older in held]), strict=True):
            if anchor is not None and anchor in chain:
                older.superseded = True
                request.queued_at = min(request.queued_at, older.queued_at)

    def cooldown_left(self, request):
        cooldown = DEFAULT_COOLDOWN_S if request.cooldown is None else request.cooldown
        chain = request.lineage or []
        if not chain or cooldown <= 0:
            return 0.0
        now = time.monotonic()
        with self.state_lock:
            self.played = [(pids, ts) for pids, ts in self.played if now - ts < MAX_COOLDOWN_S]
            played = list(self.played)
        anchors = hostwin.anchors([pids for pids, _ in played])
        last = max(
            (ts for (_, ts), a in zip(played, anchors, strict=True) if a is not None and a in chain), default=None
        )
        return 0.0 if last is None else max(0.0, cooldown - (now - last))

    def wait_cooldown(self, request):
        deadline = time.monotonic() + self.cooldown_left(request)
        while (left := deadline - time.monotonic()) > 0:
            if self.cancelled() or request.superseded:
                return False
            time.sleep(min(left, COOLDOWN_POLL_S))
        return True

    def enqueue(self, request):
        request.superseded = False
        request.started = False
        with self.state_lock:
            request.queued_at = time.monotonic()
            self.supersede(request)
            self.waiting.append(request)
            self.activity["ts"] = request.queued_at
            self.activity["pending"] += 1
            self.play_queue.put(request)

    def enqueue_dashboard(self, request):
        request.superseded = False
        request.started = False
        with self.state_lock:
            request.queued_at = time.monotonic()
            self.activity["ts"] = request.queued_at
            self.activity["playing"] += 1
            self.dashboard_queue.put(request)

    def cancelled(self):
        with self.state_lock:
            return self.stop_event.is_set() or self.controls["muted"]

    def current_gain(self, request):
        with self.state_lock:
            override = self.controls["gain_override"]
        if override is not None:
            return override
        if getattr(request, "volume", None) is not None:
            return request.volume
        seconds = next((s for s in (request.auto_key, request.avoid_speech, request.mic) if s is not None), None)
        if seconds is not None:
            return self.mic.recent_gain(seconds)
        return audio.DEFAULT_GAIN

    def play_request(self, request):
        try:
            with self.state_lock:
                if self.controls["muted"] or getattr(request, "superseded", False):
                    return
            if not self.wait_cooldown(request):
                return
            if request.wait_idle and not wait_for_idle(
                lambda: self.cancelled() or request.superseded,
                since=request.queued_at,
            ):
                return
            with self.playback_lock:
                with self.state_lock:
                    if self.stop_event.is_set() or self.controls["muted"] or getattr(request, "superseded", False):
                        return
                    request.started = True
                root_hz, gain, timbre = self.mic.resolve_for_args(
                    request,
                    timbre_override=getattr(request, "timbre_override", None),
                )
                placement = self.resolve_spatial_fn(request)
                gate = haptics.with_taps(lambda: True, placement[2])

                def play():
                    audio.play_notes(
                        root_hz,
                        gain,
                        request.notes,
                        *placement,
                        wait=True,
                        timbre=timbre,
                        before_play=gate,
                        get_gain=lambda: self.current_gain(request),
                    )

                self.mic.mute_playback()
                try:
                    play()
                except audio.sd.PortAudioError:
                    self.mic.close()
                    audio.reset_device()
                    play()
                finally:
                    self.mic.unmute_playback()
                    if request.lineage:
                        with self.state_lock:
                            self.played.append((request.lineage, time.monotonic()))
        except Exception as e:
            print(f"[beep] daemon playback error: {e!r}", file=sys.stderr)

    def _process(self, request, on_done):
        try:
            if not self.stop_event.is_set():
                self.play_request(request)
        finally:
            with self.state_lock:
                on_done(request)
                self.activity["ts"] = time.monotonic()

    def _drain_queue(self, q, on_done, spawn=False):
        while (request := q.get()) is not None and not self.stop_event.is_set():
            if spawn:
                threading.Thread(target=self._process, args=(request, on_done), daemon=True).start()
            else:
                self._process(request, on_done)

    def worker_loop(self):
        def finish(request):
            self.waiting.remove(request)
            self.activity["pending"] -= 1

        self._drain_queue(self.play_queue, finish, spawn=True)

    def dashboard_loop(self):
        def finish(_request):
            self.activity["playing"] -= 1

        self._drain_queue(self.dashboard_queue, finish)

    def idle_expired(self):
        with self.state_lock:
            return (
                not self.controls["keep_alive"]
                and self.activity["pending"] == 0
                and self.activity["playing"] == 0
                and (time.monotonic() - self.activity["ts"]) >= DAEMON_IDLE_S
            )

    def status(self):
        mic_status = self.mic.snapshot_status()
        with self.state_lock:
            ctrl = dict(self.controls)
            if ctrl["keep_alive"]:
                idle_remaining = None
            elif self.activity["pending"] or self.activity["playing"]:
                idle_remaining = DAEMON_IDLE_S
            else:
                idle_remaining = max(0, round(DAEMON_IDLE_S - (time.monotonic() - self.activity["ts"])))
            ctrl["idle_remaining_s"] = idle_remaining
            pending = self.activity["pending"]
        input_idle_s = idle_seconds()
        return {
            "mic": mic_status,
            "controls": ctrl,
            "queue": pending,
            "input": {
                "idle_s": input_idle_s,
                "idle": None if input_idle_s is None else input_idle_s > INPUT_IDLE_S,
            },
            "melodies": list(self.melodies.keys()),
            "melody_notes": {k: " ".join(v) for k, v in self.melodies.items()},
        }

    def dashboard_argv(self, body):
        melody_name = body.get("melody")
        raw_notes = body.get("notes")
        use_mic = body.get("use_mic", True)
        if not isinstance(use_mic, bool):
            return "use_mic must be boolean"
        if melody_name is not None:
            if not isinstance(melody_name, str) or melody_name not in self.melodies:
                return "unknown melody"
            note_tokens = list(self.melodies[melody_name])
        elif isinstance(raw_notes, str):
            note_tokens = raw_notes.split()
        elif isinstance(raw_notes, list) and all(isinstance(x, str) for x in raw_notes):
            note_tokens = raw_notes
        else:
            return "expected melody or notes"
        if not note_tokens:
            return "at least one note is required"
        try:
            pan = float(body.get("pan", 0.0))
            muffle = float(body.get("muffle", 0.0))
            ticks = int(body.get("ticks", 0))
        except (TypeError, ValueError):
            return "invalid spatial parameter"
        return (["--mic"] if use_mic else []) + [
            f"--pan={pan:.4f}",
            f"--muffle={muffle:.4f}",
            f"--ticks={ticks}",
            "--",
            *note_tokens,
        ]

    def play(self, body):
        if isinstance(body, dict) and "argv" not in body:
            argv = self.dashboard_argv(body)
            if isinstance(argv, str):
                return 400, {"error": argv}
            timbre_req = body.get("timbre")
            queued = False
        else:
            if isinstance(body, dict) and body.get("version", __version__) != __version__:
                return 409, {"error": "version mismatch", "version": __version__}
            argv = body.get("argv") if isinstance(body, dict) else body
            timbre_req = None
            queued = True
        if not isinstance(argv, list) or not all(isinstance(x, str) for x in argv):
            return 400, {"error": "expected list of strings"}
        try:
            request = self.parse_request(argv)
        except (Exception, SystemExit) as e:
            return 400, {"error": repr(e)}
        request.timbre_override = timbre_req if timbre_req in audio.TIMBRES else None
        with self.state_lock:
            self.activity["ts"] = time.monotonic()
            muted = self.controls["muted"]
        if request.notes and not muted:
            if queued:
                self.enqueue(request)
            else:
                self.enqueue_dashboard(request)
        return 200, {"ok": True, "muted": muted}

    @staticmethod
    def controls_error(body):
        if not isinstance(body, dict):
            return "expected JSON object"
        if "muted" in body and not isinstance(body["muted"], bool):
            return "muted must be boolean"
        if "keep_alive" in body and not isinstance(body["keep_alive"], bool):
            return "keep_alive must be boolean"
        go = body.get("gain_override")
        if go is not None and (
            not isinstance(go, (int, float)) or isinstance(go, bool) or not math.isfinite(go) or go < 0.0 or go > 1.0
        ):
            return "gain_override must be null or in [0, 1]"
        return None

    def update_controls(self, body):
        error = self.controls_error(body)
        if error:
            return 400, {"error": error}
        go = body.get("gain_override")
        with self.state_lock:
            self.activity["ts"] = time.monotonic()
            if "muted" in body:
                self.controls["muted"] = body["muted"]
            if "keep_alive" in body:
                self.controls["keep_alive"] = body["keep_alive"]
            if "gain_override" in body:
                self.controls["gain_override"] = None if go is None else float(go)
            return 200, {"controls": dict(self.controls)}


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    @property
    def _daemon_server(self) -> _DaemonHTTPServer:
        return cast(_DaemonHTTPServer, self.server)

    @property
    def state(self) -> _Daemon:
        return self._daemon_server.state

    def _valid_origin_and_host(self):
        bound = self._daemon_server.server_port
        host = (self.headers.get("Host") or "").strip().lower()
        allowed_hosts = {f"127.0.0.1:{bound}", f"localhost:{bound}", "127.0.0.1", "localhost"}
        if host not in allowed_hosts:
            return False
        origin = self.headers.get("Origin")
        if origin is not None:
            allowed_origins = {f"http://127.0.0.1:{bound}", f"http://localhost:{bound}"}
            if origin.strip().lower() not in allowed_origins:
                return False
        return True

    def _valid_token(self):
        supplied = self.headers.get("X-Conso-Token", "")
        return hmac.compare_digest(supplied, self.state.token)

    def _send_bytes(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status, payload):
        self._send_bytes(status, "application/json; charset=utf-8", json.dumps(payload).encode("utf-8"))

    def _read_json_body(self):
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self._send_json(400, {"error": "missing Content-Length"})
            return None
        try:
            length = int(raw_len)
        except ValueError:
            self._send_json(400, {"error": "invalid Content-Length"})
            return None
        if length < 0:
            self._send_json(400, {"error": "invalid Content-Length"})
            return None
        if length > DAEMON_MAX_MSG_BYTES:
            self._send_json(413, {"error": "payload too large"})
            return None
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "invalid JSON"})
            return None

    def do_GET(self):
        if not self._valid_origin_and_host():
            self._send_json(403, {"error": "forbidden"})
            return
        path = self.path.split("?", 1)[0]
        if path == "/":
            html = DASHBOARD_HTML.read_text(encoding="utf-8").replace("{{TOKEN}}", self.state.token)
            self._send_bytes(200, "text/html; charset=utf-8", html.encode("utf-8"))
        elif path == "/api/status":
            self._send_json(200, self.state.status())
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        if not self._valid_origin_and_host():
            self._send_json(403, {"error": "forbidden"})
            return
        path = self.path.split("?", 1)[0]
        if path in ("/api/controls", "/api/stop") and not self._valid_token():
            self._send_json(403, {"error": "invalid token"})
            return
        body = self._read_json_body()
        if body is None:
            return
        if path == "/api/play":
            status, payload = self.state.play(body)
            self._send_json(status, payload)
            if status == 409:
                self.state.stop_event.set()
        elif path == "/api/controls":
            self._send_json(*self.state.update_controls(body))
        elif path == "/api/stop":
            self.state.stop_event.set()
            self._send_json(200, {"ok": True})
        else:
            self._send_json(404, {"error": "not found"})


def serve(args, parse_request, resolve_spatial_fn, melodies, port=DAEMON_PORT, ready_event=None, bound_port_out=None):
    state = _Daemon(parse_request, resolve_spatial_fn, melodies)
    try:
        server = _DaemonHTTPServer(("127.0.0.1", port), _Handler)
    except OSError:
        if args.notes:
            root_hz, gain, timbre = audio.resolve_mic(args)
            placement = resolve_spatial_fn(args)
            audio.play_notes(
                root_hz,
                gain,
                args.notes,
                *placement,
                timbre=timbre,
                before_play=haptics.with_taps(wait_for_idle if args.wait_idle else (lambda: True), placement[2]),
            )
        return 0

    server.state = state
    server.timeout = 0.5
    haptics.warm()
    if bound_port_out is not None:
        bound_port_out.append(server.server_port)
    if ready_event is not None:
        ready_event.set()

    worker = threading.Thread(target=state.worker_loop, daemon=True)
    dashboard_worker = threading.Thread(target=state.dashboard_loop, daemon=True)
    worker.start()
    dashboard_worker.start()

    try:
        if args.notes:
            state.enqueue(args)
        while not state.stop_event.is_set():
            server.handle_request()
            if state.idle_expired():
                break
    finally:
        state.stop_event.set()
        server.server_close()
        state.play_queue.put(None)
        state.dashboard_queue.put(None)
        worker.join(timeout=5.0)
        dashboard_worker.join(timeout=5.0)
        state.mic.close()

    return 0
