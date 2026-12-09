import hostwin
import macos

MIN_WINDOW_PX = 50


def detect(cwd):
    windows = [w for w in macos.window_list() if _is_app_window(w)]
    wid = hostwin.find_host([(w["kCGWindowNumber"], w.get("kCGWindowOwnerPID", 0), w.get("kCGWindowOwnerName", ""),
                              w.get("kCGWindowName", "")) for w in windows], cwd)
    if wid is None:
        return (0.0, 0.0, 0, "no window")
    b = next(w["kCGWindowBounds"] for w in windows if w["kCGWindowNumber"] == wid)
    monitors = macos.displays()
    target = hostwin.monitor_of(monitors, (b["X"], b["Y"], b["X"] + b["Width"], b["Y"] + b["Height"]))
    return hostwin.place(monitors, target, *space_delta(macos.managed_spaces(), macos.window_spaces(wid)))


def _is_app_window(w):
    b = w.get("kCGWindowBounds", {})
    return (w.get("kCGWindowLayer") == 0 and w.get("kCGWindowAlpha", 1) > 0
            and b.get("Width", 0) >= MIN_WINDOW_PX and b.get("Height", 0) >= MIN_WINDOW_PX)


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
