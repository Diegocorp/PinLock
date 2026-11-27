"""Finding apps to protect: shortcuts, the Start menu, running programs.

No COM and no extra dependencies: .lnk files are read with a small parser
for the documented Shell Link format (MS-SHLLINK).
"""

from __future__ import annotations

import ctypes
import os
import re
import struct
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from . import config as cfgmod
from . import watcher

# --- .lnk shortcuts ----------------------------------------------------------

_LNK_HEADER_SIZE = 0x4C
_HAS_ID_LIST = 0x01
_HAS_LINK_INFO = 0x02
_HAS_NAME = 0x04
_HAS_RELATIVE_PATH = 0x08
_HAS_WORKING_DIR = 0x10
_HAS_ARGUMENTS = 0x20
_HAS_ICON = 0x40
_IS_UNICODE = 0x80
_HAS_EXP_STRING = 0x200
_ENV_BLOCK_SIGNATURE = 0xA0000001
_MAX_LNK_BYTES = 1 << 20


@dataclass(frozen=True)
class Shortcut:
    target: str
    arguments: str = ""
    working_dir: str = ""


def _cstr(data: bytes, offset: int, *, wide: bool) -> str:
    if wide:
        end = offset
        while end + 1 < len(data) and data[end:end + 2] != b"\0\0":
            end += 2
        return data[offset:end].decode("utf-16-le", "replace")
    end = data.find(b"\0", offset)
    return data[offset:end if end >= 0 else len(data)].decode("mbcs", "replace")


