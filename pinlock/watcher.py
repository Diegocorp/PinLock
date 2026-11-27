"""Win32 helpers: find/launch/hide/close protected apps, idle time, monitors,
hotkey and minimize hooks.

An app is identified by the full image path of its processes (not by the PID
we launched), so this also covers an app that was already running and every
window it owns.
"""

from __future__ import annotations

import ctypes
import os
import queue
import re
import subprocess
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# Short-lived popups that are not app content; hiding and later re-showing
# them would only leave stale tooltips or menus on screen.
_IGNORED_CLASSES = frozenset({"tooltips_class32", "#32768", "SysShadow", "IME", "MSCTFIME UI"})

TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0
WM_CLOSE = 0x0010
GW_OWNER = 4
SW_HIDE = 0
SW_SHOW = 5
SW_RESTORE = 9


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = wintypes.BOOL
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = wintypes.BOOL
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.TerminateProcess.restype = wintypes.BOOL
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def process_image_path(pid: int) -> str | None:
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return buf.value
    finally:
        kernel32.CloseHandle(handle)


def _same_file(image: str, target: str) -> bool:
    if _norm(image) == target:
        return True
    try:
        return os.path.samefile(image, target)
    except OSError:
        return False


_VERSIONED_DIR = re.compile(r"^app-\d[\w.\-]*$", re.IGNORECASE)


def _same_app(image: str, target: str) -> bool:
    r"""Same file, or the same program in another versioned folder of an app
    that updates itself into app-<version> folders (Discord, Slack, ...):
    ...\Discord\app-1.0.9\Discord.exe matches ...\Discord\app-1.0.10\Discord.exe."""
    if _same_file(image, target):
        return True
    img, tgt = os.path.normcase(image), target
    img_dir, tgt_dir = os.path.dirname(img), os.path.dirname(tgt)
    return (os.path.basename(img) == os.path.basename(tgt)
            and bool(_VERSIONED_DIR.match(os.path.basename(img_dir)))
            and bool(_VERSIONED_DIR.match(os.path.basename(tgt_dir)))
            and os.path.dirname(img_dir) == os.path.dirname(tgt_dir))


def find_app_pids(exe_path: str) -> set[int]:
    """PIDs of every running process whose image is *exe_path*.

    realpath resolves 8.3 names, junctions and symlinks in the configured path;
    samefile then catches any other spelling of the same file.
    """
    target = os.path.normcase(os.path.realpath(exe_path))
    target_name = os.path.basename(target)
    pids: set[int] = set()
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if os.path.normcase(entry.szExeFile) == target_name:
                image = process_image_path(entry.th32ProcessID)
                if image and _same_app(image, target):
                    pids.add(entry.th32ProcessID)
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return pids


def window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value


def _has_area(hwnd: int) -> bool:
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False
    return rect.right > rect.left and rect.bottom > rect.top


def is_main_window(hwnd: int) -> bool:
    """Unowned top-level window (what has a taskbar button and gets minimized)."""
    return not user32.GetWindow(hwnd, GW_OWNER)


def app_windows(pids: set[int], *, include_hidden: bool = False,
                main_only: bool = False) -> list[int]:
    """Top-level windows of *pids*, top-most first.

    By default: every visible window with some area (main windows, dialogs,
    tool palettes), so hiding them leaves nothing of the app on screen.
    """
    found: list[int] = []
    if not pids:
        return found

    @WNDENUMPROC
    def callback(hwnd: int, _lparam: int) -> bool:
        if window_pid(hwnd) not in pids:
            return True
        if not include_hidden and not (user32.IsWindowVisible(hwnd) and _has_area(hwnd)):
            return True
        if main_only and not is_main_window(hwnd):
            return True
        if window_class(hwnd) in _IGNORED_CLASSES:
            return True
        found.append(hwnd)
        return True

    user32.EnumWindows(callback, 0)
    return found


