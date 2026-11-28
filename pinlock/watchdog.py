"""The watchdogs: two more PinLock processes that keep the guard running.

The guard (the PinLock with the tray icon) keeps two watchdogs running, and
each watchdog keeps an eye on the guard. Each of them writes a heartbeat to
shared memory several times a second, so a process that is not running any
more - ended in Task Manager, crashed - or that is frozen - suspended in
Resource Monitor or a debugger - is noticed within about a second and a half.

- Guard ended or frozen: each watchdog at once hides every window of the
  protected apps (unlocked ones and minimized ones included), keeps hiding
  any that appear, records them so the PIN brings them back, ends a frozen
  guard and starts the guard again - and keeps doing so until the new guard
  is running and has watchdogs of its own.
- A watchdog ended or frozen: the guard ends it if needed and starts a new one.

Everything is started with Explorer as its parent, so none of them is
another's child: "End process tree" on one does not take the others with it.
Ending (or freezing) all three at the same moment still stops PinLock - it
is a deterrent, see the README.
"""

from __future__ import annotations

import ctypes
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from ctypes import wintypes
from pathlib import Path
from typing import Callable

from . import config as cfgmod
from . import watcher

WATCHDOG_FLAG = "--watchdog"  # --watchdog <guard pid> <restarts> <slot>
RESTARTED_FLAG = "--restarted"  # --restarted <n>: the guard was started again by a watchdog
# PINLOCK_INSTANCE (tests only) gives a separate set of names, so a test
# PinLock does not collide with the one really running.
_INSTANCE = "".join(c for c in os.environ.get("PINLOCK_INSTANCE", "") if c.isalnum())[:32]


def object_name(name: str) -> str:
    """Name of a PinLock kernel object (mutex, event, shared memory)."""
    return f"Local\\PinLock.{name}" + (f".{_INSTANCE}" if _INSTANCE else "")


GUARD_MUTEX = object_name("SingleInstance")  # also the installer's AppMutex
GUARD_BEAT = object_name("Beat.Guard")
SLOTS = (1, 2)  # two watchdogs: ending one and then the guard is not enough


def slot_mutex(slot: int) -> str:
    return object_name(f"Watchdog.{slot}")


def slot_beat(slot: int) -> str:
    return object_name(f"Beat.Watchdog.{slot}")


def quit_event_name(guard_pid: int) -> str:
    return object_name(f"Quit.{guard_pid}")


BEAT_S = 0.1  # how often each process writes its heartbeat
STALE_S = 1.5  # no heartbeat for this long: frozen (hung)
LATE_S = 0.3  # a heartbeat this late: check whether the process is suspended
OBSERVER_GAP_S = 0.75  # the one watching was itself paused (sleep, hibernate): don't judge
DOWN_POLL_S = 0.05  # guard down: hide protected windows at least this often
QUICK_RESTARTS = 3  # restarts in a row (each guard ending within STABLE_S) without a pause
STABLE_S = 60.0
BACKOFF_S = 30.0  # after that: pause between restarts, apps kept hidden meanwhile
RESPAWN_AFTER_S = 10.0  # guard side: a watchdog that was started gets this long to come up

SYNCHRONIZE = 0x00100000
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_CREATE_PROCESS = 0x0080
INFINITE = 0xFFFFFFFF
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x102
ERROR_ALREADY_EXISTS = 183
SM_SHUTTINGDOWN = 0x2000
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
PROC_THREAD_ATTRIBUTE_PARENT_PROCESS = 0x00020000
PAGE_READWRITE = 0x04
FILE_MAP_ALL_ACCESS = 0xF001F
TH32CS_SNAPTHREAD = 0x00000004
THREAD_SUSPEND_RESUME = 0x0002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_u32 = ctypes.WinDLL("user32", use_last_error=True)


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
                ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
                ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
                ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


