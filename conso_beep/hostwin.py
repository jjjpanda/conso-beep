import os
import subprocess
import sys

from .spatial import compute_monitor_pan, pick_best_window, resolve_spatial_values

PS_TIMEOUT_S = 0.3
TERMINAL_APPS = {
    "apple_terminal": {"terminal"},
    "iterm.app": {"iterm2"},
    "vscode": {"code", "code - insiders", "code-oss", "codium", "vscodium", "cursor", "windsurf"},
    "wezterm": {"wezterm", "wezterm-gui", "org.wezfurlong.wezterm"},
    "ghostty": {"ghostty", "com.mitchellh.ghostty"},
    "windows_terminal": {"cascadia_hosting_window_class"},
}


def parent_map():
    if sys.platform == "win32":
        from . import spatial_win

        return spatial_win.parents_from(spatial_win.snapshot_processes())
    try:
        out = subprocess.run(
            ["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=PS_TIMEOUT_S
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    pairs = (line.split() for line in out.splitlines())
    return {int(p[0]): int(p[1]) for p in pairs if len(p) == 2}


def term_hint(env=None):
    env = os.environ if env is None else env
    prog = env.get("TERM_PROGRAM", "").lower()
    if prog == "vscode" or any(k.startswith("VSCODE_") for k in env):
        return "vscode"
    if prog:
        return prog
    if "WT_SESSION" in env:
        return "windows_terminal"
    return ""


def _linux_parent(pid):
    try:
        with open(f"/proc/{pid}/status", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("PPid:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def _walk_ancestors(pid, parent_of):
    chain = []
    while pid > 1 and pid not in chain:
        parent = parent_of(pid)
        if parent is None:
            break
        chain.append(pid)
        pid = parent
    return chain


def lineage(pid, parents=None):
    if pid <= 1:
        return []
    if parents is not None:
        return ancestor_chain(pid, parents)
    if sys.platform.startswith("linux"):
        chain = _walk_ancestors(pid, _linux_parent)
        if chain:
            return chain
    elif sys.platform == "darwin":
        try:
            from . import macos

            chain = _walk_ancestors(pid, macos.parent_pid)
            if chain:
                return chain
        except (OSError, AttributeError):
            pass
    return ancestor_chain(pid, parent_map())


def _alive(line, i, parents):
    pid = line[i]
    if parents is not None:
        return pid in parents and (i + 1 == len(line) or parents[pid] == line[i + 1])
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True


def anchors(lines):
    parents = parent_map() if sys.platform == "win32" else None
    return [next((pid for i, pid in enumerate(line) if _alive(line, i, parents)), None) for line in lines]


def ancestor_chain(pid, parents):
    return _walk_ancestors(pid, parents.get)


def match_lineage(windows, cwd, chain):
    by_pid = {}
    for wid, wpid, _app, title in windows:
        by_pid.setdefault(wpid, []).append((wid, title))
    for ancestor in chain:
        if ancestor in by_pid:
            wid = pick_best_window(by_pid[ancestor], cwd)
            if wid is not None:
                return wid
    return None


def match_hint(windows, cwd, term=None):
    hint = term_hint() if term is None else term.lower()
    apps = TERMINAL_APPS.get(hint, set())
    hinted = [(wid, title) for wid, _p, app, title in windows if app.lower() in apps]
    return pick_best_window(hinted or [(wid, title) for wid, _p, _a, title in windows], cwd)


def find_host(windows, cwd, pid=None, parents=None, lineage=None, term=None):
    chain = (
        lineage
        if lineage is not None
        else ancestor_chain(os.getpid() if pid is None else pid, parent_map() if parents is None else parents)
    )
    wid = match_lineage(windows, cwd, chain)
    return wid if wid is not None else match_hint(windows, cwd, term=term)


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
