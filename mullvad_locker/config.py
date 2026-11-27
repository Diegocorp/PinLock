"""Settings stored in %APPDATA%\\MullvadLocker\\config.json."""

from __future__ import annotations

import json
import math
import os
import tempfile
import winreg
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import crypto

APP_NAME = "MullvadLocker"
CONFIG_VERSION = 1
BROWSER_EXE = "mullvadbrowser.exe"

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


@dataclass
class Config:
    browser_path: str
    pin: dict[str, Any]
    pin_kind: str = "numeric"
    idle_timeout_s: int = DEFAULT_IDLE_TIMEOUT_S  # 0 disables the idle lock
    hotkey: str = DEFAULT_HOTKEY
    lock_action: str = DEFAULT_LOCK_ACTION
    failed_attempts: int = 0
    lockout_until: float = 0.0


def config_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / APP_NAME


def config_path() -> Path:
    return config_dir() / "config.json"


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate(cfg: Config) -> None:
    """Raise ConfigError if any field is out of range."""
    if not isinstance(cfg.browser_path, str) or not cfg.browser_path:
        raise ConfigError("browser_path must be a non-empty string")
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
    if cfg.lock_action not in LOCK_ACTIONS:
        raise ConfigError(f"lock_action must be one of {LOCK_ACTIONS}")
    if not _is_int(cfg.failed_attempts) or cfg.failed_attempts < 0:
        raise ConfigError("failed_attempts must be a non-negative integer")
    if (not isinstance(cfg.lockout_until, (int, float)) or isinstance(cfg.lockout_until, bool)
            or not math.isfinite(cfg.lockout_until)):
        raise ConfigError("lockout_until must be a finite number")


def from_dict(data: Any) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("config.json must contain a JSON object")
    if data.get("version") != CONFIG_VERSION:
        raise ConfigError(f"unsupported config version {data.get('version')!r}")
    try:
        cfg = Config(
            browser_path=data["browser_path"],
            pin=data["pin"],
            pin_kind=data.get("pin_kind", "numeric"),
            idle_timeout_s=data.get("idle_timeout_s", DEFAULT_IDLE_TIMEOUT_S),
            hotkey=data.get("hotkey", DEFAULT_HOTKEY),
            lock_action=data.get("lock_action", DEFAULT_LOCK_ACTION),
            failed_attempts=data.get("failed_attempts", 0),
            lockout_until=float(data.get("lockout_until", 0.0)),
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


def clear_hidden_windows(path: Path | None = None) -> None:
    try:
        (path or hidden_state_path()).unlink()
    except FileNotFoundError:
        pass


def to_dict(cfg: Config) -> dict[str, Any]:
    return {"version": CONFIG_VERSION, **asdict(cfg)}


def load(path: Path | None = None) -> Config | None:
    """Load the config; None if it does not exist yet (first run)."""
    path = path or config_path()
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


def detect_browser_path() -> str | None:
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


def check_browser_path(path: str) -> str | None:
    """Return an error message if *path* is not a runnable .exe, else None."""
    if not path:
        return "Choose the Mullvad Browser program (mullvadbrowser.exe)."
    p = Path(path)
    if p.suffix.lower() != ".exe":
        return "The browser path must point to an .exe file."
    if not p.is_file():
        return f"File not found: {path}"
    return None