_k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_k32.CreateMutexW.restype = wintypes.HANDLE
_k32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_k32.OpenMutexW.restype = wintypes.HANDLE
_k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_k32.CreateEventW.restype = wintypes.HANDLE
_k32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_k32.OpenEventW.restype = wintypes.HANDLE
_k32.SetEvent.argtypes = [wintypes.HANDLE]
_k32.SetEvent.restype = wintypes.BOOL
_k32.ResetEvent.argtypes = [wintypes.HANDLE]
_k32.ResetEvent.restype = wintypes.BOOL
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_k32.TerminateProcess.restype = wintypes.BOOL
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.WaitForSingleObject.restype = wintypes.DWORD
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.restype = wintypes.BOOL
_k32.GetTickCount64.argtypes = []
_k32.GetTickCount64.restype = ctypes.c_uint64
_k32.CreateFileMappingW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR]
_k32.CreateFileMappingW.restype = wintypes.HANDLE
_k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                               wintypes.DWORD, ctypes.c_size_t]
_k32.MapViewOfFile.restype = ctypes.c_void_p
_k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
_k32.UnmapViewOfFile.restype = wintypes.BOOL
_k32.InitializeProcThreadAttributeList.argtypes = [
    ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
_k32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
_k32.UpdateProcThreadAttribute.argtypes = [
    ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
    ctypes.c_void_p, ctypes.c_void_p]
_k32.UpdateProcThreadAttribute.restype = wintypes.BOOL
_k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
_k32.DeleteProcThreadAttributeList.restype = None
_k32.CreateProcessW.argtypes = [
    wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
    wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p,
    ctypes.POINTER(PROCESS_INFORMATION)]
_k32.CreateProcessW.restype = wintypes.BOOL


class THREADENTRY32(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ThreadID", wintypes.DWORD), ("th32OwnerProcessID", wintypes.DWORD),
                ("tpBasePri", wintypes.LONG), ("tpDeltaPri", wintypes.LONG),
                ("dwFlags", wintypes.DWORD)]


_k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)]
_k32.Thread32First.restype = wintypes.BOOL
_k32.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)]
_k32.Thread32Next.restype = wintypes.BOOL
_k32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.OpenThread.restype = wintypes.HANDLE
_k32.SuspendThread.argtypes = [wintypes.HANDLE]
_k32.SuspendThread.restype = wintypes.DWORD
_k32.ResumeThread.argtypes = [wintypes.HANDLE]
_k32.ResumeThread.restype = wintypes.DWORD
_u32.GetShellWindow.argtypes = []
_u32.GetShellWindow.restype = wintypes.HWND
_u32.GetSystemMetrics.argtypes = [ctypes.c_int]
_u32.GetSystemMetrics.restype = ctypes.c_int


def _log(text: str) -> None:
    """Append to error.log (the same file the guard uses)."""
    log = cfgmod.config_dir() / "error.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')}\n{text}\n")
    except OSError:
        pass


# --- small OS helpers (replaced in tests) ---------------------------------------

def mutex_exists(name: str) -> bool:
    handle = _k32.OpenMutexW(SYNCHRONIZE, False, name)
    if handle:
        _k32.CloseHandle(handle)
        return True
    return False


def shutting_down() -> bool:
    """Windows is signing out or shutting down: nothing to restart."""
    return bool(_u32.GetSystemMetrics(SM_SHUTTINGDOWN))


def _signaled(handle: int) -> bool:
    return _k32.WaitForSingleObject(handle, 0) == WAIT_OBJECT_0


def _wait_ms(handle: int, ms: int) -> bool:
    """Wait up to *ms* for *handle*; True if it was signaled (process ended)."""
    return _k32.WaitForSingleObject(handle, ms) != WAIT_TIMEOUT


def _claim(name: str) -> int | None:
    """A mutex of our own, or None if another process already has it."""
    mutex = _k32.CreateMutexW(None, False, name)
    if mutex and ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        _k32.CloseHandle(mutex)
        return None
    return mutex or None


def _open_guard(guard_pid: int) -> tuple[int | None, int | None]:
    """Handles to the guard process and its quit event (None if missing)."""
    return (_k32.OpenProcess(SYNCHRONIZE | PROCESS_TERMINATE, False, guard_pid) or None,
            _k32.OpenEventW(SYNCHRONIZE, False, quit_event_name(guard_pid)) or None)


def _terminate_handle(handle: int) -> None:
    _k32.TerminateProcess(handle, 1)


def _close(handle: int | None) -> None:
    if handle:
        _k32.CloseHandle(handle)


def _same_program(pid: int) -> bool:
    """Is *pid* a PinLock (the same program file as this process)?"""
    mine = watcher.process_image_path(os.getpid())
    theirs = watcher.process_image_path(pid)
    return bool(mine and theirs and os.path.normcase(mine) == os.path.normcase(theirs))


def terminate_pid(pid: int) -> bool:
    """End a frozen PinLock process (never anything else)."""
    if not pid or pid == os.getpid() or not _same_program(pid):
        return False
    handle = _k32.OpenProcess(PROCESS_TERMINATE, False, pid)
    if not handle:
        return False
    try:
        return bool(_k32.TerminateProcess(handle, 1))
    finally:
        _k32.CloseHandle(handle)


