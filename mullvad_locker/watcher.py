"""Win32 helpers: find/launch/hide/close Mullvad, idle time, monitors, hotkey thread.

Mullvad is identified by the full image path of its processes (not by the PID
we launched), so this also covers an already-running browser and every window
it owns.
"""

from __future__ import annotations

import ctypes
import os
import queue
import subprocess
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

BROWSER_WINDOW_CLASS = "MozillaWindowClass"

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


def find_browser_pids(exe_path: str) -> set[int]:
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
                if image and _same_file(image, target):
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


def browser_windows(pids: set[int], *, include_hidden: bool = False) -> list[int]:
    """Top-level, unowned Mullvad windows belonging to *pids*."""
    found: list[int] = []
    if not pids:
        return found

    @WNDENUMPROC
    def callback(hwnd: int, _lparam: int) -> bool:
        if (window_pid(hwnd) in pids
                and (include_hidden or user32.IsWindowVisible(hwnd))
                and not user32.GetWindow(hwnd, GW_OWNER)
                and window_class(hwnd) == BROWSER_WINDOW_CLASS):
            found.append(hwnd)
        return True

    user32.EnumWindows(callback, 0)
    return found


def is_visible(hwnd: int) -> bool:
    return bool(user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd))


def hide_windows(hwnds: list[int]) -> list[int]:
    """Hide windows (removes their taskbar buttons). Returns the ones hidden."""
    hidden = []
    for hwnd in hwnds:
        if user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd):
            user32.ShowWindow(hwnd, SW_HIDE)
            hidden.append(hwnd)
    return hidden


def show_windows(hwnds: list[int]) -> None:
    """Show hidden windows (given top-most first) and focus the top one."""
    shown = [h for h in hwnds if user32.IsWindow(h)]
    for hwnd in reversed(shown):
        user32.ShowWindow(hwnd, SW_SHOW)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
    if shown:
        user32.SetForegroundWindow(shown[0])


def _terminate(pid: int) -> None:
    handle = kernel32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, pid)
    if not handle:
        return
    try:
        kernel32.TerminateProcess(handle, 1)
        kernel32.WaitForSingleObject(handle, 2000)
    finally:
        kernel32.CloseHandle(handle)


def close_browser(exe_path: str, grace_s: float = 3.0) -> bool:
    """Ask every Mullvad window to close, then terminate what is left.

    Returns True if no Mullvad process remains afterwards.
    """
    pids = find_browser_pids(exe_path)
    if not pids:
        return True
    for hwnd in browser_windows(pids, include_hidden=True):
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        pids = find_browser_pids(exe_path)
        if not pids:
            return True
        time.sleep(0.15)
    # A "close tabs?" prompt or a hung process: force it.
    for pid in find_browser_pids(exe_path):
        _terminate(pid)
    return not find_browser_pids(exe_path)


def launch_browser(exe_path: str) -> subprocess.Popen[bytes]:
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
    # Async so a hung browser cannot block the hook thread.
    user32.ShowWindowAsync(hwnd, SW_HIDE)


class BrowserMatcher:
    """True for top-level Mullvad windows.

    Not cached: it only runs for MozillaWindowClass windows on minimize events,
    and a PID cache would give wrong answers after PID reuse (e.g. Firefox).
    """

    def __init__(self, exe_path: str) -> None:
        self._target = os.path.normcase(os.path.realpath(exe_path))

    def __call__(self, hwnd: int) -> bool:
        if window_class(hwnd) != BROWSER_WINDOW_CLASS or user32.GetWindow(hwnd, GW_OWNER):
            return False
        image = process_image_path(window_pid(hwnd))
        return bool(image and _same_file(image, self._target))


class MinimizeGuard:
    """Decides what happens when a Mullvad window is minimized or restored.

    Runs on the hook thread so the window is hidden before the UI thread even
    hears about it. A minimized Mullvad window becomes "locked": in "close"
    mode it stays minimized with its taskbar button; in "cover" mode it is
    hidden at once. In both modes, if a locked window is restored (by the
    user, by Mullvad itself, or by another program) it is hidden again and
    EVENT_RESTORE_ATTEMPT asks the UI for the PIN.
    """

    def __init__(self, is_browser: Callable[[int], bool], hide: Callable[[int], None],
                 post: Callable[[tuple[str, object]], None], mode: str) -> None:
        self._is_browser = is_browser
        self._hide = hide
        self._post = post
        self._lock = threading.Lock()
        self._pending: set[int] = set()
        self.mode = mode
        self.enabled = True

    def on_minimize_start(self, hwnd: int) -> None:
        if not self.enabled or not self._is_browser(hwnd):
            return
        with self._lock:
            self._pending.add(hwnd)
        if self.mode == "cover":
            self._hide(hwnd)
            self._post((EVENT_HIDDEN_ON_MINIMIZE, hwnd))

    def on_minimize_end(self, hwnd: int) -> None:
        with self._lock:
            if hwnd not in self._pending:
                return
            self._pending.discard(hwnd)
        self._hide(hwnd)
        self._post((EVENT_RESTORE_ATTEMPT, hwnd))

    def release(self, hwnds: list[int]) -> None:
        """Unlock these windows (call right before showing them after a PIN)."""
        with self._lock:
            self._pending.difference_update(hwnds)

    def pending(self) -> set[int]:
        with self._lock:
            return set(self._pending)


class EventThread(threading.Thread):
    """Owns a Win32 message loop on its own thread.

    Reports hotkey presses, hosts the minimize/restore WinEvent hook (whose
    out-of-context callbacks are delivered on this thread while it pumps
    messages) and waits on the "launcher started again" event.
    """

    def __init__(self, events: "queue.Queue[tuple[str, object]]",
                 hotkey: tuple[int, int] | None,
                 minimize_guard: MinimizeGuard | None = None,
                 activate_event: int | None = None) -> None:
        super().__init__(name="win32-events", daemon=True)
        self._events = events
        self._hotkey = hotkey
        self._guard = minimize_guard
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
        if self._guard is None or not hwnd or id_object != OBJID_WINDOW or id_child != CHILDID_SELF:
            return
        try:
            if event == EVENT_SYSTEM_MINIMIZESTART:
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
        hook = None
        try:
            self._register_hotkey()
            if self._guard is not None:
                hook = user32.SetWinEventHook(
                    EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZEEND, None, self._proc,
                    0, 0, WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS)
                if not hook:
                    self._events.put((EVENT_THREAD_ERROR, "SetWinEventHook failed"))
            self._ready.set()
            self._loop(msg)
        except Exception as exc:
            self._events.put((EVENT_THREAD_ERROR, repr(exc)))
        finally:
            self._ready.set()
            if hook:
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
