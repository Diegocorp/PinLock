from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from pinlock import config as cfgmod
from pinlock import crypto
from pinlock.config import get_autostart as _real_get  # bound before the fake fixture
from pinlock.config import set_autostart as _real_set
from pinlock.config import autostart_active as _real_active
from pinlock.config import refresh_autostart as _real_refresh
from pinlock.config import startup_disabled as _real_disabled

_REAL = {"get_autostart": _real_get, "set_autostart": _real_set,
         "autostart_active": _real_active, "refresh_autostart": _real_refresh,
         "startup_disabled": _real_disabled}


@pytest.fixture(scope="module")
def pin_record() -> dict:
    return crypto.hash_pin("1234", time_cost=1, memory_cost=64, parallelism=1)


def make(pin_record: dict, lock_action: str = "close", **kw: object) -> cfgmod.Config:
    app = cfgmod.AppSpec(name="Mullvad Browser", exe_path=r"C:\x\mullvadbrowser.exe",
                         lock_action=lock_action)
    return cfgmod.Config(apps=[app], pin=pin_record, **kw)  # type: ignore[arg-type]


def test_missing_file_is_first_run(tmp_path: Path) -> None:
    assert cfgmod.load(tmp_path / "config.json") is None


def test_roundtrip(tmp_path: Path, pin_record: dict) -> None:
    path = tmp_path / "sub" / "config.json"
    cfg = make(pin_record, idle_timeout_s=600, lock_action="cover", failed_attempts=2)
    cfgmod.save(cfg, path)
    assert cfgmod.load(path) == cfg
    assert list(path.parent.iterdir()) == [path]  # no temp files left


def test_roundtrip_several_apps(tmp_path: Path, pin_record: dict) -> None:
    path = tmp_path / "config.json"
    cfg = make(pin_record)
    cfg.apps.append(cfgmod.AppSpec(name="Discord", exe_path=r"C:\d\app-1.0\Discord.exe",
                                   launch=r"C:\menu\Discord.lnk", lock_action="cover"))
    cfgmod.save(cfg, path)
    assert cfgmod.load(path) == cfg


def _app(**over: object) -> dict:
    return {"name": "X", "exe_path": r"C:\x\x.exe", "launch": "", "lock_action": "close", **over}


@pytest.mark.parametrize("change", [
    {"apps": []},
    {"apps": "C:\\x.exe"},
    {"apps": [_app(lock_action="explode")]},
    {"apps": [_app(name="")]},
    {"apps": [_app(name="n" * 81)]},
    {"apps": [_app(exe_path="C:\\x\\x.bat")]},
    {"apps": [_app(launch="C:\\x\\x.url")]},
    {"apps": [_app(), _app(exe_path="c:\\X\\X.EXE")]},  # same program twice
    {"apps": [{"name": "no path"}]},
    {"apps": [_app()] * 33},
    {"idle_timeout_s": 10},
    {"idle_timeout_s": "300"},
    {"hotkey": "L"},
    {"failed_attempts": -1},
    {"pin": {"alg": "argon2id"}},
    {"version": 99},
])
def test_invalid_values_rejected(tmp_path: Path, pin_record: dict, change: dict) -> None:
    data = {**cfgmod.to_dict(make(pin_record)), **change}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.load(path)