def process_suspended(pid: int) -> bool:
    """Has someone suspended every thread of *pid* (Resource Monitor's
    "Suspend process", a debugger)? Each thread's suspend count is read by
    suspending and at once resuming it."""
    if not pid or pid == os.getpid():
        return False  # (suspending our own thread would never return)
    snap = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return False
    threads = []
    try:
        entry = THREADENTRY32()
        entry.dwSize = ctypes.sizeof(entry)
        ok = _k32.Thread32First(snap, ctypes.byref(entry))
        while ok:
            if entry.th32OwnerProcessID == pid:
                threads.append(entry.th32ThreadID)
            ok = _k32.Thread32Next(snap, ctypes.byref(entry))
    finally:
        _k32.CloseHandle(snap)
    if not threads:
        return False
    for tid in threads:
        handle = _k32.OpenThread(THREAD_SUSPEND_RESUME, False, tid)
        if not handle:
            return False  # cannot tell: leave it to the heartbeat timeout
        try:
            previous = _k32.SuspendThread(handle)
            if previous != 0xFFFFFFFF:
                _k32.ResumeThread(handle)
        finally:
            _k32.CloseHandle(handle)
        if previous == 0 or previous == 0xFFFFFFFF:
            return False  # this thread was running
    return True


def frozen(pulse: "Pulse", pid: int, suspended: Callable[[int], bool]) -> bool:
    """Is the process behind this heartbeat frozen: silent for STALE_S, or
    late and suspended?"""
    return pulse.stopped() or (pulse.late() and bool(pid) and suspended(pid))


# --- heartbeats ---------------------------------------------------------------------

class Beat:
    """A heartbeat cell in named shared memory: the writer's pid and the
    time (GetTickCount64) of its last beat. Opening it creates it if needed."""

    SIZE = 16

    def __init__(self, name: str) -> None:
        self._handle = _k32.CreateFileMappingW(INVALID_HANDLE_VALUE, None, PAGE_READWRITE,
                                               0, self.SIZE, name)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self._view = _k32.MapViewOfFile(self._handle, FILE_MAP_ALL_ACCESS, 0, 0, self.SIZE)
        if not self._view:
            _k32.CloseHandle(self._handle)
            raise ctypes.WinError(ctypes.get_last_error())
        self._tick = ctypes.c_uint64.from_address(self._view)
        self._pid = ctypes.c_uint32.from_address(self._view + 8)

    def write(self, pid: int) -> None:
        self._pid.value = pid
        self._tick.value = _k32.GetTickCount64()

    def read(self) -> tuple[int, int]:
        return self._pid.value, self._tick.value

    def close(self) -> None:
        if self._view:
            _k32.UnmapViewOfFile(self._view)
            self._view = None
        _close(self._handle)
        self._handle = None


class Pulse:
    """Watches a heartbeat from the observer's own clock: is it still going?

    A beat counts as stopped only when it has not changed for STALE_S while
    the observer itself kept running; if the observer was paused (the PC
    slept), the time does not count."""

    def __init__(self) -> None:
        self._value: object = None
        self._changed: float | None = None
        self._seen_change = False
        self._last_look: float | None = None

    def see(self, value: object, now: float) -> None:
        if self._last_look is not None and now - self._last_look > OBSERVER_GAP_S:
            self._changed = now  # we were paused ourselves
        self._last_look = now
        if value != self._value:
            if self._value is not None:
                self._seen_change = True
            self._value = value
            self._changed = now
        elif self._changed is None:
            self._changed = now

    def _silent(self) -> float:
        if self._last_look is None or self._changed is None:
            return 0.0
        return self._last_look - self._changed

    def stopped(self) -> bool:
        return self._silent() > STALE_S

    def late(self) -> bool:
        return self._silent() > LATE_S

    def alive(self) -> bool:
        """Changed at least once while watched, and recently."""
        return self._seen_change and not self.stopped()


# --- starting PinLock processes -------------------------------------------------