def parse_lnk(path: str | os.PathLike[str]) -> Shortcut | None:
    """Target, arguments and working folder of a .lnk file, or None if it is
    not a shortcut to a file (e.g. to a Store app or a shell folder)."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(_MAX_LNK_BYTES)
        return _parse_lnk_bytes(data, Path(path).parent)
    except (OSError, struct.error, IndexError, ValueError):
        return None


def _parse_lnk_bytes(data: bytes, base_dir: Path) -> Shortcut | None:
    if len(data) < _LNK_HEADER_SIZE or struct.unpack_from("<I", data, 0)[0] != _LNK_HEADER_SIZE:
        return None
    flags = struct.unpack_from("<I", data, 20)[0]
    pos = _LNK_HEADER_SIZE
    if flags & _HAS_ID_LIST:
        pos += 2 + struct.unpack_from("<H", data, pos)[0]

    local_path = ""
    if flags & _HAS_LINK_INFO:
        info = pos
        info_size, header_size, info_flags, _vol, base_off, _net, suffix_off = \
            struct.unpack_from("<7I", data, info)
        if info_flags & 1:  # VolumeIDAndLocalBasePath
            if header_size >= 0x24:
                base_u, suffix_u = struct.unpack_from("<2I", data, info + 28)
                local_path = (_cstr(data, info + base_u, wide=True)
                              + _cstr(data, info + suffix_u, wide=True))
            else:
                local_path = (_cstr(data, info + base_off, wide=False)
                              + _cstr(data, info + suffix_off, wide=False))
        pos += info_size

    wide = bool(flags & _IS_UNICODE)
    strings: dict[int, str] = {}
    for flag in (_HAS_NAME, _HAS_RELATIVE_PATH, _HAS_WORKING_DIR, _HAS_ARGUMENTS, _HAS_ICON):
        if flags & flag:
            count = struct.unpack_from("<H", data, pos)[0]
            pos += 2
            size = count * 2 if wide else count
            raw = data[pos:pos + size]
            strings[flag] = raw.decode("utf-16-le" if wide else "mbcs", "replace")
            pos += size

    expanded = ""
    if flags & _HAS_EXP_STRING:
        while pos + 8 <= len(data):
            size, sig = struct.unpack_from("<2I", data, pos)
            if size < 8:
                break
            if sig == _ENV_BLOCK_SIGNATURE and size >= 0x314:
                expanded = os.path.expandvars(_cstr(data, pos + 8 + 260, wide=True))
                break
            pos += size

    target = expanded or local_path
    if not target and strings.get(_HAS_RELATIVE_PATH):
        target = str((base_dir / strings[_HAS_RELATIVE_PATH]).resolve())
    if not target:
        return None
    return Shortcut(target=target, arguments=strings.get(_HAS_ARGUMENTS, ""),
                    working_dir=os.path.expandvars(strings.get(_HAS_WORKING_DIR, "")))


# --- Apps that update into versioned folders (Squirrel: Discord, Slack, ...) ---

_PROCESS_START = re.compile(r'--processStart\s+(?:"([^"]+)"|(\S+))', re.IGNORECASE)


def squirrel_exe(shortcut: Shortcut) -> str | None:
    """For apps that update themselves into app-<version> folders (Discord,
    Slack, ...), the real program in the newest folder. Their shortcuts start
    a small stub (Update.exe --processStart App.exe, or a stub App.exe next to
    the app-* folders) whose own windows never appear."""
    target = Path(shortcut.target)
    name = target.name
    if name.lower() == "update.exe":
        m = _PROCESS_START.search(shortcut.arguments)
        if not m:
            return None
        name = m.group(1) or m.group(2)
    elif cfgmod.VERSIONED_DIR.match(target.parent.name):
        return None  # already the real program
    return cfgmod.newest_versioned(target.parent, name)


def real_exe(path: str) -> str:
    """*path*, or the real program if *path* is such a stub."""
    return squirrel_exe(Shortcut(target=path)) or path


# --- Candidates for the picker -------------------------------------------------

@dataclass(frozen=True)
class Candidate:
    name: str
    exe_path: str
    launch: str = ""  # shortcut to start it with, if any


def from_path(path: str) -> Candidate | None:
    """A candidate from a chosen .exe or .lnk file."""
    if path.lower().endswith(".lnk"):
        sc = parse_lnk(path)
        if sc is None:
            return None
        exe = squirrel_exe(sc) or sc.target
        if not exe.lower().endswith(".exe"):
            return None
        return Candidate(name=Path(path).stem, exe_path=exe, launch=path)
    if path.lower().endswith(".exe"):
        exe = real_exe(path)
        return Candidate(name=describe_exe(exe), exe_path=exe,
                         launch=path if exe != path else "")
    return None


def _start_menu_dirs() -> list[Path]:
    dirs = []
    for env in ("APPDATA", "ProgramData"):
        base = os.environ.get(env)
        if base:
            dirs.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return dirs


_SKIP_NAMES = re.compile(r"uninstall|readme|help|documentation|release notes|website", re.I)


def start_menu_apps() -> list[Candidate]:
    """Apps with a Start menu shortcut, sorted by name, one per program."""
    by_exe: dict[str, Candidate] = {}
    for root in _start_menu_dirs():
        for lnk in root.rglob("*.lnk"):
            if _SKIP_NAMES.search(lnk.stem):
                continue
            try:
                cand = from_path(str(lnk))
            except Exception:  # one odd shortcut must not break the whole list
                continue
            if cand is None or not os.path.isfile(cand.exe_path):
                continue
            if cfgmod.check_app_path(cand.exe_path):
                continue
            key = os.path.normcase(cand.exe_path)
            if key not in by_exe or len(cand.name) < len(by_exe[key].name):
                by_exe[key] = cand
    return sorted(by_exe.values(), key=lambda c: c.name.lower())


user32 = watcher.user32
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int


def _window_title(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def running_apps() -> list[Candidate]:
    """Programs that have a window open right now, one per program."""
    own_pid = os.getpid()
    by_exe: dict[str, Candidate] = {}

    @watcher.WNDENUMPROC
    def callback(hwnd: int, _lparam: int) -> bool:
        if (user32.IsWindowVisible(hwnd) and watcher.is_main_window(hwnd)
                and _window_title(hwnd) and watcher._has_area(hwnd)):
            pid = watcher.window_pid(hwnd)
            if pid != own_pid:
                image = watcher.process_image_path(pid)
                if image and image.lower().endswith(".exe") and not cfgmod.check_app_path(image):
                    by_exe.setdefault(os.path.normcase(image), Candidate(
                        name=describe_exe(image), exe_path=image))
        return True

    user32.EnumWindows(callback, 0)
    return sorted(by_exe.values(), key=lambda c: c.name.lower())


# --- Friendly names (version resource) ------------------------------------------

_version = ctypes.WinDLL("version")
_version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
_version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
_version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                         ctypes.c_void_p]
_version.GetFileVersionInfoW.restype = wintypes.BOOL
_version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR,
                                    ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
_version.VerQueryValueW.restype = wintypes.BOOL


def describe_exe(path: str) -> str:
    """The program's description (e.g. "Discord"), or its file name."""
    fallback = Path(path).stem
    try:
        size = _version.GetFileVersionInfoSizeW(path, None)
        if not size:
            return fallback
        buf = ctypes.create_string_buffer(size)
        if not _version.GetFileVersionInfoW(path, 0, size, buf):
            return fallback
        ptr, length = ctypes.c_void_p(), wintypes.UINT()
        langs = [(0x0409, 0x04B0), (0x0409, 0x04E4)]
        if _version.VerQueryValueW(buf, "\\VarFileInfo\\Translation", ctypes.byref(ptr),
                                   ctypes.byref(length)) and length.value >= 4:
            lang, cp = struct.unpack("<2H", ctypes.string_at(ptr.value, 4))
            langs.insert(0, (lang, cp))
        for lang, cp in langs:
            key = f"\\StringFileInfo\\{lang:04x}{cp:04x}\\FileDescription"
            if _version.VerQueryValueW(buf, key, ctypes.byref(ptr), ctypes.byref(length)) \
                    and length.value > 1:
                text = ctypes.wstring_at(ptr.value, length.value).rstrip("\0").strip()
                if text:
                    return text[:cfgmod.MAX_APP_NAME_LEN]
    except OSError:
        pass
    return fallback


