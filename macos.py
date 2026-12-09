import ctypes
import functools
import plistlib

from hostwin import bind

FRAMEWORK = "/System/Library/Frameworks/{0}.framework/{0}"
PRIVATE_FRAMEWORK = "/System/Library/PrivateFrameworks/{0}.framework/{0}"
BINARY_PLIST = 200
ALL_SPACES = 7
WINDOW_LIST_ALL_EXCEPT_DESKTOP = 16
COMBINED_SESSION = 0
ANY_INPUT_EVENT = 0xFFFFFFFF
MAX_DISPLAYS = 16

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
def skylight():
    try:
        lib, prefix = ctypes.CDLL(PRIVATE_FRAMEWORK.format("SkyLight")), "SLS"
    except OSError:
        lib, prefix = cg(), "CGS"
    connection = bind(lib, prefix + "MainConnectionID", ctypes.c_int32)()
    managed = bind(lib, prefix + "CopyManagedDisplaySpaces", _vp, ctypes.c_int32)
    for_windows = bind(lib, prefix + "CopySpacesForWindows", _vp, ctypes.c_int32, ctypes.c_int32, _vp)
    return connection, managed, for_windows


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
    rects = ((did, cg().CGDisplayBounds(did)) for did in ids[:count.value])
    return [(did, r.x, r.y, r.x + r.w, r.y + r.h) for did, r in rects]


def managed_spaces():
    connection, managed, _ = skylight()
    return from_cf(managed(connection)) or []


def window_spaces(wid):
    connection, _, for_windows = skylight()
    ids = to_cf([wid])
    try:
        return from_cf(for_windows(connection, ALL_SPACES, ids)) or []
    finally:
        cf().CFRelease(ids)


def idle_seconds():
    return cg().CGEventSourceSecondsSinceLastEventType(COMBINED_SESSION, ANY_INPUT_EVENT)
