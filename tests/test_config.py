from __future__ import annotations

import json
from pathlib import Path

import pytest

from mullvad_locker import config as cfgmod
from mullvad_locker import crypto


@pytest.fixture(scope="module")
def pin_record() -> dict:
    return crypto.hash_pin("1234", time_cost=1, memory_cost=64, parallelism=1)


def make(pin_record: dict, **kw: object) -> cfgmod.Config:
    return cfgmod.Config(browser_path=r"C:\x\mullvadbrowser.exe", pin=pin_record, **kw)  # type: ignore[arg-type]


def test_missing_file_is_first_run(tmp_path: Path) -> None:
    assert cfgmod.load(tmp_path / "config.json") is None


def test_roundtrip(tmp_path: Path, pin_record: dict) -> None:
    path = tmp_path / "sub" / "config.json"
    cfg = make(pin_record, idle_timeout_s=600, lock_action="cover", failed_attempts=2)
    cfgmod.save(cfg, path)
    assert cfgmod.load(path) == cfg
    assert list(path.parent.iterdir()) == [path]  # no temp files left


@pytest.mark.parametrize("change", [
    {"lock_action": "explode"},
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


def test_check_browser_path(tmp_path: Path) -> None:
    exe = tmp_path / "mullvadbrowser.exe"
    exe.write_bytes(b"")
    assert cfgmod.check_browser_path(str(exe)) is None
    assert cfgmod.check_browser_path(str(tmp_path / "nope.exe"))
    assert cfgmod.check_browser_path(str(tmp_path))
    assert cfgmod.check_browser_path("")


def test_detects_this_machine() -> None:
    found = cfgmod.detect_browser_path()
    if found is not None:
        assert found.lower().endswith("mullvadbrowser.exe")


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