def test_corrupt_json(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.load(path)


@pytest.mark.parametrize("text,expected", [
    ("Ctrl+Alt+L", (cfgmod.MOD_CONTROL | cfgmod.MOD_ALT, ord("L"))),
    ("win+shift+f12", (cfgmod.MOD_WIN | cfgmod.MOD_SHIFT, 0x7B)),
    (" alt + 0 ", (cfgmod.MOD_ALT, ord("0"))),
    ("Ctrl+Pause", (cfgmod.MOD_CONTROL, 0x13)),
])
def test_parse_hotkey(text: str, expected: tuple[int, int]) -> None:
    assert cfgmod.parse_hotkey(text) == expected


@pytest.mark.parametrize("text", ["L", "Shift+L", "Ctrl+Ctrl+L", "Hyper+L", "Ctrl+", "Ctrl+F25", "Ctrl+Alt+?"])
def test_parse_hotkey_rejects(text: str) -> None:
    with pytest.raises(ValueError):
        cfgmod.parse_hotkey(text)


def test_format_hotkey() -> None:
    assert cfgmod.format_hotkey("alt+ctrl+l") == "Ctrl+Alt+L"
    assert cfgmod.format_hotkey("ctrl+pagedown") == "Ctrl+PageDown"


def test_check_app_path(tmp_path: Path) -> None:
    exe = tmp_path / "anything.exe"
    exe.write_bytes(b"")
    assert cfgmod.check_app_path(str(exe)) is None
    assert cfgmod.check_app_path(str(tmp_path / "nope.exe"))
    assert cfgmod.check_app_path(str(tmp_path))
    assert cfgmod.check_app_path("")


def test_windows_itself_cannot_be_locked(tmp_path: Path) -> None:
    exe = tmp_path / "Explorer.EXE"
    exe.write_bytes(b"")
    assert "part of Windows" in (cfgmod.check_app_path(str(exe)) or "")


def test_check_launch_path(tmp_path: Path) -> None:
    lnk = tmp_path / "App.lnk"
    lnk.write_bytes(b"")
    assert cfgmod.check_launch_path("") is None
    assert cfgmod.check_launch_path(str(lnk)) is None
    assert cfgmod.check_launch_path(str(tmp_path / "missing.lnk"))
    assert cfgmod.check_launch_path(str(tmp_path / "x.url"))


def test_detects_mullvad_on_this_machine() -> None:
    found = cfgmod.detect_mullvad_path()
    if found is not None:
        assert found.lower().endswith("mullvadbrowser.exe")


def _write_v1(appdata: Path, pin_record: dict, **extra: object) -> Path:
    old = appdata / "MullvadLocker"
    old.mkdir(parents=True)
    data = {"version": 1, "browser_path": r"C:\m\mullvadbrowser.exe", "pin": pin_record,
            "pin_kind": "numeric", "idle_timeout_s": 300, "hotkey": "Ctrl+Alt+L",
            "lock_action": "cover", "failed_attempts": 2, "lockout_until": 0.0, **extra}
    (old / "config.json").write_text(json.dumps(data), encoding="utf-8")
    return old


def test_mullvad_locker_settings_are_migrated(tmp_path: Path, pin_record: dict,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    old = _write_v1(tmp_path, pin_record)
    (old / "hidden_windows.json").write_text("[123]", encoding="utf-8")
    cfg = cfgmod.load()
    assert cfg is not None and cfg.migrated_from
    assert cfg.apps == [cfgmod.AppSpec(name="Mullvad Browser",
                                       exe_path=r"C:\m\mullvadbrowser.exe", lock_action="cover")]
    assert cfg.pin == pin_record and cfg.failed_attempts == 2  # lockout carries over
    assert crypto.verify_pin("1234", cfg.pin)
    # Saved as PinLock's own config (v2); the old folder is left alone.
    again = cfgmod.load()
    assert again == cfg and not again.migrated_from
    assert json.loads(cfgmod.config_path().read_text(encoding="utf-8"))["version"] == 2
    assert (old / "config.json").exists()
    assert cfgmod.load_hidden_windows() == [123]


def test_pinlock_config_wins_over_old_one(tmp_path: Path, pin_record: dict,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path))
    _write_v1(tmp_path, pin_record)
    mine = make(pin_record, idle_timeout_s=900)
    cfgmod.save(mine)
    assert cfgmod.load() == mine


def test_unreadable_old_config_is_an_error_not_a_fresh_setup(
        tmp_path: Path, pin_record: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh setup would let whoever is at the keyboard pick a new PIN."""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    old = _write_v1(tmp_path, pin_record, lock_action="explode")
    with pytest.raises(cfgmod.ConfigError) as info:
        cfgmod.load()
    assert info.value.path == old / "config.json"
    assert not cfgmod.config_path().exists()


def _versions(root: Path, *names: str) -> None:
    for n in names:
        (root / n).mkdir(parents=True)
        (root / n / "App.exe").write_bytes(b"MZ")


def test_newest_versioned_handles_odd_folder_names(tmp_path: Path) -> None:
    _versions(tmp_path, "app-1.0.9", "app-1.0.9-beta", "app-1.0.9.1", "app-1.0.10", "app-2.0-")
    assert cfgmod.newest_versioned(tmp_path, "App.exe") == str(tmp_path / "app-2.0-" / "App.exe")
    assert cfgmod.newest_versioned(tmp_path, "Missing.exe") is None
    assert cfgmod.newest_versioned(tmp_path / "nope", "App.exe") is None


def test_resolve_exe_follows_updates(tmp_path: Path) -> None:
    _versions(tmp_path, "app-1.0.10")
    gone = str(tmp_path / "app-1.0.9" / "App.exe")  # removed by the update
    assert cfgmod.resolve_exe(gone) == str(tmp_path / "app-1.0.10" / "App.exe")
    here = str(tmp_path / "app-1.0.10" / "App.exe")
    assert cfgmod.resolve_exe(here) == here
    other = str(tmp_path / "plain" / "App.exe")
    assert cfgmod.resolve_exe(other) == other  # not versioned: left for the error message


def test_non_utf8_config_is_config_error(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_bytes('{"browser_path": "C:\\\\Jos\xe9"}'.encode("cp1252"))
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.load(path)


@pytest.mark.parametrize("raw", ['{"version": 1, "x": ' + "9" * 5000 + "}"])
def test_huge_int_is_config_error(tmp_path: Path, raw: str) -> None:
    path = tmp_path / "config.json"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.load(path)


@pytest.mark.parametrize("value", [int("1" + "0" * 400), "NaN", "Infinity"])
def test_bad_lockout_until(tmp_path: Path, pin_record: dict, value: object) -> None:
    data = cfgmod.to_dict(make(pin_record))
    path = tmp_path / "config.json"
    text = json.dumps(data).replace('"lockout_until": 0.0', f'"lockout_until": {value}')
    path.write_text(text, encoding="utf-8")
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.load(path)


def test_hidden_windows_state(tmp_path: Path) -> None:
    path = tmp_path / "hidden.json"
    assert cfgmod.load_hidden_windows(path) == []
    cfgmod.save_hidden_windows([0x200A7C, 42], path)
    assert cfgmod.load_hidden_windows(path) == [0x200A7C, 42]
    path.write_text('["x", -1, true, 7]', encoding="utf-8")
    assert cfgmod.load_hidden_windows(path) == [7]
    cfgmod.clear_hidden_windows(path)
    cfgmod.clear_hidden_windows(path)
    assert not path.exists()


TEST_RUN = r"Software\PinLockTest\Run"
TEST_APPROVED = r"Software\PinLockTest\Approved"


@pytest.fixture()
def test_keys(fake_autostart, monkeypatch):
    """Throwaway registry keys, never the real Run / StartupApproved keys.
    The real functions are put back (every call below passes test keys)."""
    import winreg
    for name, fn in _REAL.items():
        monkeypatch.setattr(cfgmod, name, fn)
    yield TEST_RUN, TEST_APPROVED
    for sub in (TEST_RUN, TEST_APPROVED, r"Software\PinLockTest"):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, sub)
        except OSError:
            pass


def _mark(approved: str, first_byte: int) -> None:
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, approved, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "PinLock", 0, winreg.REG_BINARY, bytes([first_byte]) + b"\0" * 11)


def test_start_at_sign_in_registry_roundtrip(test_keys) -> None:
    run, approved = test_keys
    assert _real_get(run) is None
    _real_set(True, run, approved)
    cmd = _real_get(run)
    assert cmd == cfgmod.autostart_command() and "--startup" in cmd
    assert _real_active(run, approved)
    _real_set(False, run, approved)
    assert _real_get(run) is None and not _real_active(run, approved)
    _real_set(False, run, approved)  # turning off twice is fine


def test_disabled_in_task_manager_counts_as_off_and_turning_on_fixes_it(test_keys) -> None:
    run, approved = test_keys
    _real_set(True, run, approved)
    _mark(approved, 0x03)  # what Task Manager writes when you disable a startup app
    assert _real_get(run) is not None and not _real_active(run, approved)
    _real_set(True, run, approved)  # ticking the box again really turns it on
    assert _real_active(run, approved)
    _mark(approved, 0x02)  # "enabled" mark
    assert _real_active(run, approved)


def _frozen(monkeypatch, exe: Path) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))


def test_refresh_follows_a_moved_pinlock(test_keys, tmp_path, monkeypatch) -> None:
    import winreg
    run, _approved = test_keys
    new = tmp_path / "new" / "PinLock.exe"
    new.parent.mkdir()
    new.write_bytes(b"MZ")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, run, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "PinLock", 0, winreg.REG_SZ, f'"{tmp_path / "gone" / "PinLock.exe"}" --startup')
    _frozen(monkeypatch, new)
    _real_refresh(run)
    assert _real_get(run) == f'"{new}" --startup'


def test_refresh_leaves_another_existing_copy_alone(test_keys, tmp_path, monkeypatch) -> None:
    import winreg
    run, _approved = test_keys
    installed = tmp_path / "installed" / "PinLock.exe"
    stray = tmp_path / "Downloads" / "PinLock.exe"
    for exe in (installed, stray):
        exe.parent.mkdir()
        exe.write_bytes(b"MZ")
    entry = f'"{installed}" --startup'
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, run, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "PinLock", 0, winreg.REG_SZ, entry)
    _frozen(monkeypatch, stray)
    _real_refresh(run)
    assert _real_get(run) == entry  # a second copy run once does not take over


def test_autostart_command_from_source_uses_windowless_python() -> None:
    cmd = cfgmod.autostart_command()
    assert "pythonw.exe" in cmd.lower() and cmd.endswith('PinLock.pyw" --startup')


def test_old_v2_files_default_to_locking_with_windows(tmp_path: Path, pin_record: dict) -> None:
    data = cfgmod.to_dict(make(pin_record))
    del data["lock_on_windows_lock"]
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert cfgmod.load(path).lock_on_windows_lock is True
    data["lock_on_windows_lock"] = "yes"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.load(path)


# --- added in the final review -------------------------------------------

def test_migration_survives_a_failed_save(tmp_path: Path, pin_record: dict,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """If the new file cannot be written, the old PIN and lockout still apply
    (never a fresh setup), and the conversion is simply retried next start."""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    until = 2_000_000_000.0
    _write_v1(tmp_path, pin_record, lockout_until=until, failed_attempts=4)
    monkeypatch.setattr(cfgmod, "save", lambda *a, **k: (_ for _ in ()).throw(
        PermissionError("locked by antivirus")))
    cfg = cfgmod.load()
    assert cfg is not None and cfg.migrated_from
    assert cfg.pin == pin_record and crypto.verify_pin("1234", cfg.pin)
    assert cfg.failed_attempts == 4 and cfg.lockout_until == until
    assert not cfgmod.config_path().exists()
    again = cfgmod.load()  # next start converts again
    assert again == cfg and again.migrated_from


def test_same_program_across_update_folders() -> None:
    assert cfgmod.same_program(r"C:\u\D\app-1.0.9\D.exe", r"c:\U\d\APP-1.0.10\d.EXE")
    assert not cfgmod.same_program(r"C:\u\D\app-1.0.9\D.exe", r"C:\u\Other\app-1.0.9\D.exe")
    assert not cfgmod.same_program(r"C:\a\x.exe", r"C:\b\x.exe")
