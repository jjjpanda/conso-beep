import sys
import threading
from collections.abc import Callable

from .constants import MAX_TICKS

MONITOR_PAN_WIDTH = 0.6
BACKGROUND_MUFFLE = 0.70
DETECT_TIMEOUT_S = 1.0
MAX_DETECT_THREADS = 2


def compute_monitor_pan(
    monitors: list[tuple[int, int, int, int, int]],
    target_hmon: int,
) -> tuple[float, int, int]:
    if not monitors:
        return (0.0, 1, 1)

    ordered = sorted(
        monitors,
        key=lambda m: (m[1], m[2]),
    )
    col_map: dict[int, int] = {}
    col_idx = 0
    col_left, col_right = ordered[0][1], ordered[0][3]

    for hmon, left, _top, right, _bottom in ordered:
        overlap = min(right, col_right) - max(left, col_left)
        min_width = min(max(1, right - left), max(1, col_right - col_left))
        if overlap < 0.5 * min_width:
            col_idx += 1
            col_left, col_right = left, right
        else:
            col_left = min(col_left, left)
            col_right = max(col_right, right)
        col_map[hmon] = col_idx

    num_cols = col_idx + 1
    if target_hmon not in col_map:
        return (0.0, 1, num_cols)

    target_col = col_map[target_hmon]
    if num_cols <= 1:
        return (0.0, 1, 1)

    pan = MONITOR_PAN_WIDTH * (-1.0 + 2.0 * target_col / (num_cols - 1))
    return (pan, target_col + 1, num_cols)


def resolve_spatial_values(
    monitor_pan: float,
    desktop_delta: int | None,
    on_current_desktop: bool | None,
    mon_label: str = "monitor",
) -> tuple[float, float, int, str]:
    if on_current_desktop is False:
        if desktop_delta is not None and desktop_delta != 0:
            pan = -1.0 if desktop_delta < 0 else 1.0
            muffle = min(1.0, BACKGROUND_MUFFLE + 0.15 * (abs(desktop_delta) - 1))
            return (pan, muffle, min(MAX_TICKS, abs(desktop_delta)), f"desktop {desktop_delta:+d}")
        return (monitor_pan, BACKGROUND_MUFFLE, 1, "other desktop")
    return (monitor_pan, 0.0, 0, mon_label)


def monitor_of(monitors, rect):
    def overlap(m):
        _id, left, top, right, bottom = m
        return max(0, min(right, rect[2]) - max(left, rect[0])) * max(0, min(bottom, rect[3]) - max(top, rect[1]))

    def distance(m):
        _id, left, top, right, bottom = m
        x, y = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
        return max(left - x, 0, x - right) ** 2 + max(top - y, 0, y - bottom) ** 2

    best = max(monitors, key=overlap, default=None)
    if best and not overlap(best):
        best = min(monitors, key=distance)
    return best[0] if best else None


def place(monitors, target, delta, on_current):
    pan, col, total = compute_monitor_pan(monitors, target)
    return resolve_spatial_values(pan, delta, on_current, f"monitor {col}/{total}")


_SpatialResult = tuple[float, float, int, str]


class _SpatialWorker:
    def __init__(self, max_threads: int = MAX_DETECT_THREADS) -> None:
        self._lock = threading.Lock()
        self._max_threads = max_threads
        self._busy = False
        self._overflow = 0
        self._job: tuple[Callable[[], _SpatialResult], threading.Event, list[_SpatialResult]] | None = None
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def _run(self) -> None:
        while True:
            self._wake.wait()
            with self._lock:
                self._wake.clear()
                job = self._job
                self._job = None
            if job is None:
                continue
            fn, done, out = job
            try:
                out[0] = fn()
            finally:
                with self._lock:
                    self._busy = False
                done.set()

    def _run_one_off(
        self,
        fn: Callable[[], _SpatialResult],
        done: threading.Event,
        out: list[_SpatialResult],
    ) -> None:
        try:
            out[0] = fn()
        finally:
            with self._lock:
                self._overflow -= 1
            done.set()

    def run(self, fn: Callable[[], _SpatialResult], timeout: float) -> _SpatialResult:
        done = threading.Event()
        out: list[_SpatialResult] = [(0.0, 0.0, 0, "timeout")]
        with self._lock:
            if not self._busy:
                if self._overflow >= self._max_threads:
                    return out[0]
                if self._thread is None or not self._thread.is_alive():
                    self._thread = threading.Thread(target=self._run, daemon=True)
                    self._thread.start()
                self._busy = True
                self._job = (fn, done, out)
                self._wake.set()
            elif 1 + self._overflow < self._max_threads:
                threading.Thread(target=self._run_one_off, args=(fn, done, out), daemon=True).start()
                self._overflow += 1
            else:
                return out[0]
        done.wait(timeout)
        return out[0]


_worker = _SpatialWorker()


def detect_spatial(window: int | str) -> _SpatialResult:
    return _worker.run(lambda: _detect(window), DETECT_TIMEOUT_S)


def _detect(window: int | str) -> _SpatialResult:
    try:
        if sys.platform == "win32":
            from . import spatial_win as backend
        elif sys.platform == "darwin":
            from . import spatial_mac as backend
        elif sys.platform.startswith("linux"):
            from . import spatial_linux as backend
        else:
            return (0.0, 0.0, 0, "unsupported")
        return backend.detect(window)
    except Exception:
        return (0.0, 0.0, 0, "fallback")
