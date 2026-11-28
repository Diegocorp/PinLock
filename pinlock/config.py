"""Settings stored in %APPDATA%\\PinLock\\config.json.

Version 2 holds a list of protected apps. A version-1 file from Mullvad
Locker (%APPDATA%\\MullvadLocker) is converted on first start.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import sys
import tempfile
import winreg
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import crypto

APP_NAME = "PinLock"
LEGACY_APP_NAME = "MullvadLocker"  # the Mullvad-only predecessor
CONFIG_VERSION = 2
BROWSER_EXE = "mullvadbrowser.exe"
MAX_APPS = 32
MAX_APP_NAME_LEN = 80

# Parts of Windows itself: locking them would lock the desktop or do nothing.
_SYSTEM_EXES = frozenset({
    "explorer.exe", "applicationframehost.exe", "dwm.exe", "csrss.exe", "winlogon.exe",
    "lsass.exe", "services.exe", "svchost.exe", "sihost.exe", "ctfmon.exe", "conhost.exe",
    "searchhost.exe", "searchapp.exe", "startmenuexperiencehost.exe",
    "shellexperiencehost.exe", "textinputhost.exe", "runtimebroker.exe", "taskhostw.exe",
    "lockapp.exe", "logonui.exe", "fontdrvhost.exe", "smss.exe", "wininit.exe",
    "systemsettings.exe", "widgets.exe", "phoneexperiencehost.exe",
})

LOCK_ACTIONS = ("close", "cover")
PIN_KINDS = ("numeric", "password")
DEFAULT_IDLE_TIMEOUT_S = 5 * 60
MAX_IDLE_TIMEOUT_S = 24 * 60 * 60
MIN_IDLE_TIMEOUT_S = 30
DEFAULT_HOTKEY = "Ctrl+Alt+L"
DEFAULT_LOCK_ACTION = "close"

# RegisterHotKey modifier flags.
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008

_MODIFIERS = {
    "ctrl": MOD_CONTROL, "control": MOD_CONTROL,
    "alt": MOD_ALT, "shift": MOD_SHIFT, "win": MOD_WIN,
}
_MOD_ORDER = ((MOD_CONTROL, "Ctrl"), (MOD_ALT, "Alt"), (MOD_SHIFT, "Shift"), (MOD_WIN, "Win"))
_NAMED_KEYS = {
    "space": (0x20, "Space"), "pause": (0x13, "Pause"),
    "insert": (0x2D, "Insert"), "delete": (0x2E, "Delete"),
    "home": (0x24, "Home"), "end": (0x23, "End"),
    "pageup": (0x21, "PageUp"), "pagedown": (0x22, "PageDown"),
}


class ConfigError(Exception):
    """config.json exists but cannot be read or has invalid values."""

    def __init__(self, message: str, path: Path | None = None) -> None:
        super().__init__(message)
        self.path = path  # the file at fault, when it is not PinLock's own config


@dataclass
class AppSpec:
    """One protected app."""

    name: str
    exe_path: str  # the program whose windows are protected
    launch: str = ""  # optional .lnk/.exe used to start it ("" = exe_path)
    lock_action: str = DEFAULT_LOCK_ACTION


@dataclass
class Config:
    apps: list[AppSpec]
    pin: dict[str, Any]
    pin_kind: str = "numeric"
    idle_timeout_s: int = DEFAULT_IDLE_TIMEOUT_S  # 0 disables the idle lock
    hotkey: str = DEFAULT_HOTKEY
    failed_attempts: int = 0
    lockout_until: float = 0.0
    lock_on_windows_lock: bool = True  # lock every app when Windows locks (Win+L)
    # Not saved: set when this config was converted from Mullvad Locker.
    migrated_from: str | None = field(default=None, compare=False, repr=False)


def config_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / APP_NAME


def config_path() -> Path:
    return config_dir() / "config.json"


def legacy_config_dir() -> Path:
    return config_dir().parent / LEGACY_APP_NAME


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_app(app: Any, index: int) -> None:
    where = f"apps[{index}]"
    if not isinstance(app, AppSpec):
        raise ConfigError(f"{where} is not an app")
    if not isinstance(app.name, str) or not app.name.strip() or len(app.name) > MAX_APP_NAME_LEN:
        raise ConfigError(f"{where}.name must be 1-{MAX_APP_NAME_LEN} characters")
    if not isinstance(app.exe_path, str) or not app.exe_path.lower().endswith(".exe"):
        raise ConfigError(f"{where}.exe_path must be the path of an .exe")
    if not isinstance(app.launch, str) or (
            app.launch and not app.launch.lower().endswith((".exe", ".lnk"))):
        raise ConfigError(f"{where}.launch must be empty, an .exe or a .lnk shortcut")
    if app.lock_action not in LOCK_ACTIONS:
        raise ConfigError(f"{where}.lock_action must be one of {LOCK_ACTIONS}")


def validate(cfg: Config) -> None:
    """Raise ConfigError if any field is out of range."""
    if not isinstance(cfg.apps, list) or not 1 <= len(cfg.apps) <= MAX_APPS:
        raise ConfigError(f"apps must list 1-{MAX_APPS} apps")
    seen: set[str] = set()
    for i, app in enumerate(cfg.apps):
        _validate_app(app, i)
        key = os.path.normcase(os.path.abspath(app.exe_path))
        if key in seen:
            raise ConfigError(f"{app.exe_path} is listed twice")
        seen.add(key)
    try:
        crypto.check_record(cfg.pin)
    except crypto.PinRecordError as exc:
        raise ConfigError(str(exc)) from exc
    if cfg.pin_kind not in PIN_KINDS:
        raise ConfigError(f"pin_kind must be one of {PIN_KINDS}")
    if not _is_int(cfg.idle_timeout_s) or not (
        cfg.idle_timeout_s == 0 or MIN_IDLE_TIMEOUT_S <= cfg.idle_timeout_s <= MAX_IDLE_TIMEOUT_S
    ):
        raise ConfigError(
            f"idle_timeout_s must be 0 (off) or {MIN_IDLE_TIMEOUT_S}-{MAX_IDLE_TIMEOUT_S}")
    try:
        parse_hotkey(cfg.hotkey)
    except (ValueError, AttributeError) as exc:
        raise ConfigError(f"hotkey is invalid: {exc}") from exc
    if not isinstance(cfg.lock_on_windows_lock, bool):
        raise ConfigError("lock_on_windows_lock must be true or false")
    if not _is_int(cfg.failed_attempts) or cfg.failed_attempts < 0:
        raise ConfigError("failed_attempts must be a non-negative integer")
    if (not isinstance(cfg.lockout_until, (int, float)) or isinstance(cfg.lockout_until, bool)
            or not math.isfinite(cfg.lockout_until)):
        raise ConfigError("lockout_until must be a finite number")


def _app_from_dict(data: Any) -> AppSpec:
    if not isinstance(data, dict):
        raise TypeError("each app must be a JSON object")
    return AppSpec(
        name=data["name"],
        exe_path=data["exe_path"],
        launch=data.get("launch", ""),
        lock_action=data.get("lock_action", DEFAULT_LOCK_ACTION),
    )


def from_dict(data: Any) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("config.json must contain a JSON object")
    version = data.get("version")
    if version not in (1, CONFIG_VERSION) or isinstance(version, bool):
        raise ConfigError(f"unsupported config version {version!r}")
    try:
        if version == 1:  # Mullvad Locker: one browser, one lock action
            apps = [AppSpec(name="Mullvad Browser", exe_path=data["browser_path"],
                            lock_action=data.get("lock_action", DEFAULT_LOCK_ACTION))]
        else:
            raw = data["apps"]
            if not isinstance(raw, list):
                raise TypeError("apps must be a list")
            apps = [_app_from_dict(a) for a in raw]
        cfg = Config(
            apps=apps,
            pin=data["pin"],
            pin_kind=data.get("pin_kind", "numeric"),
            idle_timeout_s=data.get("idle_timeout_s", DEFAULT_IDLE_TIMEOUT_S),
            hotkey=data.get("hotkey", DEFAULT_HOTKEY),
            failed_attempts=data.get("failed_attempts", 0),
            lockout_until=float(data.get("lockout_until", 0.0)),
            lock_on_windows_lock=data.get("lock_on_windows_lock", True),
        )
    except KeyError as exc:
        raise ConfigError(f"config.json is missing {exc}") from exc
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"config.json has an invalid value: {exc}") from exc
    validate(cfg)
    return cfg


def hidden_state_path() -> Path:
    return config_dir() / "hidden_windows.json"


def save_hidden_windows(hwnds: list[int], path: Path | None = None) -> None:
    """Remember windows we hid, so a later run can restore them if we are killed."""
    path = path or hidden_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([int(h) for h in hwnds]), encoding="utf-8")


def load_hidden_windows(path: Path | None = None) -> list[int]:
    path = path or hidden_state_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [h for h in data if _is_int(h) and h > 0]


def quit_flag_path() -> Path:
    return config_dir() / "quit"


def write_quit_flag(pid: int) -> None:
    """PinLock (process *pid*) was quit with the PIN: its watchdogs, even one
    that is still starting, must not start it again."""
    path = quit_flag_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(int(pid)), encoding="utf-8")


def read_quit_flag() -> int | None:
    try:
        return int(quit_flag_path().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def clear_quit_flag() -> None:
    try:
        quit_flag_path().unlink()
    except FileNotFoundError:
        pass


def clear_hidden_windows(path: Path | None = None) -> None:
    try:
        (path or hidden_state_path()).unlink()
    except FileNotFoundError:
        pass


def to_dict(cfg: Config) -> dict[str, Any]:
    data = asdict(cfg)
    data.pop("migrated_from", None)
    return {"version": CONFIG_VERSION, **data}


def load(path: Path | None = None) -> Config | None:
    """Load the config; None if it does not exist yet (first run).

    With no PinLock config yet, a Mullvad Locker config is converted and
    saved as PinLock's (the old folder is left untouched).
    """
    if path is None:
        path = config_path()
        if not path.exists():
            return _migrate_legacy(path)
    return _load_file(path)


def _migrate_legacy(path: Path) -> Config | None:
    old_dir = legacy_config_dir()
    old = old_dir / "config.json"
    if not old.is_file():
        return None
    try:
        cfg = _load_file(old)
    except ConfigError as exc:
        # Never fall back to a fresh setup here: that would offer to replace
        # the PIN (and reset the wrong-PIN counter) whenever the old file is
        # briefly locked or slightly off.
        raise ConfigError(f"The Mullvad Locker settings could not be converted: {exc}",
                          path=old) from exc
    if cfg is None:
        return None
    cfg.migrated_from = str(old)
    try:
        save(cfg, path)
        hidden = old_dir / "hidden_windows.json"
        if hidden.is_file() and not hidden_state_path().exists():
            shutil.copyfile(hidden, hidden_state_path())
    except OSError:
        pass  # run with the converted settings anyway; saving is retried later
    return cfg


def _load_file(path: Path) -> Config | None:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path} is not UTF-8 text: {exc}") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:  # includes JSONDecodeError and huge-int errors
        raise ConfigError(f"{path} is not valid JSON: {exc}") from exc
    return from_dict(data)


def save(cfg: Config, path: Path | None = None) -> None:
    """Write atomically (temp file + rename) so a crash cannot leave half a file."""
    path = path or config_path()
    validate(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(to_dict(cfg), fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def parse_hotkey(text: str) -> tuple[int, int]:
    """Parse "Ctrl+Alt+L" into (RegisterHotKey modifiers, virtual-key code)."""
    parts = [p.strip().lower() for p in text.split("+")]
    if len(parts) < 2 or any(not p for p in parts):
        raise ValueError("use a format like Ctrl+Alt+L")
    *mod_names, key = parts
    mods = 0
    for name in mod_names:
        bit = _MODIFIERS.get(name)
        if bit is None:
            raise ValueError(f"unknown modifier {name!r} (use Ctrl, Alt, Shift, Win)")
        if mods & bit:
            raise ValueError(f"modifier {name!r} is repeated")
        mods |= bit
    if not mods & (MOD_CONTROL | MOD_ALT | MOD_WIN):
        raise ValueError("include Ctrl, Alt or Win so normal typing is not blocked")
    return mods, _parse_key(key)


def _parse_key(key: str) -> int:
    if len(key) == 1 and ("a" <= key <= "z" or "0" <= key <= "9"):
        return ord(key.upper())
    if key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        return 0x70 + int(key[1:]) - 1
    if key in _NAMED_KEYS:
        return _NAMED_KEYS[key][0]
    raise ValueError(f"unsupported key {key!r} (use A-Z, 0-9, F1-F24 or a named key)")


def format_hotkey(text: str) -> str:
    """Return the canonical spelling, e.g. "alt+ctrl+l" -> "Ctrl+Alt+L"."""
    mods, vk = parse_hotkey(text)
    names = [label for bit, label in _MOD_ORDER if mods & bit]
    key = text.split("+")[-1].strip().lower()
    if key in _NAMED_KEYS:
        key_label = _NAMED_KEYS[key][1]
    else:
        key_label = key.upper()
    return "+".join([*names, key_label])


def _registry_install_dirs() -> list[Path]:
    dirs: list[Path] = []
    roots = (
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for hive, subkey in roots:
        try:
            with winreg.OpenKey(hive, subkey) as root:
                count = winreg.QueryInfoKey(root)[0]
                for i in range(count):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, i)) as app:
                            name, _ = winreg.QueryValueEx(app, "DisplayName")
                            if not str(name).startswith("Mullvad Browser"):
                                continue
                            location, _ = winreg.QueryValueEx(app, "InstallLocation")
                            if location:
                                dirs.append(Path(str(location)))
                    except OSError:
                        continue
        except OSError:
            continue
    return dirs


# Apps that update themselves into app-<version> folders (Discord, Slack, ...).
VERSIONED_DIR = re.compile(r"^app-\d[\w.\-]*$", re.IGNORECASE)


def _version_key(name: str) -> list[tuple[int, int, str]]:
    # Type-stable key: numbers compare as numbers ("1.0.10" > "1.0.9"), and a
    # word part never meets an int in a comparison (no TypeError).
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.lower())
            for part in re.split(r"[.\-]", name[4:])]


def newest_versioned(root: Path, name: str) -> str | None:
    """*name* inside the newest app-<version> folder of *root*, if any."""
    # The name test comes first and scandir already knows which entries are
    # folders: a folder such as System32 has thousands of entries, and this
    # runs for every Start menu shortcut.
    try:
        with os.scandir(root) as entries:
            versions = [e.name for e in entries
                        if VERSIONED_DIR.match(e.name) and e.is_dir()]
    except OSError:
        return None
    for d in sorted(versions, key=_version_key, reverse=True):
        exe = Path(root) / d / name
        if exe.is_file():
            return str(exe)
    return None


def same_program(a: str, b: str) -> bool:
    """Same program file, also across an app's app-<version> folders."""
    na, nb = os.path.normcase(os.path.abspath(a)), os.path.normcase(os.path.abspath(b))
    if na == nb:
        return True
    da, db = os.path.dirname(na), os.path.dirname(nb)
    return (os.path.basename(na) == os.path.basename(nb)
            and bool(VERSIONED_DIR.match(os.path.basename(da)))
            and bool(VERSIONED_DIR.match(os.path.basename(db)))
            and os.path.dirname(da) == os.path.dirname(db))


