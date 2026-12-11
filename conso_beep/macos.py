import ctypes
import functools
import plistlib

from .ffi import bind

FRAMEWORK = "/System/Library/Frameworks/{0}.framework/{0}"
PRIVATE_FRAMEWORK = "/System/Library/PrivateFrameworks/{0}.framework/{0}"
BINARY_PLIST = 200
ALL_SPACES = 7
WINDOW_LIST_ALL_EXCEPT_DESKTOP = 16
COMBINED_SESSION = 0
ANY_INPUT_EVENT = 0xFFFFFFFF
MAX_DISPLAYS = 16
UTF8 = 0x08000100
AX_TIMEOUT_S = 0.25
PROC_PIDT_SHORTBSDINFO = 13
_SHORT_BSD_INFO_WORDS = 16

_vp = ctypes.c_void_p
_u32 = ctypes.c_uint32


class _CGRect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("w", ctypes.c_double), ("h", ctypes.c_double)]


@functools.cache
def cf():
    lib = ctypes.CDLL(FRAMEWORK.format("CoreFoundation"))
    bind(lib, "CFDataCreate", _vp, _vp, ctypes.c_char_p, ctypes.c_long)
    bind(lib, "CFDataGetLength", ctypes.c_long, _vp)
    bind(lib, "CFDataGetBytePtr", _vp, _vp)
    bind(lib, "CFPropertyListCreateWithData", _vp, _vp, _vp, ctypes.c_ulong, _vp, _vp)
    bind(lib, "CFPropertyListCreateData", _vp, _vp, _vp, ctypes.c_long, ctypes.c_ulong, _vp)
    bind(lib, "CFRelease", None, _vp)
    bind(lib, "CFStringCreateWithCString", _vp, _vp, ctypes.c_char_p, _u32)
    bind(lib, "CFArrayGetCount", ctypes.c_long, _vp)
    bind(lib, "CFArrayGetValueAtIndex", _vp, _vp, ctypes.c_long)
    return lib


@functools.cache
def cg():
    lib = ctypes.CDLL(FRAMEWORK.format("CoreGraphics"))
    bind(lib, "CGWindowListCopyWindowInfo", _vp, _u32, _u32)
    bind(lib, "CGGetActiveDisplayList", ctypes.c_int32, _u32, ctypes.POINTER(_u32), ctypes.POINTER(_u32))
    bind(lib, "CGDisplayBounds", _CGRect, _u32)
    bind(lib, "CGEventSourceSecondsSinceLastEventType", ctypes.c_double, ctypes.c_int32, _u32)
    return lib


@functools.cache
def ax():
    lib = ctypes.CDLL(FRAMEWORK.format("ApplicationServices"))
    bind(lib, "AXIsProcessTrusted", ctypes.c_bool)
    bind(lib, "AXUIElementCreateApplication", _vp, ctypes.c_int32)
    bind(lib, "AXUIElementSetMessagingTimeout", ctypes.c_int32, _vp, ctypes.c_float)
    bind(lib, "AXUIElementCopyAttributeValue", ctypes.c_int32, _vp, _vp, ctypes.POINTER(_vp))
    return lib


@functools.cache
def _libsystem():
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    bind(lib, "proc_pidinfo", ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint64, _vp, ctypes.c_int)
    return lib


def parent_pid(pid):
    buf = (_u32 * _SHORT_BSD_INFO_WORDS)()
    size = ctypes.sizeof(buf)
    if _libsystem().proc_pidinfo(pid, PROC_PIDT_SHORTBSDINFO, 0, ctypes.byref(buf), size) != size:
        return None
    return int(buf[1])


@functools.cache
def skylight():
    try:
        try:
            lib, prefix = ctypes.CDLL(PRIVATE_FRAMEWORK.format("SkyLight")), "SLS"
        except OSError:
            lib, prefix = cg(), "CGS"
        connection = bind(lib, prefix + "MainConnectionID", ctypes.c_int32)()
        managed = bind(lib, prefix + "CopyManagedDisplaySpaces", _vp, ctypes.c_int32)
        for_windows = bind(lib, prefix + "CopySpacesForWindows", _vp, ctypes.c_int32, ctypes.c_int32, _vp)
        return connection, managed, for_windows
    except (OSError, AttributeError):
        return None