def owned_windows(owners: set[int], pids: set[int] | None = None) -> list[int]:
    """Visible windows owned (directly or via other owned windows) by any of
    *owners*: dialogs and tool palettes that Windows shows again when their
    owner is restored, even if the owner itself is hidden."""
    found: list[int] = []
    if not owners:
        return found

    @WNDENUMPROC
    def callback(hwnd: int, _lparam: int) -> bool:
        if hwnd in owners or not user32.IsWindowVisible(hwnd):
            return True
        if pids is not None and window_pid(hwnd) not in pids:
            return True
        owner = user32.GetWindow(hwnd, GW_OWNER)
        for _ in range(16):  # owner chains are short; guard against loops
            if not owner:
                break
            if owner in owners:
                if window_class(hwnd) not in _IGNORED_CLASSES:
                    found.append(hwnd)
                break
            owner = user32.GetWindow(owner, GW_OWNER)
        return True

    user32.EnumWindows(callback, 0)
    return found


def is_minimized(hwnd: int) -> bool:
    return bool(user32.IsIconic(hwnd))


def is_visible(hwnd: int) -> bool:
    return bool(user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd))


def hide_windows(hwnds: list[int]) -> list[int]:
    """Hide windows (removes their taskbar buttons). Returns the ones asked to hide.

    Asynchronous: a busy or hung app must never freeze PinLock. Whether a hide
    really took effect is checked later (see App._enforce_hidden)."""
    hidden = []
    for hwnd in hwnds:
        if user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd):
            user32.ShowWindowAsync(hwnd, SW_HIDE)
            hidden.append(hwnd)
    return hidden


def show_windows(hwnds: list[int]) -> None:
    """Show hidden windows (given top-most first) and focus the top main window."""
    shown = [h for h in hwnds if user32.IsWindow(h)]
    for hwnd in reversed(shown):
        user32.ShowWindowAsync(hwnd, SW_RESTORE if user32.IsIconic(hwnd) else SW_SHOW)
    mains = [h for h in shown if is_main_window(h)]
    if mains or shown:
        user32.SetForegroundWindow((mains or shown)[0])


GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_CAPTION = 0x00C00000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long


def is_transient(hwnd: int) -> bool:
    """Tooltips, menus, notification popups and similar short-lived windows.

    They are hidden while an app is locked but never shown again by PinLock:
    the app re-creates them when it needs them, and showing a stale one would
    leave it stuck on screen. Main (unowned, non-tool) windows are never
    transient, so an app's real windows always come back."""
    ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF
    if ex & (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE):
        return True
    style = user32.GetWindowLongW(hwnd, GWL_STYLE) & 0xFFFFFFFF
    return not is_main_window(hwnd) and (style & WS_CAPTION) != WS_CAPTION


def _terminate(pid: int) -> None:
    handle = kernel32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, pid)
    if not handle:
        return
    try:
        kernel32.TerminateProcess(handle, 1)
        kernel32.WaitForSingleObject(handle, 2000)
    finally:
        kernel32.CloseHandle(handle)


def close_app(exe_path: str, hidden: list[int] | tuple[int, ...] = (),
              grace_s: float = 3.0) -> bool:
    """Ask the app's main windows (and *hidden*, the ones we hid) to close,
    then terminate whatever is still running after *grace_s*: a "save
    changes?" prompt, a hung app, or one that only hides in the tray.

    Returns True if no process of the app remains afterwards.
    """
    pids = find_app_pids(exe_path)
    if not pids:
        return True
    targets = app_windows(pids, main_only=True)
    targets += [h for h in hidden if h not in targets and user32.IsWindow(h)
                and window_pid(h) in pids]
    for hwnd in targets:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        pids = find_app_pids(exe_path)
        if not pids:
            return True
        time.sleep(0.15)
    # A "close tabs?"/"save?" prompt, a hung process, or a tray app: force it.
    for pid in find_app_pids(exe_path):
        _terminate(pid)
    return not find_app_pids(exe_path)


def launch_app(exe_path: str, launch: str = "") -> None:
    """Start the app: through its shortcut (*launch*, keeps its arguments and
    working folder) when there is one, otherwise the .exe directly."""
    target = launch or exe_path
    if target.lower().endswith(".lnk"):
        os.startfile(target)  # type: ignore[attr-defined]
        return
    _spawn(target)


def _spawn(exe_path: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [exe_path],
        cwd=os.path.dirname(exe_path) or None,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
    )


# --- Idle time ---------------------------------------------------------------

