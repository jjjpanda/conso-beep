import json
import os
import subprocess

from . import spatial

STICKY_DESKTOP = 0xFFFFFFFF
IPC_TIMEOUT_S = 0.18


def detect(window):
    if os.environ.get("WAYLAND_DISPLAY"):
        if os.environ.get("SWAYSOCK"):
            return _sway(window)
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            return _hyprland(window)
        return (0.0, 0.0, 0, "unsupported wayland")
    if os.environ.get("DISPLAY"):
        return _x11(window)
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


def _x11(window):
    from . import x11

    with x11.Display() as x:
        if window not in x.cardinals(x.root, "_NET_CLIENT_LIST"):
            return (0.0, 0.0, 0, "no window")
        monitors = x.monitors()
        rect = x.rect(window)
        desktop = _first(x.cardinals(window, "_NET_WM_DESKTOP"))
        current = _first(x.cardinals(x.root, "_NET_CURRENT_DESKTOP"))
        visible = {desktop} if x.viewable(window) else ()
        delta = desktop_delta(desktop, current, visible)
    return spatial.place(monitors, spatial.monitor_of(monitors, rect), *delta)


def sway_views(node, output=None, workspace=None):
    if node.get("type") == "output":
        output = node.get("name")
    elif node.get("type") == "workspace":
        workspace = (node.get("name"), node.get("num", -1))
    children = node.get("nodes", []) + node.get("floating_nodes", [])
    if not children and node.get("pid"):
        yield (node["id"], output, workspace)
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


def _sway(window):
    views = sway_views(_ipc("swaymsg", "-r", "-t", "get_tree"))
    view = next((v for v in views if v[0] == window), None)
    if view is None:
        return (0.0, 0.0, 0, "no window")
    _id, output, workspace = view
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
    return spatial.place(monitors, output, *sway_delta(workspace, focused, visible))


def _hyprland(window):
    client = next((c for c in _ipc("hyprctl", "-j", "clients") if c["address"] == window), None)
    if client is None:
        return (0.0, 0.0, 0, "no window")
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
    return spatial.place(monitors, client.get("monitor"), *delta)
