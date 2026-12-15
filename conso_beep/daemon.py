import hmac
import http.server
import json
import math
import os
import pathlib
import queue
import secrets
import socket
import sys
import threading
import time
from collections import deque
from typing import Any, cast

from . import __version__, haptics, hostwin, mic, room, synth
from .constants import DAEMON_PORT
from .input_idle import INPUT_IDLE_S, idle_seconds, wait_for_idle
from .input_idle import close as close_idle
from .request import MELODIES, PlayRequest, parse_lineage, parse_note, parse_session

DAEMON_IDLE_S = 600
DEFAULT_COOLDOWN_S = 10.0
LOG_SIZE = 20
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


def _version_mismatch():
    return 409, {"error": "version mismatch", "version": __version__}


class _Daemon:
    def __init__(self, resolve_spatial_fn, melodies=MELODIES):
        self.resolve_spatial_fn = resolve_spatial_fn
        self.melodies = melodies
        self.melody_by_notes = {tuple(parse_note(t) for t in v): k for k, v in melodies.items()}
        self.token = secrets.token_hex(16)
        self.controls: dict[str, Any] = {"muted": False, "gain_override": None, "keep_alive": False}
        self.state_lock = threading.Lock()
        self.playback_lock = threading.Lock()
        self.activity: dict[str, Any] = {"ts": time.monotonic(), "pending": 0, "playing": 0}
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.mic = mic.MicRing()
        self.play_queue: queue.Queue[PlayRequest | None] = queue.Queue()
        self.dashboard_queue: queue.Queue[PlayRequest | None] = queue.Queue()
        self.waiting: list[PlayRequest] = []
        self.log: deque[PlayRequest] = deque(maxlen=LOG_SIZE)
        self.active_threads: set[threading.Thread] = set()

    def _waiting_locked(self, session):
        return [r for r in self.waiting if r.session == session and not r.started and not r.superseded]

    def _apply_supersede_locked(self, request, held, anchors):
        chain = request.lineage or []
        for older, anchor in zip(held, anchors, strict=True):
            if not older.started and anchor is not None and anchor in chain:
                older.superseded = True
                older.phase = "replaced" if request.notes else "cleared"

    def supersede(self, request, melody=None):
        with self.state_lock:
            held = self._waiting_locked(request.session)
        if melody is not None:
            held = [r for r in held if self.melody_by_notes.get(tuple(r.notes)) == melody]
        anchors = hostwin.anchors([older.lineage or [] for older in held]) if held and request.lineage else []
        if not anchors:
            return
        with self.state_lock:
            self._apply_supersede_locked(request, held, anchors)

    def cooldown_left(self, request):
        delay = DEFAULT_COOLDOWN_S if request.cooldown is None else request.cooldown
        return max(0.0, request.queued_at + delay - time.monotonic())

    def wait_cooldown(self, request):
        deadline = time.monotonic() + self.cooldown_left(request)
        while (left := deadline - time.monotonic()) > 0:
            if self.cancelled() or request.superseded:
                return False
            time.sleep(min(left, COOLDOWN_POLL_S))
        return not (self.cancelled() or request.superseded)

    def enqueue(self, request):
        request.superseded = False
        request.started = False
        with self.state_lock:
            held = self._waiting_locked(request.session)
            request.queued_at = time.monotonic()
        anchors = hostwin.anchors([older.lineage or [] for older in held]) if held and request.lineage else []
        with self.state_lock:
            if self.stop_event.is_set():
                return False
            if anchors:
                self._apply_supersede_locked(request, held, anchors)
            self.waiting.append(request)
            self.log.append(request)
            self.activity["ts"] = request.queued_at
            self.activity["pending"] += 1
            self.play_queue.put(request)
            return True

    def enqueue_dashboard(self, request):
        request.superseded = False
        request.started = False
        with self.state_lock:
            if self.stop_event.is_set():
                return False
            request.queued_at = time.monotonic()
            request.cooldown = 0.0
            request.session = request.session or "dashboard"
            self.log.append(request)
            self.activity["ts"] = request.queued_at
            self.activity["playing"] += 1
            self.dashboard_queue.put(request)
            return True

    def request_stop(self):
        self.stop_event.set()
        self.wake_event.set()

    def cancelled(self):
        with self.state_lock:
            return self.stop_event.is_set() or self.controls["muted"]

    def live_gain(self, default_gain: float) -> float:
        with self.state_lock:
            override = self.controls["gain_override"]
        return default_gain if override is None else float(override)

    def _await_turn(self, request):
        with self.state_lock:
            if self.controls["muted"] or request.superseded:
                return False
        if not self.wait_cooldown(request):
            return False
        if not request.wait_idle:
            return True
        with self.state_lock:
            if request.superseded:
                return False
            request.phase = "typing"
        return wait_for_idle(lambda: self.cancelled() or request.superseded)

    def play_request(self, request):
        try:
            if not self._await_turn(request):
                return
            with self.playback_lock:
                with self.state_lock:
                    if self.stop_event.is_set() or self.controls["muted"] or getattr(request, "superseded", False):
                        return
                    request.started = True
                    request.phase = "playing"
                    request.played_at = time.monotonic()
                    gain_override = self.controls["gain_override"]
                root_hz, gain, timbre = self.mic.resolve_for_args(request, gain_override=gain_override)
                beat_ms = self.mic.room_beat_ms() if request.mic or request.auto_key else None
                placement = self.resolve_spatial_fn(request)
                request.snapshot = self._snapshot(placement, root_hz, gain, timbre, beat_ms)
                gate = haptics.with_taps(lambda: True, placement[2])

                def play():
                    synth.play_notes(
                        root_hz,
                        gain,
                        request.notes,
                        *placement,
                        wait=True,
                        timbre=timbre,
                        before_play=gate,
                        get_gain=lambda: self.live_gain(gain),
                        beat_ms=beat_ms,
                    )

                self.mic.mute_playback()
                try:
                    play()
                except synth.PortAudioError:
                    self.mic.close()
                    if synth.reset_device():
                        play()
                    else:
                        self.request_stop()
                        raise
                finally:
                    self.mic.unmute_playback()
                request.phase = "played"
        except Exception as e:
            request.phase = "error"
            print(f"[beep] daemon playback error: {e!r}", file=sys.stderr)

    def _process(self, request, on_done):
        try:
            if not self.stop_event.is_set():
                self.play_request(request)
        finally:
            with self.state_lock:
                on_done(request)
                if request.phase in ("waiting", "typing", "playing"):
                    request.phase = "stopped" if self.stop_event.is_set() else "muted"
                self.active_threads.discard(threading.current_thread())
                self.activity["ts"] = time.monotonic()
                if self.activity["pending"] == 0 and self.activity["playing"] == 0:
                    self.wake_event.set()

    def _drain_queue(self, q, on_done, spawn=False):
        while (request := q.get()) is not None and not self.stop_event.is_set():
            if spawn:
                t = threading.Thread(target=self._process, args=(request, on_done), daemon=True)
                with self.state_lock:
                    self.active_threads.add(t)
                t.start()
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

    def idle_wait_or_stop(self) -> float | None:
        with self.state_lock:
            if self.controls["keep_alive"] or self.activity["pending"] or self.activity["playing"]:
                return None
            remaining = DAEMON_IDLE_S - (time.monotonic() - self.activity["ts"])
            if remaining <= 0:
                self.request_stop()
                return 0.0
            return remaining

    def _snapshot(self, placement, root_hz, gain, timbre, beat_ms):
        room_now = self.mic.snapshot_status()
        pan, muffle, ticks = placement
        return {
            "pan": pan,
            "muffle": muffle,
            "ticks": ticks,
            "root_hz": root_hz,
            "gain": gain,
            "tone": timbre,
            "room_db": room_now["ambient_db"],
            "key": room_now["key"],
            "key_confidence": room_now["key_confidence"],
            "bpm": round(60000 / beat_ms) if beat_ms else None,
            "user_idle_s": idle_seconds(),
        }

    def _log_row(self, r, now):
        return {
            "melody": self.melody_by_notes.get(tuple(r.notes)) or f"{len(r.notes)} notes",
            "session": r.session,
            "folder": pathlib.PurePath(r.cwd).name if r.cwd else None,
            "pid": (r.lineage or [None])[0],
            "status": r.phase,
            "ago_s": round(now - r.queued_at, 1),
            "starts_in_s": round(self.cooldown_left(r), 1) if r.phase == "waiting" else None,
            "waited_s": round(r.played_at - r.queued_at, 1) if r.played_at else None,
            **(r.snapshot or {}),
        }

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
            now = time.monotonic()
            log = [self._log_row(r, now) for r in reversed(self.log)]
        input_idle_s = idle_seconds()
        return {
            "mic": mic_status,
            "controls": ctrl,
            "queue": pending,
            "log": log,
            "input": {
                "idle_s": input_idle_s,
                "idle": None if input_idle_s is None else input_idle_s > INPUT_IDLE_S,
            },
            "thresholds": {
                "music_on": room.MUSIC_CONFIDENCE_THRESHOLD,
                "music_off": mic.MUSIC_EXIT_THRESHOLD,
                "tempo": mic.TEMPO_CONFIDENCE_THRESHOLD,
            },
            "melodies": list(self.melodies.keys()),
            "melody_notes": {k: " ".join(v) for k, v in self.melodies.items()},
        }

    def play(self, body):
        if isinstance(body, dict) and "version" in body:
            if body["version"] != __version__:
                return _version_mismatch()
            queued = True
        else:
            queued = False
        try:
            request = PlayRequest.from_payload(body, self.melodies)
        except ValueError as e:
            return 400, {"error": str(e)}
        with self.state_lock:
            self.activity["ts"] = time.monotonic()
            muted = self.controls["muted"]
        if request.notes and not muted:
            accepted = self.enqueue(request) if queued else self.enqueue_dashboard(request)
            if not accepted:
                return 409, {"error": "daemon shutting down"}
        return 200, {"ok": True, "muted": muted}

    def clear(self, body):
        if not isinstance(body, dict):
            return 400, {"error": "expected JSON object"}
        if body.get("version", __version__) != __version__:
            return _version_mismatch()
        try:
            lineage = parse_lineage(body.get("lineage"))
            session = parse_session(body["session"]) if "session" in body else None
        except ValueError as e:
            return 400, {"error": str(e)}
        melody = body.get("melody")
        if melody is not None and (not isinstance(melody, str) or melody not in self.melodies):
            return 400, {"error": "unknown melody"}
        if lineage:
            self.supersede(PlayRequest(notes=[], lineage=lineage, session=session), melody)
        return 200, {"ok": True}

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
            if "keep_alive" in body:
                self.wake_event.set()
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
                self.state.request_stop()
        elif path == "/api/clear":
            status, payload = self.state.clear(body)
            self._send_json(status, payload)
            if status == 409:
                self.state.request_stop()
        elif path == "/api/controls":
            self._send_json(*self.state.update_controls(body))
        elif path == "/api/stop":
            self.state.request_stop()
            self._send_json(200, {"ok": True})
        else:
            self._send_json(404, {"error": "not found"})


