import ctypes
import functools
import sys
import threading
import time

from .audio import CLICK_GAP_MS, TICK_MS

IOKIT = "/System/Library/Frameworks/IOKit.framework/IOKit"
MULTITOUCH = "/System/Library/PrivateFrameworks/MultitouchSupport.framework/MultitouchSupport"
ACTUATION_ID = 6
TAP_INTERVAL_S = (TICK_MS + CLICK_GAP_MS) / 1000


_actuator_lock = threading.Lock()


def actuator():
    with _actuator_lock:
        return _load_actuator()


def warm():
    if sys.platform == "darwin":
        threading.Thread(target=actuator, daemon=True).start()


@functools.cache
def _load_actuator():
    if sys.platform != "darwin":
        return None
    try:
        return _open_actuator()
    except (OSError, AttributeError):
        return None


def _open_actuator():
    from . import macos
    from .hostwin import bind

    u32, vp = ctypes.c_uint32, ctypes.c_void_p
    io, mt = ctypes.CDLL(IOKIT), ctypes.CDLL(MULTITOUCH)
    matching = bind(io, "IOServiceMatching", vp, ctypes.c_char_p)(b"AppleMultitouchDevice")
    services = u32()
    if bind(io, "IOServiceGetMatchingServices", ctypes.c_int, u32, vp, ctypes.POINTER(u32))(
            0, matching, ctypes.byref(services)):
        return None
    next_service = bind(io, "IOIteratorNext", u32, u32)
    release = bind(io, "IOObjectRelease", ctypes.c_int, u32)
    read_property = bind(io, "IORegistryEntryCreateCFProperty", vp, u32, vp, vp, u32)
    create = bind(mt, "MTActuatorCreateFromDeviceID", vp, ctypes.c_uint64)
    open_ = bind(mt, "MTActuatorOpen", ctypes.c_int, vp)
    actuate = bind(mt, "MTActuatorActuate", ctypes.c_int, vp, ctypes.c_int32, u32, ctypes.c_float, ctypes.c_float)
    key = macos.to_cf("Multitouch ID")
    try:
        while service := next_service(services):
            device_id = macos.from_cf(read_property(service, key, None, 0))
            release(service)
            ref = create(device_id) if isinstance(device_id, int) else None
            if ref and open_(ref) == 0:
                return lambda: actuate(ref, ACTUATION_ID, 0, 1.0, 2.0)
            if ref:
                macos.cf().CFRelease(ref)
    finally:
        macos.cf().CFRelease(key)
        release(services)
    return None


def tap(count, interval_s=TAP_INTERVAL_S):
    hit = actuator()
    if not hit or count <= 0:
        return

    def run():
        for i in range(count):
            if i:
                time.sleep(interval_s)
            hit()

    threading.Thread(target=run, daemon=True).start()


def with_taps(gate, count):
    tapped = []

    def before_play():
        ready = gate()
        if ready and not tapped:
            tapped.append(count)
            tap(count)
        return ready

    return before_play