class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
user32.GetLastInputInfo.restype = wintypes.BOOL
kernel32.GetTickCount.argtypes = []
kernel32.GetTickCount.restype = wintypes.DWORD


def idle_ms_from_ticks(now_tick: int, last_input_tick: int) -> int:
    """Milliseconds between two 32-bit tick counts, correct across the 49.7-day wrap."""
    return (now_tick - last_input_tick) & 0xFFFFFFFF


def get_idle_seconds() -> float:
    """Seconds since the last keyboard/mouse input in this session."""
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return idle_ms_from_ticks(kernel32.GetTickCount(), info.dwTime) / 1000.0


class IdleTimer:
    """Fires once when idle time reaches the timeout; re-arms after new input."""

    def __init__(self, timeout_s: int,
                 idle_source: Callable[[], float] = get_idle_seconds) -> None:
        self.timeout_s = timeout_s
        self._source = idle_source
        self._fired = False

    def check(self) -> bool:
        if self.timeout_s <= 0:
            return False
        if self._source() >= self.timeout_s:
            if not self._fired:
                self._fired = True
                return True
            return False
        self._fired = False
        return False

    def reset(self) -> None:
        self._fired = False


# --- Windows session lock (Win+L) -----------------------------------------------

_wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
_wtsapi32.WTSQuerySessionInformationW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
    ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
_wtsapi32.WTSQuerySessionInformationW.restype = wintypes.BOOL
_wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]
_wtsapi32.WTSFreeMemory.restype = None
_WTS_CURRENT_SERVER = None
_WTS_CURRENT_SESSION = 0xFFFFFFFF
_WTS_SESSION_INFO_EX = 25
_WTS_SESSIONSTATE_LOCK = 0


def session_locked() -> bool | None:
    """True while Windows is locked (Win+L, lock screen), False when not,
    None if it cannot be told.

    Asks for the session's lock flag instead of looking at the input desktop,
    so a UAC prompt (which also switches desktops) does not count as locked."""
    buf, size = ctypes.c_void_p(), wintypes.DWORD()
    if not _wtsapi32.WTSQuerySessionInformationW(
            _WTS_CURRENT_SERVER, _WTS_CURRENT_SESSION, _WTS_SESSION_INFO_EX,
            ctypes.byref(buf), ctypes.byref(size)):
        return None
    try:
        if size.value < 20:
            return None
        # WTSINFOEXW: DWORD Level, then (8-byte aligned, as the union holds
        # LARGE_INTEGERs) WTSINFOEX_LEVEL1_W {SessionId, SessionState, SessionFlags, ...}
        level, _pad, _sid, _state, flags = (ctypes.c_long * 5).from_address(buf.value)
        if level != 1 or flags not in (0, 1):
            return None
        return flags == _WTS_SESSIONSTATE_LOCK
    finally:
        _wtsapi32.WTSFreeMemory(buf)


# --- Monitors ----------------------------------------------------------------

@dataclass(frozen=True)
class Monitor:
    x: int
    y: int
    width: int
    height: int
    primary: bool


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


MONITORINFOF_PRIMARY = 1
MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                       MONITORENUMPROC, wintypes.LPARAM]
user32.EnumDisplayMonitors.restype = wintypes.BOOL
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
user32.GetMonitorInfoW.restype = wintypes.BOOL


def monitors() -> list[Monitor]:
    """Every display, in physical pixels (the process is DPI aware)."""
    found: list[Monitor] = []

    @MONITORENUMPROC
    def callback(hmon: int, _hdc: int, _rect: object, _lparam: int) -> bool:
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            found.append(Monitor(r.left, r.top, r.right - r.left, r.bottom - r.top,
                                 bool(info.dwFlags & MONITORINFOF_PRIMARY)))
        return True

    user32.EnumDisplayMonitors(None, None, callback, 0)
    return found


# --- Win32 event thread (global hotkey) ----------------------------------------

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000
MOD_NOREPEAT = 0x4000
HOTKEY_ID = 1
WM_APP_SET_HOTKEY = 0x8000 + 1  # WM_APP + 1: re-register with the stored hotkey

user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL
user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                               wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

# Events put on the queue for the UI thread.
EVENT_HOTKEY = "hotkey"
EVENT_HOTKEY_FAILED = "hotkey_failed"