def _nudge_server(port: int) -> None:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            pass
    except OSError:
        pass


def _bind_server(port: int) -> _DaemonHTTPServer | None:
    attempts = 1 if port == 0 else 10
    for attempt in range(attempts):
        try:
            return _DaemonHTTPServer(("127.0.0.1", port), _Handler)
        except OSError:
            if attempt + 1 < attempts:
                time.sleep(0.05)
    return None


def _load_init_request(initial_request, melodies):
    if initial_request is not None:
        return initial_request
    raw_init = os.environ.pop("CONSO_BEEP_INIT", None)
    if not raw_init:
        return None
    try:
        return PlayRequest.from_payload(json.loads(raw_init), melodies)
    except (ValueError, json.JSONDecodeError):
        return None


def _play_fallback(initial_request, resolve_spatial_fn, port):
    if initial_request is None or not initial_request.notes:
        return
    from .beep import send_to_daemon

    if send_to_daemon(initial_request, port=port, strict=True):
        return
    root_hz, gain, timbre = room.resolve_mic(initial_request)
    placement = resolve_spatial_fn(initial_request)
    synth.play_notes(
        root_hz,
        gain,
        initial_request.notes,
        *placement,
        timbre=timbre,
        before_play=haptics.with_taps(
            wait_for_idle if initial_request.wait_idle else (lambda: True),
            placement[2],
        ),
    )


