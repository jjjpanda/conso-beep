import ctypes
import functools
import threading

from .ffi import bind

ANY_PROPERTY_TYPE = 0
IS_VIEWABLE = 2
MAX_PROPERTY_LONGS = 1 << 16

_vp = ctypes.c_void_p
_ul = ctypes.c_ulong
_int = ctypes.c_int
_uint = ctypes.c_uint
_idle_lock = threading.Lock()


class _ScreenInfo(ctypes.Structure):
    _fields_ = [
        ("screen", _int),
        ("x", ctypes.c_short),
        ("y", ctypes.c_short),
        ("w", ctypes.c_short),
        ("h", ctypes.c_short),
    ]


class _WindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", _int),
        ("y", _int),
        ("width", _int),
        ("height", _int),
        ("border_width", _int),
        ("depth", _int),
        ("visual", _vp),
        ("root", _ul),
        ("cls", _int),
        ("bit_gravity", _int),
        ("win_gravity", _int),
        ("backing_store", _int),
        ("backing_planes", _ul),
        ("backing_pixel", _ul),
        ("save_under", _int),
        ("colormap", _ul),
        ("map_installed", _int),
        ("map_state", _int),
        ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", _int),
        ("screen", _vp),
    ]


class _SaverInfo(ctypes.Structure):
    _fields_ = [("window", _ul), ("state", _int), ("kind", _int), ("since", _ul), ("idle", _ul), ("mask", _ul)]


_ignore_errors = ctypes.CFUNCTYPE(_int, _vp, _vp)(lambda _display, _event: 0)


@functools.cache
def xlib():
    lib = ctypes.CDLL("libX11.so.6")
    p = ctypes.POINTER
    bind(lib, "XInitThreads", _int)()
    bind(lib, "XSetErrorHandler", _vp, _vp)(ctypes.cast(_ignore_errors, _vp))
    bind(lib, "XOpenDisplay", _vp, ctypes.c_char_p)
    bind(lib, "XCloseDisplay", _int, _vp)
    bind(lib, "XDefaultRootWindow", _ul, _vp)
    bind(lib, "XInternAtom", _ul, _vp, ctypes.c_char_p, _int)
    bind(
        lib,
        "XGetWindowProperty",
        _int,
        _vp,
        _ul,
        _ul,
        ctypes.c_long,
        ctypes.c_long,
        _int,
        _ul,
        p(_ul),
        p(_int),
        p(_ul),
        p(_ul),
        p(p(ctypes.c_ubyte)),
    )
    bind(lib, "XFree", _int, _vp)
    bind(lib, "XGetGeometry", _int, _vp, _ul, p(_ul), p(_int), p(_int), p(_uint), p(_uint), p(_uint), p(_uint))
    bind(lib, "XGetWindowAttributes", _int, _vp, _ul, p(_WindowAttributes))
    bind(lib, "XTranslateCoordinates", _int, _vp, _ul, _ul, _int, _int, p(_int), p(_int), p(_ul))
    return lib


class Display:
    def __init__(self):
        self.lib = xlib()
        self.dpy = self.lib.XOpenDisplay(None)
        if not self.dpy:
            raise OSError("cannot open X display")
        self.root = self.lib.XDefaultRootWindow(self.dpy)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.lib.XCloseDisplay(self.dpy)

    def _prop(self, win, name):
        atom = self.lib.XInternAtom(self.dpy, name.encode(), 1)
        kind, fmt, count, after = _ul(), _int(), _ul(), _ul()
        data = ctypes.POINTER(ctypes.c_ubyte)()
        if (
            not atom
            or self.lib.XGetWindowProperty(
                self.dpy,
                win,
                atom,
                0,
                MAX_PROPERTY_LONGS,
                0,
                ANY_PROPERTY_TYPE,
                ctypes.byref(kind),
                ctypes.byref(fmt),
                ctypes.byref(count),
                ctypes.byref(after),
                ctypes.byref(data),
            )
            or not data
        ):
            return None, 0
        try:
            if fmt.value == 32:
                return [v & 0xFFFFFFFF for v in ctypes.cast(data, ctypes.POINTER(_ul))[: count.value]], 32
            return ctypes.string_at(data, count.value * fmt.value // 8), fmt.value
        finally:
            self.lib.XFree(data)

    def cardinals(self, win, name):
        value, fmt = self._prop(win, name)
        return value if fmt == 32 and isinstance(value, list) else []

    def text(self, win, name):
        value, _fmt = self._prop(win, name)
        return value.decode(errors="replace") if isinstance(value, bytes) else ""

    def rect(self, win):
        x, y, w, h = _int(), _int(), _uint(), _uint()
        ignored_ul, ignored_int, ignored_uint = _ul(), _int(), _uint()
        self.lib.XTranslateCoordinates(
            self.dpy, win, self.root, 0, 0, ctypes.byref(x), ctypes.byref(y), ctypes.byref(ignored_ul)
        )
        self.lib.XGetGeometry(
            self.dpy,
            win,
            ctypes.byref(ignored_ul),
            ctypes.byref(ignored_int),
            ctypes.byref(ignored_int),
            ctypes.byref(w),
            ctypes.byref(h),
            ctypes.byref(ignored_uint),
            ctypes.byref(ignored_uint),
        )
        return (x.value, y.value, x.value + w.value, y.value + h.value)

    def viewable(self, win):
        attrs = _WindowAttributes()
        return (
            bool(self.lib.XGetWindowAttributes(self.dpy, win, ctypes.byref(attrs))) and attrs.map_state == IS_VIEWABLE
        )

    def monitors(self):
        try:
            xinerama = ctypes.CDLL("libXinerama.so.1")
        except OSError:
            return []
        query = bind(xinerama, "XineramaQueryScreens", ctypes.POINTER(_ScreenInfo), _vp, ctypes.POINTER(_int))
        count = _int()
        screens = query(self.dpy, ctypes.byref(count))
        if not screens:
            return []
        try:
            return [(s.screen, s.x, s.y, s.x + s.w, s.y + s.h) for s in screens[: count.value]]
        finally:
            self.lib.XFree(screens)


@functools.cache
def _screensaver():
    lib = ctypes.CDLL("libXss.so.1")
    bind(lib, "XScreenSaverAllocInfo", ctypes.POINTER(_SaverInfo))
    bind(lib, "XScreenSaverQueryInfo", _int, _vp, _ul, ctypes.POINTER(_SaverInfo))
    return lib, Display(), lib.XScreenSaverAllocInfo()


def idle_seconds():
    with _idle_lock:
        lib, display, info = _screensaver()
        if not lib.XScreenSaverQueryInfo(display.dpy, display.root, info):
            return None
        return info.contents.idle / 1000.0


def close_screensaver():
    with _idle_lock:
        if _screensaver.cache_info().currsize:
            _lib, display, info = _screensaver()
            display.lib.XFree(info)
            display.lib.XCloseDisplay(display.dpy)
            _screensaver.cache_clear()