# --- Minimize / restore lock (WinEvent hook) -------------------------------------

EVENT_SYSTEM_MINIMIZESTART = 0x0016
EVENT_SYSTEM_MINIMIZEEND = 0x0017
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
OBJID_WINDOW = 0
CHILDID_SELF = 0
PM_REMOVE = 0x0001
QS_ALLINPUT = 0x04FF
MWMO_INPUTAVAILABLE = 0x0004
INFINITE = 0xFFFFFFFF
WAIT_FAILED = 0xFFFFFFFF

WINEVENTPROC = ctypes.WINFUNCTYPE(
    None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG,
    wintypes.LONG, wintypes.DWORD, wintypes.DWORD)
user32.SetWinEventHook.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE,
                                   WINEVENTPROC, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
user32.SetWinEventHook.restype = wintypes.HANDLE
user32.UnhookWinEvent.argtypes = [wintypes.HANDLE]
user32.UnhookWinEvent.restype = wintypes.BOOL
user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindowAsync.restype = wintypes.BOOL
user32.MsgWaitForMultipleObjectsEx.argtypes = [
    wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
user32.MsgWaitForMultipleObjectsEx.restype = wintypes.DWORD

EVENT_HIDDEN_ON_MINIMIZE = "hidden_on_minimize"  # cover mode: window hidden, payload hwnd
EVENT_RESTORE_ATTEMPT = "restore_attempt"  # a locked window was restored; now hidden
EVENT_ACTIVATE = "activate"  # the launcher was started again
EVENT_THREAD_ERROR = "thread_error"


def hide_window_async(hwnd: int) -> None:
    # Async so a hung app cannot block the hook thread.
    user32.ShowWindowAsync(hwnd, SW_HIDE)


def app_key(exe_path: str) -> str:
    """Stable identity of a protected app: its normalized program path."""
    return os.path.normcase(os.path.realpath(exe_path))


class AppRegistry:
    """Which programs are protected and which of them are locked.

    Shared between the UI thread (which changes it) and the hook thread
    (which asks it about every window that appears). Nothing is cached per
    PID, because Windows reuses PIDs; the cheap file-name check comes first so
    unrelated programs cost one image-path query per event.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._targets: dict[str, str] = {}  # key -> normalized real path
        self._by_name: dict[str, list[str]] = {}  # lower-case file name -> keys
        self._locked: set[str] = set()

    def set_apps(self, exe_paths: list[str], *, new_unlocked: bool = False) -> list[str]:
        """Protect exactly these programs. New ones start locked (or unlocked
        with *new_unlocked*); ones that stay keep their state. Returns their
        keys, in order."""
        keys = [app_key(p) for p in exe_paths]
        with self._lock:
            known = set(self._targets)
            self._targets = {k: k for k in keys}
            self._by_name = {}
            for k in keys:
                self._by_name.setdefault(os.path.basename(k), []).append(k)
            self._locked = {k for k in keys
                            if k in self._locked or (k not in known and not new_unlocked)}
        return keys

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._targets)

    def set_locked(self, key: str, locked: bool) -> None:
        with self._lock:
            if key not in self._targets:
                return
            if locked:
                self._locked.add(key)
            else:
                self._locked.discard(key)

    def is_locked(self, key: str) -> bool:
        with self._lock:
            return key in self._locked

    def _match(self, image: str | None) -> str | None:
        if not image:
            return None
        with self._lock:
            candidates = list(self._by_name.get(os.path.basename(os.path.normcase(image)), ()))
        for key in candidates:
            if _same_app(image, key):
                return key
        return None

    def app_of_pid(self, pid: int) -> str | None:
        if not pid:
            return None
        with self._lock:
            if not self._targets:
                return None
        return self._match(process_image_path(pid))

    def app_of_window(self, hwnd: int) -> str | None:
        return self.app_of_pid(window_pid(hwnd))

    def running(self) -> dict[str, set[int]]:
        """PIDs of every protected app that is running (one process snapshot)."""
        with self._lock:
            names = set(self._by_name)
        found: dict[str, set[int]] = {}
        if not names:
            return found
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if os.path.normcase(entry.szExeFile) in names:
                    key = self._match(process_image_path(entry.th32ProcessID))
                    if key is not None:
                        found.setdefault(key, set()).add(entry.th32ProcessID)
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
        return found


GA_PARENT = 1
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetDesktopWindow.argtypes = []
user32.GetDesktopWindow.restype = wintypes.HWND
EVENT_OBJECT_SHOW = 0x8002

EVENT_APP_REVEALED = "app_revealed"  # payload (key, hwnd): a locked app showed a window


def is_top_level(hwnd: int) -> bool:
    return user32.GetAncestor(hwnd, GA_PARENT) == user32.GetDesktopWindow()


class ShowGuard:
    """Hides a locked app's windows the moment they appear, however the app
    was started (its own shortcut, a link from another program, Explorer...),
    and asks the UI for the PIN. Runs on the hook thread."""

    def __init__(self, registry: AppRegistry, hide: Callable[[int], None],
                 post: Callable[[tuple[str, object]], None]) -> None:
        self._registry = registry
        self._hide = hide
        self._post = post

    def on_show(self, hwnd: int) -> None:
        if not is_top_level(hwnd):
            return
        key = self._registry.app_of_window(hwnd)
        if key is None or not self._registry.is_locked(key):
            return
        if (not user32.IsWindowVisible(hwnd) or not _has_area(hwnd)
                or window_class(hwnd) in _IGNORED_CLASSES):
            return  # zero-size helper windows and popups are not app content
        self._hide(hwnd)
        self._post((EVENT_APP_REVEALED, (key, hwnd)))


class MinimizeGuard:
    """Decides what happens when an unlocked app's window is minimized or restored.

    Runs on the hook thread so the window is hidden before the UI thread even
    hears about it. A minimized app window becomes "locked": in "close"
    mode it stays minimized with its taskbar button; in "cover" mode it is
    hidden at once. In both modes, if a locked window is restored (by the
    user, by the app itself, or by another program) it is hidden again and
    EVENT_RESTORE_ATTEMPT asks the UI for the PIN. Payloads are (key, hwnd).
    """

    def __init__(self, registry: AppRegistry, mode_of: Callable[[str], str],
                 hide: Callable[[int], None],
                 post: Callable[[tuple[str, object]], None]) -> None:
        self._registry = registry
        self._mode_of = mode_of
        self._hide = hide
        self._post = post
        self._lock = threading.Lock()
        self._pending: dict[int, str] = {}
        self.enabled = True

    def on_minimize_start(self, hwnd: int) -> None:
        if not self.enabled or not is_main_window(hwnd):
            return
        key = self._registry.app_of_window(hwnd)
        if key is None or self._registry.is_locked(key):
            return  # a locked app's windows are already hidden
        with self._lock:
            self._pending[hwnd] = key
        if self._mode_of(key) == "cover":
            self._hide(hwnd)
            self._post((EVENT_HIDDEN_ON_MINIMIZE, (key, hwnd)))

    def on_minimize_end(self, hwnd: int) -> None:
        with self._lock:
            key = self._pending.pop(hwnd, None)
        if key is None:
            return
        self._hide(hwnd)
        self._post((EVENT_RESTORE_ATTEMPT, (key, hwnd)))

    def release(self, hwnds: list[int]) -> None:
        """Unlock these windows (call right before showing them after a PIN)."""
        with self._lock:
            for h in hwnds:
                self._pending.pop(h, None)

    def forget_app(self, key: str) -> None:
        with self._lock:
            self._pending = {h: k for h, k in self._pending.items() if k != key}

    def pending(self) -> dict[int, str]:
        with self._lock:
            return dict(self._pending)


class EventThread(threading.Thread):
    """Owns a Win32 message loop on its own thread.

    Reports hotkey presses, hosts the WinEvent hooks for minimize/restore and
    for windows appearing (out-of-context callbacks are delivered on this
    thread while it pumps messages) and waits on the "PinLock started again"
    event.
    """

    def __init__(self, events: "queue.Queue[tuple[str, object]]",
                 hotkey: tuple[int, int] | None,
                 minimize_guard: MinimizeGuard | None = None,
                 activate_event: int | None = None,
                 show_guard: ShowGuard | None = None) -> None:
        super().__init__(name="win32-events", daemon=True)
        self._events = events
        self._hotkey = hotkey
        self._guard = minimize_guard
        self._show = show_guard
        self._activate = activate_event
        self._ready = threading.Event()
        self._thread_id = 0
        self._registered = False
        self._hotkey_lock = threading.Lock()
        self._proc = WINEVENTPROC(self._on_winevent)  # keep a reference

    def start_and_wait(self, timeout: float = 5.0) -> None:
        self.start()
        self._ready.wait(timeout)

    def _on_winevent(self, _hook: int, event: int, hwnd: int, id_object: int,
                     id_child: int, _thread: int, _time: int) -> None:
        if not hwnd or id_object != OBJID_WINDOW or id_child != CHILDID_SELF:
            return
        try:
            if event == EVENT_OBJECT_SHOW:
                if self._show is not None:
                    self._show.on_show(hwnd)
            elif self._guard is None:
                return
            elif event == EVENT_SYSTEM_MINIMIZESTART:
                self._guard.on_minimize_start(hwnd)
            elif event == EVENT_SYSTEM_MINIMIZEEND:
                self._guard.on_minimize_end(hwnd)
        except Exception as exc:  # never let an exception escape into Win32
            self._events.put((EVENT_THREAD_ERROR, repr(exc)))

    def run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        msg = wintypes.MSG()
        # Make sure this thread has a message queue before anyone posts to it.
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)
        hooks: list[int] = []
        try:
            self._register_hotkey()
            ranges = []
            if self._guard is not None:
                ranges.append((EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZEEND))
            if self._show is not None:
                ranges.append((EVENT_OBJECT_SHOW, EVENT_OBJECT_SHOW))
            for first, last in ranges:
                hook = user32.SetWinEventHook(first, last, None, self._proc, 0, 0,
                                              WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS)
                if hook:
                    hooks.append(hook)
                else:
                    self._events.put((EVENT_THREAD_ERROR, f"SetWinEventHook {first:#x} failed"))
            self._ready.set()
            self._loop(msg)
        except Exception as exc:
            self._events.put((EVENT_THREAD_ERROR, repr(exc)))
        finally:
            self._ready.set()
            for hook in hooks:
                user32.UnhookWinEvent(hook)
            if self._registered:
                user32.UnregisterHotKey(None, HOTKEY_ID)
                self._registered = False

    def _register_hotkey(self) -> None:
        """(Re-)register the stored hotkey. Runs on this thread, which owns it."""
        if self._registered:
            user32.UnregisterHotKey(None, HOTKEY_ID)
            self._registered = False
        with self._hotkey_lock:
            hotkey = self._hotkey
        if hotkey is None:
            return
        mods, vk = hotkey
        self._registered = bool(user32.RegisterHotKey(None, HOTKEY_ID, mods | MOD_NOREPEAT, vk))
        if not self._registered:
            self._events.put((EVENT_HOTKEY_FAILED, ctypes.get_last_error()))

    def set_hotkey(self, hotkey: tuple[int, int] | None) -> None:
        """Change the hotkey; a failure is reported as EVENT_HOTKEY_FAILED."""
        with self._hotkey_lock:
            self._hotkey = hotkey
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_APP_SET_HOTKEY, 0, 0)

    def _loop(self, msg: wintypes.MSG) -> None:
        handles = (wintypes.HANDLE * 1)(self._activate) if self._activate else None
        count = 1 if handles is not None else 0
        while True:
            result = user32.MsgWaitForMultipleObjectsEx(
                count, handles, INFINITE, QS_ALLINPUT, MWMO_INPUTAVAILABLE)
            if result == WAIT_FAILED:
                self._events.put((EVENT_THREAD_ERROR, f"wait failed: {ctypes.get_last_error()}"))
                return
            if count and result == WAIT_OBJECT_0:
                self._events.put((EVENT_ACTIVATE, None))
                continue
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                if msg.message == WM_QUIT:
                    return
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    self._events.put((EVENT_HOTKEY, None))
                elif msg.message == WM_APP_SET_HOTKEY and not msg.hWnd:
                    self._register_hotkey()
                    continue
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

    def stop(self) -> None:
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self.join(2.0)
