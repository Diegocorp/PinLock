"""Shared fixtures: a hidden Tk root and guard Apps with a fast test PIN ("1234").

Every Win32 call that would touch real windows or processes is mocked, so
the tests never hide, show or close anything on this machine.
"""

from __future__ import annotations

import tkinter as tk
from unittest import mock

import pytest

from pinlock import config as cfgmod
from pinlock import crypto, main, theme, watchdog, watcher

PIN = "1234"
COVER_EXE = r"C:\x\testapp.exe"
CLOSE_EXE = r"C:\y\closer.exe"


@pytest.fixture(autouse=True)
def fake_autostart(monkeypatch):
    """Never touch the real "start at sign-in" registry entry from a test."""
    state = {"cmd": None}
    monkeypatch.setattr(cfgmod, "get_autostart", lambda key_path=None: state["cmd"])
    monkeypatch.setattr(cfgmod, "set_autostart",
                        lambda enabled, *a, **k: state.update(cmd="x" if enabled else None))
    monkeypatch.setattr(cfgmod, "refresh_autostart", lambda key_path=None: None)
    monkeypatch.setattr(cfgmod, "autostart_active", lambda *a, **k: state["cmd"] is not None)
    monkeypatch.setattr(cfgmod, "startup_disabled", lambda *a, **k: False)
    return state


@pytest.fixture(autouse=True)
def no_theme(monkeypatch):
    """Tests use the default look unless they install the theme themselves."""
    monkeypatch.setattr(theme, "_current", None)


@pytest.fixture(autouse=True)
def no_spawn(monkeypatch):
    """Never start a real PinLock process (watchdog or guard) from a test."""
    spawn = mock.Mock(return_value=True)
    monkeypatch.setattr(watchdog, "spawn", spawn)
    return spawn


@pytest.fixture()
def root():
    r = tk.Tk()
    r.withdraw()
    yield r
    r.destroy()


@pytest.fixture(scope="session")
def record():
    return crypto.hash_pin(PIN, time_cost=1, memory_cost=64, parallelism=1)


@pytest.fixture()
def win32(monkeypatch):
    """Mock every window/process call the guard makes. Returns the mocks."""
    m = mock.Mock()
    m.running.return_value = {}
    m.app_windows.return_value = []
    m.hide_windows.side_effect = lambda hwnds: list(hwnds)
    m.is_visible.return_value = False
    m.owned_windows.return_value = []
    m.close_app.return_value = True
    m.window_pid.return_value = 0
    m.is_transient.return_value = False
    for name in ("app_windows", "hide_windows", "show_windows", "hide_window_async",
                 "is_visible", "owned_windows", "close_app", "window_pid", "launch_app",
                 "is_transient"):
        monkeypatch.setattr(main.watcher, name, getattr(m, name))
    monkeypatch.setattr(watcher.AppRegistry, "running", lambda self: m.running())
    return m


def make_app(root, record, tmp_path, monkeypatch, apps, **kw):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    cfg = cfgmod.Config(apps=apps, pin=record)
    a = main.App(root, cfg, crypto.PinGuard(record, cfg), **kw)
    a.quit = mock.Mock()  # type: ignore[method-assign]
    # Closing runs on a worker thread in real use; run it inline here.
    a._close_async = mock.Mock()  # type: ignore[method-assign]
    return a


@pytest.fixture()
def app(root, record, tmp_path, monkeypatch, win32):
    """One cover-mode app ("Test App")."""
    return make_app(root, record, tmp_path, monkeypatch,
                    [cfgmod.AppSpec(name="Test App", exe_path=COVER_EXE, lock_action="cover")])


@pytest.fixture()
def two(root, record, tmp_path, monkeypatch, win32):
    """A cover-mode app and a close-mode app."""
    return make_app(root, record, tmp_path, monkeypatch, [
        cfgmod.AppSpec(name="Test App", exe_path=COVER_EXE, lock_action="cover"),
        cfgmod.AppSpec(name="Closer", exe_path=CLOSE_EXE, lock_action="close"),
    ])


def key_of(exe: str) -> str:
    return watcher.app_key(exe)


def enter_pin(dialog, pin: str = PIN) -> None:
    dialog.panel.var.set(pin)
    dialog.panel.submit()
