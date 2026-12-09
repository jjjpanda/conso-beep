import glob
import os
import select
import sys
import threading
import time

TYPING_IDLE_S = 2.5
RELAX_EVERY_S = 5.0
MIN_TYPING_IDLE_S = 0.05
MAX_WAIT_S = 30.0
POLL_S = 0.02
RESCAN_S = 1.0


def required_pause(waited_s):
    """Halve the desired gap every five seconds, down to 50 milliseconds."""
    steps = max(0.0, waited_s) // RELAX_EVERY_S
    return max(MIN_TYPING_IDLE_S, TYPING_IDLE_S * 0.5 ** steps)


def _windows_idle_seconds():
    import ctypes
    from ctypes import wintypes as wt

    class LastInputInfo(ctypes.Structure):
        _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]

    user32 = ctypes.WinDLL("user32")
    kernel32 = ctypes.WinDLL("kernel32")
    user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LastInputInfo)]
    user32.GetLastInputInfo.restype = wt.BOOL
    kernel32.GetTickCount.restype = wt.DWORD

    def idle_seconds():
        info = LastInputInfo(ctypes.sizeof(LastInputInfo), 0)
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0

    return idle_seconds


def _evdev_idle_seconds():
    fds = {}

    def rescan():
        paths = {os.path.realpath(p) for kind in ("kbd", "mouse") for p in glob.glob(f"/dev/input/by-*/*-event-{kind}")}
        for path in paths - set(fds.values()):
            try:
                fds[os.open(path, os.O_RDONLY | os.O_NONBLOCK)] = path
            except OSError:
                pass

    rescan()
    if not fds:
        return lambda: None
    last = [time.monotonic() - MAX_WAIT_S]

    def watch():
        while True:
            ready = select.select(list(fds), [], [], RESCAN_S)[0]
            for fd in ready:
                try:
                    os.read(fd, 4096)
                except OSError:
                    del fds[fd]
                    os.close(fd)
            if ready:
                last[0] = time.monotonic()
            else:
                rescan()

    threading.Thread(target=watch, daemon=True).start()
    return lambda: time.monotonic() - last[0]


def _linux_idle_seconds():
    if os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        import x11

        x11.idle_seconds()
        return x11.idle_seconds
    return _evdev_idle_seconds()


def _platform_idle_seconds():
    try:
        if sys.platform == "win32":
            return _windows_idle_seconds()
        if sys.platform == "darwin":
            import macos

            macos.idle_seconds()
            return macos.idle_seconds
        if sys.platform.startswith("linux"):
            return _linux_idle_seconds()
    except (OSError, AttributeError):
        pass
    return lambda: None


idle_seconds = _platform_idle_seconds()


def wait_for_idle(cancelled=lambda: False, *, since=None):
    """Wait for a progressively shorter input pause, at most MAX_WAIT_S; False if cancelled."""
    started = time.monotonic() if since is None else since
    while not cancelled():
        waited = time.monotonic() - started
        idle = idle_seconds()
        if idle is None or waited >= MAX_WAIT_S or idle > required_pause(waited):
            return True
        time.sleep(POLL_S)
    return False
