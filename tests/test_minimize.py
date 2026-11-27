"""Hook-thread logic: AppRegistry, ShowGuard and MinimizeGuard."""

from __future__ import annotations

import os
from unittest import mock

from pinlock import watcher

KEY = watcher.app_key(r"C:\x\app.exe")


class FakeRegistry:
    def __init__(self, apps: dict[int, str], locked: set[str] = frozenset()) -> None:
        self.apps, self.locked = apps, set(locked)

    def app_of_window(self, hwnd: int) -> str | None:
        return self.apps.get(hwnd)

    def is_locked(self, key: str) -> bool:
        return key in self.locked


def make(mode: str, locked: bool = False):
    hide, posted = mock.Mock(), []
    reg = FakeRegistry({10: KEY, 20: KEY}, {KEY} if locked else set())
    g = watcher.MinimizeGuard(reg, mode_of=lambda k: mode, hide=hide, post=posted.append)
    return g, hide, posted


def main_windows(monkeypatch):
    monkeypatch.setattr(watcher, "is_main_window", lambda h: True)


# --- MinimizeGuard -----------------------------------------------------------------

def test_close_mode_locks_on_minimize_and_hides_on_restore(monkeypatch) -> None:
    main_windows(monkeypatch)
    g, hide, posted = make("close")
    g.on_minimize_start(10)
    hide.assert_not_called()  # stays minimized with its taskbar button
    assert g.pending() == {10: KEY} and posted == []
    g.on_minimize_end(10)
    hide.assert_called_once_with(10)
    assert posted == [(watcher.EVENT_RESTORE_ATTEMPT, (KEY, 10))]
    assert g.pending() == {}


def test_restore_without_minimize_lock_is_ignored(monkeypatch) -> None:
    main_windows(monkeypatch)
    g, hide, posted = make("close")
    g.on_minimize_end(10)  # e.g. our own SW_RESTORE after a correct PIN
    hide.assert_not_called()
    assert posted == []


def test_cover_mode_hides_on_minimize(monkeypatch) -> None:
    main_windows(monkeypatch)
    g, hide, posted = make("cover")
    g.on_minimize_start(20)
    hide.assert_called_once_with(20)
    assert posted == [(watcher.EVENT_HIDDEN_ON_MINIMIZE, (KEY, 20))]


def test_cover_mode_rehides_if_restored_without_pin(monkeypatch) -> None:
    main_windows(monkeypatch)
    g, hide, posted = make("cover")
    g.on_minimize_start(20)
    g.on_minimize_end(20)
    assert hide.call_count == 2
    assert posted[-1] == (watcher.EVENT_RESTORE_ATTEMPT, (KEY, 20))


def test_released_windows_restore_freely(monkeypatch) -> None:
    main_windows(monkeypatch)
    for mode in ("close", "cover"):
        g, hide, posted = make(mode)
        g.on_minimize_start(10)
        g.release([10])  # correct PIN entered, PinLock shows it
        hide.reset_mock()
        posted.clear()
        g.on_minimize_end(10)
        hide.assert_not_called()
        assert posted == []


def test_other_programs_and_owned_windows_ignored(monkeypatch) -> None:
    g, hide, posted = make("cover")
    monkeypatch.setattr(watcher, "is_main_window", lambda h: True)
    g.on_minimize_start(99)  # not a protected app
    monkeypatch.setattr(watcher, "is_main_window", lambda h: False)
    g.on_minimize_start(10)  # a dialog of the app
    hide.assert_not_called()
    assert posted == [] and g.pending() == {}


def test_locked_app_minimize_is_ignored(monkeypatch) -> None:
    main_windows(monkeypatch)
    g, hide, posted = make("cover", locked=True)
    g.on_minimize_start(10)
    assert g.pending() == {} and posted == []


def test_disabled_guard_does_nothing(monkeypatch) -> None:
    main_windows(monkeypatch)
    g, hide, posted = make("cover")
    g.enabled = False
    g.on_minimize_start(10)
    hide.assert_not_called()


def test_forget_app_drops_its_pending_windows(monkeypatch) -> None:
    main_windows(monkeypatch)
    g, hide, posted = make("close")
    g.on_minimize_start(10)
    g.forget_app(KEY)
    assert g.pending() == {}


# --- ShowGuard ------------------------------------------------------------------------

def show_guard(monkeypatch, locked: bool, *, top=True, visible=True, area=True, cls="Main"):
    monkeypatch.setattr(watcher, "is_top_level", lambda h: top)
    monkeypatch.setattr(watcher.user32, "IsWindowVisible", lambda h: visible)
    monkeypatch.setattr(watcher, "_has_area", lambda h: area)
    monkeypatch.setattr(watcher, "window_class", lambda h: cls)
    hide, posted = mock.Mock(), []
    reg = FakeRegistry({10: KEY}, {KEY} if locked else set())
    return watcher.ShowGuard(reg, hide=hide, post=posted.append), hide, posted


def test_locked_app_window_is_hidden_when_it_appears(monkeypatch) -> None:
    g, hide, posted = show_guard(monkeypatch, locked=True)
    g.on_show(10)
    hide.assert_called_once_with(10)
    assert posted == [(watcher.EVENT_APP_REVEALED, (KEY, 10))]


def test_unlocked_or_unprotected_windows_are_left_alone(monkeypatch) -> None:
    g, hide, posted = show_guard(monkeypatch, locked=False)
    g.on_show(10)
    g2, hide2, posted2 = show_guard(monkeypatch, locked=True)
    g2.on_show(99)  # another program
    hide.assert_not_called()
    hide2.assert_not_called()


def test_child_tiny_and_popup_windows_are_ignored(monkeypatch) -> None:
    for kw in ({"top": False}, {"visible": False}, {"area": False}, {"cls": "tooltips_class32"}):
        g, hide, posted = show_guard(monkeypatch, locked=True, **kw)
        g.on_show(10)
        hide.assert_not_called()


# --- AppRegistry -----------------------------------------------------------------------

def test_new_apps_start_locked_and_known_apps_keep_state() -> None:
    reg = watcher.AppRegistry()
    a, = reg.set_apps([r"C:\x\a.exe"])
    reg.set_locked(a, False)
    a2, b = reg.set_apps([r"C:\x\a.exe", r"C:\x\b.exe"])
    assert a2 == a and not reg.is_locked(a) and reg.is_locked(b)
    reg.set_apps([r"C:\x\b.exe"])
    assert reg.keys() == [b]
    reg.set_locked(a, False)  # no longer protected: ignored
    assert reg.keys() == [b]


def test_registry_matches_by_program_path(monkeypatch) -> None:
    reg = watcher.AppRegistry()
    key, = reg.set_apps([r"C:\u\Discord\app-1.0.9\Discord.exe"])
    images = {1: r"C:\u\Discord\app-1.0.10\Discord.exe",  # updated: same app
              2: r"C:\other\Discord.exe",                 # same name, other program
              3: r"C:\x\notepad.exe"}
    monkeypatch.setattr(watcher, "process_image_path", images.get)
    assert reg.app_of_pid(1) == key
    assert reg.app_of_pid(2) is None and reg.app_of_pid(3) is None and reg.app_of_pid(0) is None


def test_registry_finds_running_programs_for_real() -> None:
    """Protect this very Python interpreter: the scan must find this process."""
    reg = watcher.AppRegistry()
    me = watcher.process_image_path(os.getpid())  # (a venv's python.exe is only a launcher)
    assert me
    key, = reg.set_apps([me])
    found = reg.running()
    assert os.getpid() in found.get(key, set())
    assert watcher.AppRegistry().running() == {}