def self_command(args: list[str]) -> tuple[list[str], str | None]:
    """Command line that starts this PinLock again, and its working folder."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *args], None
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    return ([str(pythonw if pythonw.is_file() else exe), "-m", "pinlock", *args],
            str(Path(__file__).resolve().parent.parent))


def _shell_pid() -> int:
    pid = wintypes.DWORD(0)
    hwnd = _u32.GetShellWindow()
    if hwnd:
        watcher.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _env_block() -> ctypes.Array:
    env = dict(os.environ)
    # A PyInstaller exe started from inside another one would otherwise reuse
    # that one's unpacked files, which disappear when it ends.
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    text = "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper()))
    return ctypes.create_unicode_buffer(text + "\0")


def _create_process(argv: list[str], cwd: str | None, parent_pid: int, flags: int) -> int:
    """Start a process; returns a handle to it (the caller closes it)."""
    cmdline = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
    env = _env_block()
    si = STARTUPINFOEXW()
    si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW if parent_pid else STARTUPINFOW)
    parent = None
    attrs = None
    pi = PROCESS_INFORMATION()
    try:
        if parent_pid:
            parent = _k32.OpenProcess(PROCESS_CREATE_PROCESS, False, parent_pid)
            if not parent:
                raise ctypes.WinError(ctypes.get_last_error())
            size = ctypes.c_size_t(0)
            _k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
            attrs = ctypes.create_string_buffer(size.value)
            if not _k32.InitializeProcThreadAttributeList(attrs, 1, 0, ctypes.byref(size)):
                attrs = None
                raise ctypes.WinError(ctypes.get_last_error())
            handle = wintypes.HANDLE(parent)
            if not _k32.UpdateProcThreadAttribute(
                    attrs, 0, PROC_THREAD_ATTRIBUTE_PARENT_PROCESS, ctypes.byref(handle),
                    ctypes.sizeof(handle), None, None):
                raise ctypes.WinError(ctypes.get_last_error())
            si.lpAttributeList = ctypes.cast(attrs, ctypes.c_void_p)
            flags |= EXTENDED_STARTUPINFO_PRESENT
        if not _k32.CreateProcessW(None, cmdline, None, None, False,
                                   flags | CREATE_UNICODE_ENVIRONMENT, env, cwd,
                                   ctypes.byref(si), ctypes.byref(pi)):
            raise ctypes.WinError(ctypes.get_last_error())
        _k32.CloseHandle(pi.hThread)
        return pi.hProcess
    finally:
        if attrs is not None:
            _k32.DeleteProcThreadAttributeList(attrs)
        if parent:
            _k32.CloseHandle(parent)


class Started:
    """A PinLock process we started: is it still running?"""

    def __init__(self, handle: int) -> None:
        self._handle = handle

    def running(self) -> bool:
        if not self._handle:
            return False
        if _signaled(self._handle):
            self.close()
            return False
        return True

    def close(self) -> None:
        _close(self._handle)
        self._handle = None


def start(args: list[str]) -> Started | None:
    """Start PinLock with *args* as an independent process: child of
    Explorer if possible, outside any job, so ending this process (or its
    process tree) does not end the new one."""
    argv, cwd = self_command(args)
    for parent_pid, flags in [(_shell_pid(), 0), (0, CREATE_BREAKAWAY_FROM_JOB), (0, 0)]:
        try:
            return Started(_create_process(argv, cwd, parent_pid, flags))
        except OSError:
            continue
    _log("Could not start: " + subprocess.list2cmdline(argv) + "\n" + traceback.format_exc())
    return None


def spawn(args: list[str]) -> bool:
    """Start PinLock with *args*; True if it was started."""
    started = start(args)
    if started is None:
        return False
    started.close()
    return True


def watchdog_main(args: list[str]) -> int:
    """`PinLock.exe --watchdog <guard pid> <restarts> [<slot>]` (args without
    the flag). Started before the user interface is even loaded."""
    try:
        pid, restarts = int(args[0]), int(args[1])
        slot = int(args[2]) if len(args) > 2 else SLOTS[0]
    except (IndexError, ValueError):
        return 2
    if slot not in SLOTS:
        return 2
    try:
        return run_watchdog(pid, restarts, slot)
    except Exception:
        _log(traceback.format_exc())
        return 1


# --- guard side -------------------------------------------------------------------

class GuardLink:
    """Runs in the guard: beats its heartbeat, keeps both watchdogs running
    (ending frozen ones) and tells them when the guard quits on purpose."""

    def __init__(self, restarts: int = 0, *,
                 spawn: Callable[[list[str]], bool] | None = None,
                 exists: Callable[[str], bool] | None = None,
                 terminate: Callable[[int], bool] | None = None,
                 beat: Callable[[str], Beat] | None = None,
                 suspended: Callable[[int], bool] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.pid = os.getpid()
        self.restarts = restarts
        g = globals()
        self._spawn = spawn or (lambda args: g["spawn"](args))
        self._exists = exists or (lambda name: g["mutex_exists"](name))
        self._terminate = terminate or (lambda pid: g["terminate_pid"](pid))
        self._suspended = suspended or (lambda pid: g["process_suspended"](pid))
        self._clock = clock
        make_beat = beat or Beat
        self.beat = make_beat(GUARD_BEAT)
        self._slots = {s: {"beat": make_beat(slot_beat(s)), "pulse": Pulse(), "spawned": None}
                       for s in SLOTS}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        try:
            cfgmod.clear_quit_flag()  # (from an earlier Quit)
        except OSError:
            _log(traceback.format_exc())
        # Created before any watchdog exists; they open it to learn of a Quit.
        self._quit_event = _k32.CreateEventW(None, True, False, quit_event_name(self.pid))
        if self._quit_event:
            _k32.ResetEvent(self._quit_event)

    def start(self) -> None:
        """Begin beating and watching (call once the guard is guarding)."""
        self.beat.write(self.pid)
        self._thread = threading.Thread(target=self._run, name="watchdog-link", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(BEAT_S):
            try:
                self.tick()
            except Exception:
                _log(traceback.format_exc())

    def tick(self) -> None:
        self.beat.write(self.pid)
        if not self._quit_event or self._stop.is_set():
            return
        now = self._clock()
        for slot, st in self._slots.items():
            if self._exists(slot_mutex(slot)):
                st["spawned"] = None
                pid, tick = st["beat"].read()
                st["pulse"].see((pid, tick), now)
                if frozen(st["pulse"], pid, self._suspended):
                    _log(f"Watchdog {slot} (process {pid}) stopped responding; ending it.")
                    self._terminate(pid)
                    st["pulse"] = Pulse()
                continue
            st["pulse"] = Pulse()
            if st["spawned"] is not None and now - st["spawned"] < RESPAWN_AFTER_S:
                continue  # it is probably still starting
            st["spawned"] = now
            self._spawn([WATCHDOG_FLAG, str(self.pid), str(self.restarts), str(slot)])

    def release(self) -> None:
        """PIN-confirmed Quit: the watchdogs let PinLock end."""
        self._stop.set()
        try:
            cfgmod.write_quit_flag(self.pid)  # for a watchdog that is still starting
        except OSError:
            _log(traceback.format_exc())
        if self._quit_event:
            _k32.SetEvent(self._quit_event)


# --- watchdog side ----------------------------------------------------------------

def _load_registry() -> watcher.AppRegistry:
    registry = watcher.AppRegistry()
    try:
        cfg = cfgmod.load()
    except cfgmod.ConfigError:
        cfg = None
    registry.set_apps([a.exe_path for a in cfg.apps] if cfg else [])  # all locked
    return registry


def hide_protected(registry: watcher.AppRegistry, recorded: set[int] | None = None,
                   extra: list[int] = ()) -> list[int]:
    """Hide every visible window of every protected app, and add them (and
    *extra*, already hidden) to hidden_windows.json so the next guard shows
    them again after the PIN. *recorded* remembers what was written."""
    hidden: list[int] = []
    try:
        for pids in registry.running().values():
            hidden += watcher.hide_windows(watcher.app_windows(pids))
    except OSError:
        _log(traceback.format_exc())
    recorded = set() if recorded is None else recorded
    new = [h for h in [*extra, *hidden] if h not in recorded]
    if new:
        known = cfgmod.load_hidden_windows()
        try:
            cfgmod.save_hidden_windows(known + [h for h in dict.fromkeys(new) if h not in known])
            recorded.update(new)
        except OSError:
            _log(traceback.format_exc())
    return hidden


class Hider:
    """While no guard is running: hides protected windows the moment they
    appear (the guard's own window hook), and checks for any it missed."""

    def __init__(self) -> None:
        self.registry = _load_registry()
        self._events: queue.Queue[tuple[str, object]] = queue.Queue()
        self._recorded: set[int] = set()
        self._thread = watcher.EventThread(
            self._events, None, None, None,
            watcher.ShowGuard(self.registry, hide=watcher.hide_window_async,
                              post=self._events.put))
        self._thread.start_and_wait()
        self.active = True

    def set_active(self, active: bool) -> None:
        """Stop hiding while a new guard is guarding (it takes over the windows)."""
        if active != self.active:
            self.active = active
            for key in self.registry.keys():
                self.registry.set_locked(key, active)

    def poll(self) -> None:
        shown = []
        while True:
            try:
                kind, payload = self._events.get_nowait()
            except queue.Empty:
                break
            if kind == watcher.EVENT_APP_REVEALED:
                shown.append(payload[1])  # type: ignore[index]
        if self.active:
            hide_protected(self.registry, self._recorded, shown)

    def stop(self) -> None:
        self._thread.stop()


def run_watchdog(guard_pid: int, restarts: int, slot: int = 1, *,
                 hider: Callable[[], object] | None = None,
                 start_guard: Callable[[list[str]], object] | None = None,
                 exists: Callable[[str], bool] | None = None,
                 down: Callable[[], bool] | None = None,
                 beat: Callable[[str], Beat] | None = None,
                 suspended: Callable[[int], bool] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> int:
    """`PinLock.exe --watchdog <guard pid> <restarts> <slot>`. Returns when
    the guard quit on purpose, or once a restarted guard has taken over."""
    exists = exists or mutex_exists
    down = down or shutting_down
    make_beat = beat or Beat
    suspended = suspended or process_suspended
    mutex = _claim(slot_mutex(slot))
    if mutex is None:
        return 0  # this slot is already on duty
    guard, quit_event = _open_guard(guard_pid)
    try:
        if not guard or not quit_event:
            # The guard that started us is already gone (we took a few
            # seconds to start). Quit with the PIN, or ended?
            if cfgmod.read_quit_flag() == guard_pid or down():
                return 0
            guard_beat = make_beat(GUARD_BEAT)
            pid, _tick = guard_beat.read()
            if exists(GUARD_MUTEX) and pid not in (0, guard_pid):
                return 0  # another guard is running and keeps its own watchdogs
            _close(mutex)
            mutex = None
            return _take_over(guard_pid, restarts + 1, guard_beat, hider or Hider,
                              start_guard or start, exists, down, clock, sleep)
        mine, guard_beat = make_beat(slot_beat(slot)), make_beat(GUARD_BEAT)
        pulse = Pulse()
        started = clock()
        while True:
            mine.write(os.getpid())
            if _wait_ms(guard, int(BEAT_S * 1000)):
                break  # ended
            pulse.see(guard_beat.read(), clock())
            if frozen(pulse, guard_pid, suspended) and not _signaled(quit_event):
                _log(f"PinLock (process {guard_pid}) stopped responding; ending it.")
                _terminate_handle(guard)
                _wait_ms(guard, 2000)
                break
        if _signaled(quit_event) or down():
            return 0
        # From here on this process watches nothing: the next guard starts
        # watchdogs of its own in the slots.
        _close(mutex)
        mutex = None
        restarts = 1 if clock() - started >= STABLE_S else restarts + 1
        return _take_over(guard_pid, restarts, guard_beat, hider or Hider,
                          start_guard or start, exists, down, clock, sleep)
    finally:
        for handle in (guard, quit_event, mutex):
            _close(handle)


def _take_over(old_pid: int, restarts: int, guard_beat: Beat,
               make_hider: Callable[[], object], start_guard: Callable[[list[str]], object],
               exists: Callable[[str], bool], down: Callable[[], bool],
               clock: Callable[[], float], sleep: Callable[[float], None]) -> int:
    """No guard: keep the apps hidden and start one, until a new guard is
    running and has a watchdog. Never gives up while PinLock keeps being
    ended - it only pauses between restarts."""
    hider = make_hider()
    hider.poll()  # everything hidden at once
    args = [cfgmod.STARTUP_FLAG, RESTARTED_FLAG, str(restarts)]
    not_before = clock() + (BACKOFF_S if restarts > QUICK_RESTARTS else 0.0)
    launched = None
    attempts = 0
    pulse = Pulse()
    try:
        while True:
            if down():
                return 0
            now = clock()
            pid, tick = guard_beat.read()
            pulse.see((pid, tick), now)
            if pid not in (0, old_pid) and pulse.alive():
                hider.set_active(False)  # the new guard is guarding
                if any(exists(slot_mutex(s)) for s in SLOTS):
                    return 0
            else:
                hider.set_active(True)
                hider.poll()
                starting = launched is not None and launched.running()
                if not starting and not exists(GUARD_MUTEX) and now >= not_before:
                    if attempts:
                        _log("The restarted PinLock ended before it was ready; starting it again.")
                    launched = start_guard(args)
                    attempts += 1
                    if attempts >= QUICK_RESTARTS:
                        not_before = now + BACKOFF_S
            sleep(DOWN_POLL_S)
    finally:
        if launched is not None:
            launched.close()
        hider.stop()