def to_cf(value):
    raw = plistlib.dumps(value, fmt=plistlib.FMT_BINARY)
    data = cf().CFDataCreate(None, raw, len(raw))
    try:
        return cf().CFPropertyListCreateWithData(None, data, 0, None, None)
    finally:
        cf().CFRelease(data)


def from_cf(ref):
    if not ref:
        return None
    try:
        data = cf().CFPropertyListCreateData(None, ref, BINARY_PLIST, 0, None)
        if not data:
            return None
        try:
            return plistlib.loads(ctypes.string_at(cf().CFDataGetBytePtr(data), cf().CFDataGetLength(data)))
        finally:
            cf().CFRelease(data)
    finally:
        cf().CFRelease(ref)


def window_list():
    return from_cf(cg().CGWindowListCopyWindowInfo(WINDOW_LIST_ALL_EXCEPT_DESKTOP, 0)) or []


def displays():
    ids = (_u32 * MAX_DISPLAYS)()
    count = _u32()
    if cg().CGGetActiveDisplayList(MAX_DISPLAYS, ids, ctypes.byref(count)):
        return []
    rects = ((did, cg().CGDisplayBounds(did)) for did in ids[: count.value])
    return [(did, r.x, r.y, r.x + r.w, r.y + r.h) for did, r in rects]


def managed_spaces():
    sky = skylight()
    if sky is None:
        return []
    connection, managed, _ = sky
    try:
        return from_cf(managed(connection)) or []
    except (OSError, AttributeError, ValueError):
        return []


def window_spaces(wid):
    sky = skylight()
    if sky is None:
        return None
    connection, _, for_windows = sky
    try:
        ids = to_cf([wid])
        try:
            return from_cf(for_windows(connection, ALL_SPACES, ids)) or []
        finally:
            cf().CFRelease(ids)
    except (OSError, AttributeError, ValueError):
        return None


def idle_seconds():
    return cg().CGEventSourceSecondsSinceLastEventType(COMBINED_SESSION, ANY_INPUT_EVENT)


def missing_permissions():
    missing = []
    preflight = getattr(cg(), "CGPreflightScreenCaptureAccess", None)
    if preflight is not None:
        preflight.restype = ctypes.c_bool
        if not preflight():
            missing.append("Screen Recording")
    if not ax().AXIsProcessTrusted():
        missing.append("Accessibility")
    return missing


def _copy_attr(elem, name):
    if not elem:
        return None
    key = cf().CFStringCreateWithCString(None, name.encode(), UTF8)
    out = _vp()
    try:
        return out.value if ax().AXUIElementCopyAttributeValue(elem, key, ctypes.byref(out)) == 0 else None
    finally:
        cf().CFRelease(key)


def _items(array):
    return [cf().CFArrayGetValueAtIndex(array, i) for i in range(cf().CFArrayGetCount(array))] if array else []


def tab_groups(pid):
    if not ax().AXIsProcessTrusted():
        return []
    refs = []

    def owned(elem, name):
        ref = _copy_attr(elem, name)
        if ref:
            refs.append(ref)
        return ref

    def value(elem, name):
        return from_cf(_copy_attr(elem, name))

    app = ax().AXUIElementCreateApplication(pid)
    if not app:
        return []
    refs.append(app)
    try:
        ax().AXUIElementSetMessagingTimeout(app, AX_TIMEOUT_S)
        groups = []
        for window in _items(owned(app, "AXWindows")):
            bar = owned(owned(window, "AXCloseButton"), "AXParent")
            group = next((c for c in _items(owned(bar, "AXChildren")) if value(c, "AXRole") == "AXTabGroup"), None)
            tabs = [
                value(t, "AXTitle")
                for t in _items(owned(group, "AXChildren"))
                if value(t, "AXSubrole") == "AXTabButton"
            ]
            if tabs and tabs not in groups:
                groups.append(tabs)
        return groups
    except Exception:
        return []
    finally:
        for ref in refs:
            cf().CFRelease(ref)
