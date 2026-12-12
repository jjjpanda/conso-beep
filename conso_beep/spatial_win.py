import os
import pathlib
import sys

from . import hostwin
from .ffi import bind
from .spatial import compute_monitor_pan, resolve_spatial_values

if sys.platform == "win32":
    import ctypes
    import ctypes.wintypes as wt
    import uuid
    import winreg

    _STOP_PROCS = frozenset(
        {
            "explorer.exe",
            "services.exe",
            "svchost.exe",
            "wininit.exe",
            "winlogon.exe",
            "csrss.exe",
            "smss.exe",
            "sihost.exe",
            "system",
            "idle",
        }
    )
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _GW_OWNER = 4
    _GWL_EXSTYLE = -20
    _WS_EX_TOOLWINDOW = 0x00000080
    _MONITOR_DEFAULTTONEAREST = 2
    _TH32CS_SNAPPROCESS = 0x00000002
    _COINIT_APARTMENTTHREADED = 0x2
    _CLSCTX_ALL = 0x17
    _CLSID_VDA = "{AA509086-5CA9-4C25-8F95-589D3C07B48A}"
    _IID_VDA = "{A5CD92FF-29BE-454C-8D04-D82879FB3F1B}"
    _VD_REG_PATH = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\VirtualDesktops"
    _SESSION_INFO_PATH = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\SessionInfo"

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wt.DWORD),
            ("cntUsage", wt.DWORD),
            ("th32ProcessID", wt.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wt.DWORD),
            ("cntThreads", wt.DWORD),
            ("th32ParentProcessID", wt.DWORD),
            ("pcPriClassBase", wt.LONG),
            ("dwFlags", wt.DWORD),
            ("szExeFile", wt.WCHAR * 260),
        ]

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", wt.LONG),
            ("top", wt.LONG),
            ("right", wt.LONG),
            ("bottom", wt.LONG),
        ]

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("rcMonitor", _RECT),
            ("rcWork", _RECT),
            ("dwFlags", wt.DWORD),
        ]

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wt.DWORD),
            ("Data2", wt.WORD),
            ("Data3", wt.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _ole32 = ctypes.WinDLL("ole32", use_last_error=True)

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    _MONITORENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(_RECT), wt.LPARAM)

    bind(_kernel32, "CreateToolhelp32Snapshot", wt.HANDLE, wt.DWORD, wt.DWORD)
    bind(_kernel32, "Process32FirstW", wt.BOOL, wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
    bind(_kernel32, "Process32NextW", wt.BOOL, wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
    bind(_kernel32, "CloseHandle", wt.BOOL, wt.HANDLE)
    bind(_kernel32, "GetConsoleWindow", wt.HWND)
    bind(_kernel32, "ProcessIdToSessionId", wt.BOOL, wt.DWORD, ctypes.POINTER(wt.DWORD))

    bind(_user32, "EnumWindows", wt.BOOL, _WNDENUMPROC, wt.LPARAM)
    bind(_user32, "IsWindowVisible", wt.BOOL, wt.HWND)
    bind(_user32, "GetWindow", wt.HWND, wt.HWND, wt.UINT)
    bind(_user32, "GetWindowLongW", wt.LONG, wt.HWND, ctypes.c_int)
    bind(_user32, "GetClassNameW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
    bind(_user32, "GetWindowTextLengthW", ctypes.c_int, wt.HWND)
    bind(_user32, "GetWindowTextW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
    bind(_user32, "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
    bind(_user32, "EnumDisplayMonitors", wt.BOOL, wt.HDC, ctypes.POINTER(_RECT), _MONITORENUMPROC, wt.LPARAM)
    bind(_user32, "GetMonitorInfoW", wt.BOOL, wt.HMONITOR, ctypes.POINTER(_MONITORINFO))
    bind(_user32, "MonitorFromWindow", wt.HMONITOR, wt.HWND, wt.DWORD)

    bind(_ole32, "CoInitializeEx", ctypes.c_long, ctypes.c_void_p, wt.DWORD)
    bind(_ole32, "CoUninitialize", None)
    bind(
        _ole32,
        "CoCreateInstance",
        ctypes.c_long,
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    )

    def snapshot_processes() -> dict[int, tuple[int, str]]:
        snap = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snap or snap == _INVALID_HANDLE_VALUE:
            return {}
        procs: dict[int, tuple[int, str]] = {}
        try:
            pe = _PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = _kernel32.Process32FirstW(snap, ctypes.byref(pe))
            while ok:
                procs[pe.th32ProcessID] = (pe.th32ParentProcessID, pe.szExeFile)
                ok = _kernel32.Process32NextW(snap, ctypes.byref(pe))
        finally:
            _kernel32.CloseHandle(snap)
        return procs

    def parents_from(procs: dict[int, tuple[int, str]]) -> dict[int, int]:
        return {pid: ppid for pid, (ppid, exe) in procs.items() if exe.lower() not in _STOP_PROCS}

    def _window_class(hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        n = _user32.GetClassNameW(hwnd, buf, 256)
        return buf.value[:n] if n > 0 else ""

    def _enum_app_windows() -> list[tuple[int, int, str, str]]:
        windows: list[tuple[int, int, str, str]] = []

        def cb(hwnd: int, _lparam: int) -> bool:
            if not _user32.IsWindowVisible(hwnd) or _user32.GetWindow(hwnd, _GW_OWNER):
                return True
            if _user32.GetWindowLongW(hwnd, _GWL_EXSTYLE) & _WS_EX_TOOLWINDOW:
                return True
            cls = _window_class(hwnd)
            if cls == "PseudoConsoleWindow":
                return True
            title_len = _user32.GetWindowTextLengthW(hwnd)
            if title_len <= 0:
                return True
            title_buf = ctypes.create_unicode_buffer(title_len + 1)
            _user32.GetWindowTextW(hwnd, title_buf, title_len + 1)
            pid = wt.DWORD()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            windows.append((hwnd, pid.value, cls, title_buf.value))
            return True

        _user32.EnumWindows(_WNDENUMPROC(cb), 0)
        return windows

    def _console_host_hwnd(
        parents: dict[int, int] | None,
        windows: list[tuple[int, int, str, str]],
        cwd: str | pathlib.Path | None,
        con_hwnd: int | None = None,
    ) -> int | None:
        if con_hwnd is None:
            con_hwnd = _kernel32.GetConsoleWindow()
        if not con_hwnd or con_hwnd <= 0:
            return None
        con_pid = wt.DWORD()
        if not _user32.GetWindowThreadProcessId(con_hwnd, ctypes.byref(con_pid)):
            return None
        if _window_class(con_hwnd) != "PseudoConsoleWindow" and _user32.IsWindowVisible(con_hwnd):
            return con_hwnd
        if parents is None:
            parents = parents_from(snapshot_processes())
        return hostwin.match_lineage(windows, cwd, hostwin.ancestor_chain(con_pid.value, parents))

    def _find_host_hwnd(
        cwd: str | pathlib.Path | None,
        parents: dict[int, int] | None = None,
        lineage: list[int] | None = None,
        term: str | None = None,
        console_hwnd: int | None = None,
    ) -> int | None:
        windows = _enum_app_windows()
        if not windows:
            return None

        procs: dict[int, tuple[int, str]] | None = None
        if lineage is not None:
            hwnd = hostwin.match_lineage(windows, cwd, lineage)
            if hwnd is None and console_hwnd:
                hwnd = _console_host_hwnd(parents, windows, cwd, con_hwnd=console_hwnd)
        else:
            if parents is None:
                procs = snapshot_processes()
                parents = parents_from(procs)
            hwnd = hostwin.match_lineage(windows, cwd, hostwin.ancestor_chain(os.getpid(), parents))
            if hwnd is None:
                hwnd = _console_host_hwnd(parents, windows, cwd)
        if hwnd is not None:
            return hwnd
        if procs is None:
            procs = snapshot_processes()
        hint_windows = [
            (h, p, c if c == "CASCADIA_HOSTING_WINDOW_CLASS" else pathlib.Path(procs.get(p, (0, ""))[1]).stem, t)
            for h, p, c, t in windows
        ]
        return hostwin.match_hint(hint_windows, cwd, term=term)

    def _get_monitor_pan(hwnd: int) -> tuple[float, int, int]:
        monitors: list[tuple[int, int, int, int, int]] = []

        def cb(hmon: int, _hdc: int, _lprect: object, _lparam: int) -> bool:
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if _user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcMonitor
                monitors.append((hmon, r.left, r.top, r.right, r.bottom))
            return True

        _user32.EnumDisplayMonitors(None, None, _MONITORENUMPROC(cb), 0)
        target_hmon = _user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
        return compute_monitor_pan(monitors, target_hmon)

    def _read_desktop_ids(key) -> list[uuid.UUID]:
        try:
            ids_raw, _ = winreg.QueryValueEx(key, "VirtualDesktopIDs")
            return [uuid.UUID(bytes_le=ids_raw[i : i + 16]) for i in range(0, len(ids_raw) - 15, 16)]
        except OSError:
            return []

    def _read_current_guid(key) -> uuid.UUID | None:
        try:
            cur_raw, _ = winreg.QueryValueEx(key, "CurrentVirtualDesktop")
            return uuid.UUID(bytes_le=cur_raw) if len(cur_raw) == 16 else None
        except OSError:
            return None

    def _read_session_guid(si_key, sub: str) -> uuid.UUID | None:
        try:
            with winreg.OpenKey(si_key, f"{sub}\\VirtualDesktops") as vd_key:
                return _read_current_guid(vd_key)
        except OSError:
            return None

    def _first_session_guid(si_key) -> uuid.UUID | None:
        idx = 0
        while True:
            try:
                sub = winreg.EnumKey(si_key, idx)
            except OSError:
                return None
            idx += 1
            cur = _read_session_guid(si_key, sub)
            if cur is not None:
                return cur

    def _current_session_id() -> int | None:
        sid = wt.DWORD()
        if not _kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
            return None
        return int(sid.value)

    def _read_session_current() -> uuid.UUID | None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SESSION_INFO_PATH) as si_key:
                sid = _current_session_id()
                if sid is not None:
                    cur = _read_session_guid(si_key, str(sid))
                    if cur is not None:
                        return cur
                return _first_session_guid(si_key)
        except OSError:
            return None

    def _read_registry_desktops() -> tuple[list[uuid.UUID], uuid.UUID | None]:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _VD_REG_PATH) as key:
                ids = _read_desktop_ids(key)
                cur = _read_current_guid(key)
        except OSError:
            return ([], None)
        return (ids, cur if cur is not None else _read_session_current())

    def _get_desktop_info(hwnd: int) -> tuple[int | None, bool | None]:
        desktop_ids, cur_guid = _read_registry_desktops()
        hr_init = _ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
        did_init = hr_init >= 0
        ptr = ctypes.c_void_p()
        try:
            clsid = _GUID.from_buffer_copy(uuid.UUID(_CLSID_VDA).bytes_le)
            iid = _GUID.from_buffer_copy(uuid.UUID(_IID_VDA).bytes_le)
            hr = _ole32.CoCreateInstance(ctypes.byref(clsid), None, _CLSCTX_ALL, ctypes.byref(iid), ctypes.byref(ptr))
            if hr < 0 or not ptr.value:
                return (None, None)

            vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            is_cur_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wt.HWND, ctypes.POINTER(wt.BOOL))(vtable[3])
            get_id_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wt.HWND, ctypes.POINTER(_GUID))(vtable[4])

            on_cur_val = wt.BOOL()
            hr_cur = is_cur_fn(ptr, hwnd, ctypes.byref(on_cur_val))
            on_current: bool | None = bool(on_cur_val.value) if hr_cur >= 0 else None
            if on_current is True:
                return (0, True)

            win_guid_raw = _GUID()
            hr_id = get_id_fn(ptr, hwnd, ctypes.byref(win_guid_raw))
            if hr_id >= 0 and cur_guid is not None:
                win_guid = uuid.UUID(bytes_le=bytes(win_guid_raw))
                if win_guid in desktop_ids and cur_guid in desktop_ids:
                    delta = desktop_ids.index(win_guid) - desktop_ids.index(cur_guid)
                    return (delta, on_current)
            return (None, on_current)
        finally:
            if ptr.value:
                vt = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                ctypes.WINFUNCTYPE(wt.ULONG, ctypes.c_void_p)(vt[2])(ptr)
            if did_init:
                _ole32.CoUninitialize()


def console_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    return int(_kernel32.GetConsoleWindow() or 0)


def detect(
    cwd: str | pathlib.Path,
    parents: dict[int, int] | None = None,
    lineage: list[int] | None = None,
    term: str | None = None,
    console_hwnd: int | None = None,
) -> tuple[float, float, int, str]:
    if sys.platform != "win32":
        return (0.0, 0.0, 0, "unsupported")
    hwnd = _find_host_hwnd(cwd, parents=parents, lineage=lineage, term=term, console_hwnd=console_hwnd)
    if not hwnd:
        return (0.0, 0.0, 0, "no window")
    mon_pan, col, total = _get_monitor_pan(hwnd)
    delta, on_current = _get_desktop_info(hwnd)
    return resolve_spatial_values(mon_pan, delta, on_current, f"monitor {col}/{total}")
