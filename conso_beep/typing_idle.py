import glob
import os
import pathlib
import select
import struct
import sys
import threading
import time

TYPING_IDLE_S = 2.5
RELAX_EVERY_S = 1.0
MIN_TYPING_IDLE_S = 0.05
MAX_WAIT_S = 5.0
POLL_S = 0.02
RESCAN_S = 1.0


def required_pause(waited_s):
    steps = max(0.0, waited_s) // RELAX_EVERY_S
    return max(MIN_TYPING_IDLE_S, TYPING_IDLE_S * 0.5 ** steps)


def _windows_idle_seconds():
    if sys.platform != "win32":
        raise OSError("Windows only")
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


def _evdev_input_paths():
    # Bluetooth devices need not have /dev/input/by-id or by-path links.
    word_bits = struct.calcsize("P") * 8
    for path in glob.glob("/dev/input/event*"):
        caps = pathlib.Path("/sys/class/input") / os.path.basename(path) / "device/capabilities/key"
        try:
            # sysfs prints native unsigned-long words, most significant first.
            words = caps.read_text().split()
            keys = sum(int(word, 16) << (i * word_bits) for i, word in enumerate(reversed(words)))
        except (OSError, ValueError):
            continue
        # KEY_A, BTN_LEFT, BTN_TOOL_PEN, BTN_TOOL_FINGER, BTN_TOUCH.
        if any(keys & (1 << code) for code in (30, 0x110, 0x140, 0x145, 0x14A)):
            yield path


def _evdev_idle_seconds():
    fds = {}
    last = [time.monotonic()]

    def rescan():
        paths = set(_evdev_input_paths())
        for path in paths - set(fds.values()):
            try:
                fds[os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))] = path
                last[0] = time.monotonic()
            except OSError:
                pass

    rescan()

    def watch():
        next_scan = time.monotonic() + RESCAN_S
        while True:
            ready = select.select(list(fds), [], [], max(0.0, next_scan - time.monotonic()))[0]
            for fd in ready:
                try:
                    os.read(fd, 4096)
                except OSError:
                    del fds[fd]
                    os.close(fd)
            if ready:
                last[0] = time.monotonic()
            if time.monotonic() >= next_scan:
                rescan()
                next_scan = time.monotonic() + RESCAN_S

    threading.Thread(target=watch, daemon=True).start()
    return lambda: time.monotonic() - last[0] if fds else None


def _linux_idle_seconds():
    if os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        from . import x11

        x11.idle_seconds()
        return x11.idle_seconds
    return _evdev_idle_seconds()


def _platform_idle_seconds():
    try:
        if sys.platform == "win32":
            return _windows_idle_seconds()
        if sys.platform == "darwin":
            from . import macos

            macos.idle_seconds()
            return macos.idle_seconds
        if sys.platform.startswith("linux"):
            return _linux_idle_seconds()
    except (OSError, AttributeError):
        pass
    return lambda: None


_idle_source = None
_idle_lock = threading.Lock()


def idle_seconds():
    global _idle_source
    source = _idle_source
    if source is None:
        with _idle_lock:
            if _idle_source is None:
                _idle_source = _platform_idle_seconds()
            source = _idle_source
    return source()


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