def resolve_exe(path: str) -> str:
    """*path*, or, if it was in an app-<version> folder that an update has
    since removed, the same program in the newest folder."""
    if not path or os.path.isfile(path):
        return path
    p = Path(path)
    if VERSIONED_DIR.match(p.parent.name):
        return newest_versioned(p.parent.parent, p.name) or path
    return path


# --- Start at sign-in (per-user, no admin rights) ------------------------------------

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Where Task Manager / Settings > Apps > Startup record "disabled" (first byte odd).
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
RUN_VALUE = "PinLock"
STARTUP_FLAG = "--startup"  # started by Windows at sign-in: stay quiet


def autostart_command() -> str:
    """How Windows should start this PinLock at sign-in."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" {STARTUP_FLAG}'
    # From source: the windowless interpreter next to this one, and PinLock.pyw.
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    script = Path(__file__).resolve().parent.parent / "PinLock.pyw"
    return f'"{pythonw if pythonw.is_file() else exe}" "{script}" {STARTUP_FLAG}'


def get_autostart(key_path: str = RUN_KEY) -> str | None:
    """The registered start command, or None if PinLock does not start at sign-in."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            value, kind = winreg.QueryValueEx(key, RUN_VALUE)
    except OSError:
        return None
    return str(value) if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) and value else None


