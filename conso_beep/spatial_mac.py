from . import hostwin, macos
from .spatial import BACKGROUND_MUFFLE

MIN_WINDOW_PX = 50
TAB_SPREAD = 0.4


def _anchor_window(window, windows):
    spaces = macos.window_spaces(window["kCGWindowNumber"])
    if spaces is None:
        return window, [], False
    background = not window.get("kCGWindowIsOnscreen") and not spaces
    if not background:
        return window, spaces, False
    owner = window.get("kCGWindowOwnerPID")
    siblings = sorted(
        (w for w in windows if w is not window and w.get("kCGWindowOwnerPID") == owner),
        key=_area,
        reverse=True,
    )
    for sibling in siblings:
        sibling_spaces = macos.window_spaces(sibling["kCGWindowNumber"])
        if sibling_spaces:
            return sibling, sibling_spaces, True
    return window, spaces, True


def detect(cwd, parents=None, lineage=None, term=None):
    windows = [w for w in macos.window_list() if _is_app_window(w)]
    entries = [
        (
            w["kCGWindowNumber"],
            w.get("kCGWindowOwnerPID", 0),
            w.get("kCGWindowOwnerName", ""),
            w.get("kCGWindowName", ""),
        )
        for w in windows
    ]
    wid = hostwin.find_host(entries, cwd, parents=parents, lineage=lineage, term=term)
    if wid is None:
        return (0.0, 0.0, 0, "no window")

    window = next(w for w in windows if w["kCGWindowNumber"] == wid)
    anchor, spaces, background = _anchor_window(window, windows)
    bounds = anchor["kCGWindowBounds"]
    rect = (bounds["X"], bounds["Y"], bounds["X"] + bounds["Width"], bounds["Y"] + bounds["Height"])
    monitors = macos.displays()
    target = hostwin.monitor_of(monitors, rect)
    delta, on_current = space_delta(macos.managed_spaces(), spaces)
    pan, muffle, ticks, label = hostwin.place(monitors, target, delta, on_current)
    if background and on_current is not False:
        muffle, ticks, label = BACKGROUND_MUFFLE, 1, "background tab"
    title = window.get("kCGWindowName", "")
    if on_current is not False and title:
        pan, label = _tab_pan(window.get("kCGWindowOwnerPID", 0), title, pan, label)
    return (pan, muffle, ticks, f"{label} [{title}]" if title else label)


def _tab_pan(pid, title, pan, label):
    try:
        group = next((g for g in macos.tab_groups(pid) if title in g), [])
    except Exception:
        group = []
    if len(group) < 2:
        return pan, label
    i, n = group.index(title), len(group)
    return max(-1.0, min(1.0, pan + TAB_SPREAD * (2 * i / (n - 1) - 1))), f"{label}, tab {i + 1}/{n}"


def permission_hints():
    try:
        missing = macos.missing_permissions()
    except (OSError, AttributeError):
        return []
    return [f"grant {name} to your editor or terminal, then fully restart it" for name in missing]


def _area(w):
    b = w.get("kCGWindowBounds", {})
    return b.get("Width", 0) * b.get("Height", 0)


def _is_app_window(w):
    b = w.get("kCGWindowBounds", {})
    return (
        w.get("kCGWindowLayer") == 0
        and w.get("kCGWindowAlpha", 1) > 0
        and b.get("Width", 0) >= MIN_WINDOW_PX
        and b.get("Height", 0) >= MIN_WINDOW_PX
    )


def _space_id(space):
    return space.get("id64", space.get("ManagedSpaceID"))


def space_delta(display_spaces, window_spaces):
    for display in display_spaces:
        ids = [_space_id(s) for s in display.get("Spaces", [])]
        current = _space_id(display.get("Current Space", {}))
        hits = [s for s in window_spaces if s in ids]
        if not hits or current not in ids:
            continue
        if current in hits:
            return (0, True)
        return (ids.index(hits[0]) - ids.index(current), False)
    return (None, None)