def _watch_idle(state, port):
    while not state.stop_event.is_set():
        state.wake_event.clear()
        if state.stop_event.is_set():
            break
        wait_s = state.idle_wait_or_stop()
        state.wake_event.wait(timeout=wait_s)
    _nudge_server(port)


def serve(
    initial_request,
    resolve_spatial_fn,
    melodies=MELODIES,
    port=DAEMON_PORT,
    ready_event=None,
    bound_port_out=None,
):
    initial_request = _load_init_request(initial_request, melodies)
    server = _bind_server(port)
    if server is None:
        _play_fallback(initial_request, resolve_spatial_fn, port)
        return 0

    state = _Daemon(resolve_spatial_fn, melodies)
    server.state = state
    server.timeout = 2.0 if sys.platform == "win32" else None
    haptics.warm()
    if bound_port_out is not None:
        bound_port_out.append(server.server_port)
    if ready_event is not None:
        ready_event.set()

    threads = [
        threading.Thread(target=state.worker_loop, daemon=True),
        threading.Thread(target=state.dashboard_loop, daemon=True),
        threading.Thread(target=_watch_idle, args=(state, server.server_port), daemon=True),
    ]
    for t in threads:
        t.start()

    try:
        if initial_request is not None and initial_request.notes:
            state.enqueue(initial_request)
        while not state.stop_event.is_set():
            server.handle_request()
    finally:
        state.request_stop()
        server.server_close()
        state.play_queue.put(None)
        state.dashboard_queue.put(None)
        deadline = time.monotonic() + 5.0
        with state.state_lock:
            threads.extend(state.active_threads)
        for t in threads:
            t.join(timeout=max(0.0, deadline - time.monotonic()))
        state.mic.close()
        close_idle()

    return 0
