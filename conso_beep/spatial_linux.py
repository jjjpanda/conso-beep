import json
import os
import subprocess

from . import hostwin

STICKY_DESKTOP = 0xFFFFFFFF
IPC_TIMEOUT_S = 0.18


def detect(cwd, parents=None, lineage=None, term=None):
    if os.environ.get("WAYLAND_DISPLAY"):
        if os.environ.get("SWAYSOCK"):
            return _sway(cwd, parents=parents, lineage=lineage, term=term)
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            return _hyprland(cwd, parents=parents, lineage=lineage, term=term)
        return (0.0, 0.0, 0, "unsupported wayland")
    if os.environ.get("DISPLAY"):
        return _x11(cwd, parents=parents, lineage=lineage, term=term)
    return (0.0, 0.0, 0, "no display")


def desktop_delta(window, current, visible=()):
    if window is None or current is None:
        return (None, None)
    if window == current or window >= STICKY_DESKTOP or window in visible:
        return (0, True)
    return (window - current, False) if window >= 0 and current >= 0 else (None, False)


def _ipc(*cmd):
    return json.loads(subprocess.run(cmd, capture_output=True, text=True, timeout=IPC_TIMEOUT_S, check=True).stdout)


def _first(values):
    return values[0] if values else None


def _x11(cwd, parents=None, lineage=None, term=None):
    from . import x11

    with x11.Display() as x:
        windows = []
        for win in x.cardinals(x.root, "_NET_CLIENT_LIST"):
            pid = _first(x.cardinals(win, "_NET_WM_PID")) or 0
            app = x.text(win, "WM_CLASS").rstrip("\0").split("\0")[-1]
            title = x.text(win, "_NET_WM_NAME") or x.text(win, "WM_NAME")
            windows.append((win, pid, app, title))
        wid = hostwin.find_host(windows, cwd, parents=parents, lineage=lineage, term=term)
        if wid is None:
            return (0.0, 0.0, 0, "no window")
        monitors = x.monitors()
        rect = x.rect(wid)
        desktop = _first(x.cardinals(wid, "_NET_WM_DESKTOP"))
        current = _first(x.cardinals(x.root, "_NET_CURRENT_DESKTOP"))
        visible = {desktop} if x.viewable(wid) else ()
        delta = desktop_delta(desktop, current, visible)
    return hostwin.place(monitors, hostwin.monitor_of(monitors, rect), *delta)


def sway_views(node, output=None, workspace=None):
    if node.get("type") == "output":
        output = node.get("name")
    elif node.get("type") == "workspace":
        workspace = (node.get("name"), node.get("num", -1))
    children = node.get("nodes", []) + node.get("floating_nodes", [])
    if not children and node.get("pid"):
        app = node.get("app_id") or node.get("window_properties", {}).get("class") or ""
        yield (node["id"], node["pid"], app, node.get("name") or "", output, workspace)
    for child in children:
        yield from sway_views(child, output, workspace)


def sway_delta(workspace, focused, visible):
    if workspace is None or focused is None:
        return (None, None)
    name, num = workspace
    if name == focused["name"] or name in visible:
        return (0, True)
    current = focused.get("num", -1)
    return (num - current, False) if num >= 0 and current >= 0 else (None, False)


def _sway(cwd, parents=None, lineage=None, term=None):
    views = list(sway_views(_ipc("swaymsg", "-r", "-t", "get_tree")))
    wid = hostwin.find_host([v[:4] for v in views], cwd, parents=parents, lineage=lineage, term=term)
    if wid is None:
        return (0.0, 0.0, 0, "no window")
    *_, output, workspace = next(v for v in views if v[0] == wid)
    monitors = [
        (
            o["name"],
            o["rect"]["x"],
            o["rect"]["y"],
            o["rect"]["x"] + o["rect"]["width"],
            o["rect"]["y"] + o["rect"]["height"],
        )
        for o in _ipc("swaymsg", "-r", "-t", "get_outputs")
        if o.get("active")
    ]
    workspaces = _ipc("swaymsg", "-r", "-t", "get_workspaces")
    focused = next((w for w in workspaces if w.get("focused")), None)
    visible = {w["name"] for w in workspaces if w.get("visible")}
    return hostwin.place(monitors, output, *sway_delta(workspace, focused, visible))


def _hyprland(cwd, parents=None, lineage=None, term=None):
    clients = [c for c in _ipc("hyprctl", "-j", "clients") if c.get("mapped", True)]
    entries = [(c["address"], c.get("pid", 0), c.get("class", ""), c.get("title", "")) for c in clients]
    wid = hostwin.find_host(entries, cwd, parents=parents, lineage=lineage, term=term)
    if wid is None:
        return (0.0, 0.0, 0, "no window")
    client = next(c for c in clients if c["address"] == wid)
    screens = _ipc("hyprctl", "-j", "monitors")
    monitors = [
        (
            m["id"],
            m["x"],
            m["y"],
            m["x"] + round(m["width"] / m.get("scale", 1)),
            m["y"] + round(m["height"] / m.get("scale", 1)),
        )
        for m in screens
    ]
    focused = next((m["activeWorkspace"]["id"] for m in screens if m.get("focused")), None)
    visible = {m[key]["id"] for m in screens for key in ("activeWorkspace", "specialWorkspace") if key in m}
    delta = desktop_delta(client["workspace"]["id"], focused, visible)
    return hostwin.place(monitors, client.get("monitor"), *delta)
