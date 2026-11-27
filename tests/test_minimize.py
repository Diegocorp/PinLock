from __future__ import annotations

from unittest import mock

from mullvad_locker import watcher


def make(mode: str, browser: set[int] = {10, 20}):  # noqa: B006
    hide, posted = mock.Mock(), []
    g = watcher.MinimizeGuard(lambda h: h in browser, hide=hide, post=posted.append, mode=mode)
    return g, hide, posted


def test_close_mode_locks_on_minimize_and_hides_on_restore() -> None:
    g, hide, posted = make("close")
    g.on_minimize_start(10)
    hide.assert_not_called()  # stays minimized with its taskbar button
    assert g.pending() == {10} and posted == []
    g.on_minimize_end(10)
    hide.assert_called_once_with(10)
    assert posted == [(watcher.EVENT_RESTORE_ATTEMPT, 10)]
    assert g.pending() == set()


def test_close_mode_ignores_unlocked_restore() -> None:
    g, hide, posted = make("close")
    g.on_minimize_end(10)  # e.g. our own SW_RESTORE after a correct PIN
    hide.assert_not_called()
    assert posted == []


def test_cover_mode_hides_on_minimize() -> None:
    g, hide, posted = make("cover")
    g.on_minimize_start(20)
    hide.assert_called_once_with(20)
    assert posted == [(watcher.EVENT_HIDDEN_ON_MINIMIZE, 20)]


def test_cover_mode_rehides_if_restored_without_pin() -> None:
    """E.g. Mullvad restoring its own hidden window to open a link."""
    g, hide, posted = make("cover")
    g.on_minimize_start(20)
    g.on_minimize_end(20)
    assert hide.call_count == 2
    assert posted[-1] == (watcher.EVENT_RESTORE_ATTEMPT, 20)


def test_released_windows_restore_freely() -> None:
    for mode in ("close", "cover"):
        g, hide, posted = make(mode)
        g.on_minimize_start(10)
        g.release([10])  # correct PIN entered, launcher shows it
        hide.reset_mock()
        posted.clear()
        g.on_minimize_end(10)
        hide.assert_not_called()
        assert posted == []


def test_other_windows_ignored() -> None:
    for mode in ("close", "cover"):
        g, hide, posted = make(mode)
        g.on_minimize_start(99)
        g.on_minimize_end(99)
        hide.assert_not_called()
        assert posted == [] and g.pending() == set()


def test_disabled_guard_does_nothing() -> None:
    g, hide, posted = make("cover")
    g.enabled = False
    g.on_minimize_start(10)
    hide.assert_not_called()


def test_multiple_windows_tracked_separately() -> None:
    g, hide, posted = make("close")
    g.on_minimize_start(10)
    g.on_minimize_start(20)
    g.on_minimize_end(20)
    assert g.pending() == {10}
    assert posted == [(watcher.EVENT_RESTORE_ATTEMPT, 20)]


def test_browser_matcher_checks_image_every_time(monkeypatch) -> None:
    """No PID cache: a reused PID (e.g. Firefox) must not inherit a stale answer."""
    monkeypatch.setattr(watcher, "window_class", lambda h: watcher.BROWSER_WINDOW_CLASS)
    monkeypatch.setattr(watcher.user32, "GetWindow", lambda h, flag: 0)
    monkeypatch.setattr(watcher, "window_pid", lambda h: 7)
    image = mock.Mock(return_value=r"C:\x\mullvadbrowser.exe")
    monkeypatch.setattr(watcher, "process_image_path", image)
    m = watcher.BrowserMatcher(r"C:\x\mullvadbrowser.exe")
    assert m(1)
    image.return_value = r"C:\Program Files\Mozilla Firefox\firefox.exe"
    assert not m(1)


def test_browser_matcher_rejects_other_class(monkeypatch) -> None:
    monkeypatch.setattr(watcher, "window_class", lambda h: "Notepad")
    assert not watcher.BrowserMatcher(r"C:\x\mullvadbrowser.exe")(1)