def startup_disabled(approved_path: str = APPROVED_KEY) -> bool:
    """True if PinLock was switched off in Task Manager's Startup tab (or
    Settings > Apps > Startup): Windows then keeps the Run entry but skips it."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, approved_path) as key:
            data, kind = winreg.QueryValueEx(key, RUN_VALUE)
    except OSError:
        return False
    return kind == winreg.REG_BINARY and bool(data) and bool(data[0] & 1)


def autostart_active(key_path: str = RUN_KEY, approved_path: str = APPROVED_KEY) -> bool:
    """Will Windows really start PinLock at the next sign-in?"""
    return get_autostart(key_path) is not None and not startup_disabled(approved_path)


def _delete_value(path: str) -> None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, RUN_VALUE)
    except FileNotFoundError:
        pass


def set_autostart(enabled: bool, key_path: str = RUN_KEY,
                  approved_path: str = APPROVED_KEY) -> None:
    """Turn starting at sign-in on (with the current command) or off.

    Turning it on also clears a "disabled" mark left by Task Manager, which
    would otherwise keep Windows from starting it."""
    if enabled:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, autostart_command())
    else:
        _delete_value(key_path)
    _delete_value(approved_path)


def _command_exe(command: str) -> str:
    command = command.strip()
    if command.startswith('"'):
        return command[1:].split('"', 1)[0]
    return command.split(" ", 1)[0]


def refresh_autostart(key_path: str = RUN_KEY) -> None:
    """Keep the sign-in entry pointing at a PinLock that exists.

    Only taken over when the registered program is gone (PinLock was moved)
    or is this very program with other arguments. Another copy that still
    exists keeps the entry: running a second copy once (a fresh build, an old
    download) must not change what starts at sign-in."""
    if not getattr(sys, "frozen", False):
        return  # a run from source must never take over the installed entry
    current = get_autostart(key_path)
    if current is None or current == autostart_command():
        return
    registered = _command_exe(current)
    try:
        same = os.path.samefile(registered, sys.executable)
    except OSError:
        same = False
    if same or not os.path.isfile(registered):
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, autostart_command())


def detect_mullvad_path() -> str | None:
    """Find mullvadbrowser.exe in the usual install locations."""
    candidates: list[Path] = []
    for d in _registry_install_dirs():
        candidates += [d / BROWSER_EXE, d / "Browser" / BROWSER_EXE]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Mullvad" / "MullvadBrowser" / "Release" / BROWSER_EXE)
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env)
        if base:
            candidates.append(Path(base) / "Mullvad Browser" / "Browser" / BROWSER_EXE)
    for c in candidates:
        if c.is_file():
            return str(c)
    return None


def _own_exe() -> str | None:
    """PinLock's own program when frozen (from source it is python.exe, which
    must stay usable)."""
    return os.path.normcase(os.path.realpath(sys.executable)) if getattr(sys, "frozen", False) else None


def check_app_path(path: str) -> str | None:
    """Return an error message if *path* cannot be protected, else None."""
    if not path:
        return "Choose the program to protect (an .exe file)."
    p = Path(path)
    if p.suffix.lower() != ".exe":
        return "The program must be an .exe file."
    if not p.is_file():
        return f"File not found: {path}"
    if p.name.lower() in _SYSTEM_EXES:
        return f"{p.name} is part of Windows and cannot be locked."
    if _own_exe() == os.path.normcase(os.path.realpath(path)):
        return "PinLock cannot lock itself."
    return None


def check_launch_path(path: str) -> str | None:
    if not path:
        return None
    p = Path(path)
    if p.suffix.lower() not in (".exe", ".lnk"):
        return "The start command must be an .exe or a shortcut (.lnk)."
    if not p.is_file():
        return f"File not found: {path}"
    return None