# --- Warnings -----------------------------------------------------------------------

_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                       ctypes.POINTER(wintypes.HANDLE)]
_advapi32.OpenProcessToken.restype = wintypes.BOOL
_advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
_advapi32.GetTokenInformation.restype = wintypes.BOOL
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20


def _process_elevated(pid: int | None) -> bool | None:
    """True/False for an elevated process (None if it cannot be told).
    With pid=None: PinLock's own process."""
    kernel32 = watcher.kernel32
    if pid is None:
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        handle, close = kernel32.GetCurrentProcess(), False
    else:
        handle = kernel32.OpenProcess(watcher.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        close = True
        if not handle:
            return None
    try:
        token = wintypes.HANDLE()
        if not _advapi32.OpenProcessToken(handle, _TOKEN_QUERY, ctypes.byref(token)):
            # A normal process may not even query an elevated one's token.
            return True if pid is not None and ctypes.get_last_error() == 5 else None
        try:
            value, size = wintypes.DWORD(), wintypes.DWORD()
            if not _advapi32.GetTokenInformation(token, _TOKEN_ELEVATION, ctypes.byref(value),
                                                 ctypes.sizeof(value), ctypes.byref(size)):
                return None
            return bool(value.value)
        finally:
            kernel32.CloseHandle(token)
    finally:
        if close:
            kernel32.CloseHandle(handle)


_IMAGE_SUBSYSTEM_WINDOWS_CUI = 3


def is_console_program(path: str) -> bool:
    """True for console (text-mode) programs, whose windows belong to the
    terminal (conhost / Windows Terminal), not to the program."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
        if head[:2] != b"MZ":
            return False
        pe = struct.unpack_from("<I", head, 0x3C)[0]
        if head[pe:pe + 4] != b"PE\0\0":
            return False
        return struct.unpack_from("<H", head, pe + 24 + 68)[0] == _IMAGE_SUBSYSTEM_WINDOWS_CUI
    except (OSError, struct.error):
        return False


def app_warnings(exe_path: str) -> list[str]:
    """Reasons PinLock may not be able to protect this app well."""
    notes: list[str] = []
    norm = os.path.normcase(exe_path)
    windir = os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows")) + os.sep
    if norm.startswith(windir):
        notes.append("This is a Windows tool. Many of them open their windows through other "
                     "Windows programs, so locking may not work.")
    if is_console_program(exe_path):
        notes.append("This is a console program. Its window belongs to the terminal, so "
                     "PinLock cannot hide or close it; protect the terminal app instead.")
    if "\\windowsapps\\" in norm:
        notes.append("This is a Microsoft Store app. Its windows belong to a shared Windows "
                     "process, so PinLock may not be able to hide or close them.")
    if os.path.basename(norm) == "update.exe":
        notes.append("This looks like an updater, not the app itself. Open the app and pick "
                     "it from \"Running apps\" instead.")
    try:
        pids = watcher.find_app_pids(exe_path)
    except OSError:
        pids = set()
    if pids and _process_elevated(None) is False and any(_process_elevated(p) for p in pids):
        notes.append("This app is running as administrator. Windows does not let PinLock "
                     "hide or close it unless PinLock also runs as administrator.")
    return notes
