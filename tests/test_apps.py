"""Finding apps: .lnk parsing (against real Windows shortcuts), versioned
update folders, friendly names and warnings."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pinlock import apps


def make_shortcut(lnk: Path, target: Path, arguments: str = "", workdir: str = "") -> None:
    """Let Windows itself write the .lnk, so the parser is tested on the real format."""
    if not shutil.which("powershell"):
        pytest.skip("PowerShell is needed to create shortcuts")
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);"
        "$s.TargetPath = $env:TARGET; $s.Arguments = $env:ARGS;"
        "if ($env:WD) { $s.WorkingDirectory = $env:WD }; $s.Save()")
    env = {"LNK": str(lnk), "TARGET": str(target), "ARGS": arguments, "WD": workdir,
           "SystemRoot": r"C:\Windows"}
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                   check=True, env={**__import__("os").environ, **env}, timeout=60)


def test_parse_real_shortcut(tmp_path: Path) -> None:
    target = tmp_path / "Some Folder" / "My App.exe"
    target.parent.mkdir()
    target.write_bytes(b"MZ")
    lnk = tmp_path / "My App.lnk"
    make_shortcut(lnk, target, "--flag \"quoted value\"", str(target.parent))
    sc = apps.parse_lnk(lnk)
    assert sc is not None
    assert Path(sc.target) == target
    assert sc.arguments == '--flag "quoted value"'
    assert Path(sc.working_dir) == target.parent


def test_non_shortcut_files_are_rejected(tmp_path: Path) -> None:
    junk = tmp_path / "junk.lnk"
    junk.write_bytes(b"not a shortcut at all" * 10)
    assert apps.parse_lnk(junk) is None
    assert apps.parse_lnk(tmp_path / "missing.lnk") is None
    truncated = tmp_path / "short.lnk"
    truncated.write_bytes(b"\x4c\x00\x00\x00" + b"\x00" * 20)
    assert apps.parse_lnk(truncated) is None


def _squirrel(tmp_path: Path) -> Path:
    root = tmp_path / "Discord"
    for version in ("app-1.0.9", "app-1.0.10"):
        (root / version).mkdir(parents=True)
        (root / version / "Discord.exe").write_bytes(b"MZ")
    (root / "Update.exe").write_bytes(b"MZ")
    return root


def test_squirrel_shortcut_points_at_newest_app(tmp_path: Path) -> None:
    root = _squirrel(tmp_path)
    sc = apps.Shortcut(target=str(root / "Update.exe"), arguments="--processStart Discord.exe")
    assert apps.squirrel_exe(sc) == str(root / "app-1.0.10" / "Discord.exe")  # 10 > 9
    sc_quoted = apps.Shortcut(target=str(root / "Update.exe"),
                              arguments='--processStart "Discord.exe" --x')
    assert apps.squirrel_exe(sc_quoted) == str(root / "app-1.0.10" / "Discord.exe")
    assert apps.squirrel_exe(apps.Shortcut(target=str(root / "Update.exe"))) is None
    assert apps.squirrel_exe(apps.Shortcut(target=str(root / "app-1.0.9" / "Discord.exe"))) is None


def test_candidate_from_squirrel_shortcut(tmp_path: Path) -> None:
    root = _squirrel(tmp_path)
    lnk = tmp_path / "Discord.lnk"
    make_shortcut(lnk, root / "Update.exe", "--processStart Discord.exe")
    cand = apps.from_path(str(lnk))
    assert cand == apps.Candidate(name="Discord", exe_path=str(root / "app-1.0.10" / "Discord.exe"),
                                  launch=str(lnk))


def test_candidate_from_exe_uses_description() -> None:
    cand = apps.from_path(sys.executable)
    assert cand is not None and cand.exe_path == sys.executable and cand.launch == ""
    assert cand.name  # e.g. "Python" from the version resource
    assert apps.from_path(r"C:\x\notes.txt") is None


def test_describe_exe_falls_back_to_file_name(tmp_path: Path) -> None:
    exe = tmp_path / "Thing.exe"
    exe.write_bytes(b"MZ")
    assert apps.describe_exe(str(exe)) == "Thing"


def test_warnings(tmp_path: Path) -> None:
    store = r"C:\Program Files\WindowsApps\Vendor.App_1.0_x64__abc\App.exe"
    assert any("Microsoft Store" in w for w in apps.app_warnings(store))
    upd = tmp_path / "Update.exe"
    upd.write_bytes(b"MZ")
    assert any("updater" in w for w in apps.app_warnings(str(upd)))
    plain = tmp_path / "plain.exe"
    plain.write_bytes(b"MZ")
    assert apps.app_warnings(str(plain)) == []


def test_lists_run_on_this_machine() -> None:
    """Smoke: the picker's lists never include Windows itself or duplicates."""
    for found in (apps.start_menu_apps(), apps.running_apps()):
        exes = [c.exe_path.lower() for c in found]
        assert len(exes) == len(set(exes))
        assert not any(e.endswith("\\explorer.exe") for e in exes)


def test_stub_exe_next_to_versioned_folders_is_resolved(tmp_path: Path) -> None:
    """Newer Discord shortcuts start a small Discord.exe stub in the top folder."""
    root = _squirrel(tmp_path)
    (root / "Discord.exe").write_bytes(b"MZ")  # the stub
    assert apps.real_exe(str(root / "Discord.exe")) == str(root / "app-1.0.10" / "Discord.exe")
    real = str(root / "app-1.0.9" / "Discord.exe")
    assert apps.real_exe(real) == real  # already the real program
    cand = apps.from_path(str(root / "Discord.exe"))
    assert cand is not None and cand.launch == str(root / "Discord.exe")


def test_console_programs_are_detected() -> None:
    windir = Path(__import__("os").environ.get("SystemRoot", r"C:\Windows"))
    assert apps.is_console_program(str(windir / "System32" / "cmd.exe"))
    assert not apps.is_console_program(str(windir / "System32" / "notepad.exe"))
    assert not apps.is_console_program(r"C:\nope\missing.exe")
