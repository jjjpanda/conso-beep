import os
import pathlib
import re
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


def pick_best_window(
    candidates: list[tuple[int, str]],
    cwd: str | pathlib.Path | None,
) -> int | None:
    if len(candidates) == 1:
        return candidates[0][0]
    if not candidates or not cwd:
        return None

    components: list[str] = []
    cur = pathlib.Path(os.path.abspath(str(cwd)))
    for _ in range(4):
        if cur.name:
            components.append(cur.name.lower())
        parent = cur.parent
        if parent == cur:
            break
        cur = parent

    best_hwnd = None
    best_score = 0

    for hwnd, title in candidates:
        segments = [
            re.sub(r"(?:\s*(?:\(Workspace\)|\[[^\]]+\]))+$", "", seg, flags=re.I).strip().lower()
            for seg in re.split(r" - | \u2014 ", title)
        ]
        title_lower = title.lower()
        win_score = 0
        for d, comp in enumerate(components):
            if comp in segments:
                win_score = max(win_score, 100 - d)
            elif len(comp) >= 2 and re.search(rf"(?<![a-z0-9_]){re.escape(comp)}(?![a-z0-9_])", title_lower):
                win_score = max(win_score, 50 - d)
        if win_score > best_score:
            best_score = win_score
            best_hwnd = hwnd
        elif win_score and win_score == best_score:
            best_hwnd = None

    return best_hwnd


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


def detect_spatial(
    cwd: str | pathlib.Path | None = None,
    parents: dict[int, int] | None = None,
    lineage: list[int] | None = None,
    term: str | None = None,
    console_hwnd: int | None = None,
) -> _SpatialResult:
    try:
        target_cwd = cwd or os.getcwd()
    except OSError:
        return (0.0, 0.0, 0, "fallback")
    return _worker.run(
        lambda: _detect(target_cwd, parents=parents, lineage=lineage, term=term, console_hwnd=console_hwnd),
        DETECT_TIMEOUT_S,
    )


def _detect(
    cwd: str | pathlib.Path,
    parents: dict[int, int] | None = None,
    lineage: list[int] | None = None,
    term: str | None = None,
    console_hwnd: int | None = None,
) -> tuple[float, float, int, str]:
    try:
        if sys.platform == "win32":
            from . import spatial_win as backend

            return backend.detect(cwd, parents=parents, lineage=lineage, term=term, console_hwnd=console_hwnd)
        if sys.platform == "darwin":
            from . import spatial_mac as backend
        elif sys.platform.startswith("linux"):
            from . import spatial_linux as backend
        else:
            return (0.0, 0.0, 0, "unsupported")
        return backend.detect(cwd, parents=parents, lineage=lineage, term=term)
    except Exception:
        return (0.0, 0.0, 0, "fallback")
