"""App state machine with every Win32 call mocked (no real windows are touched)."""

from __future__ import annotations

from unittest import mock

from mullvad_locker import crypto, main


def test_unlock_resets_state_even_if_state_file_fails(app, monkeypatch):
    app.locked = True
    app.hidden = [1, 2]
    monkeypatch.setattr(main.watcher, "show_windows", mock.Mock())
    monkeypatch.setattr(main.cfgmod, "clear_hidden_windows", mock.Mock(side_effect=PermissionError))
    app._unlocked()
    assert app.locked is False and app.hidden == []
    main.watcher.show_windows.assert_called_once_with([1, 2])


def test_lock_fails_closed_when_cover_breaks(app, monkeypatch):
    monkeypatch.setattr(main.watcher, "find_browser_pids", mock.Mock(side_effect=OSError("boom")))
    close = mock.Mock(side_effect=OSError("also boom"))
    monkeypatch.setattr(main.watcher, "close_browser", close)
    app.lock()
    close.assert_called_once()
    app.quit.assert_called_once()


def test_close_mode_quits_after_closing(app, monkeypatch):
    app.cfg.lock_action = "close"
    monkeypatch.setattr(main.watcher, "close_browser", mock.Mock(return_value=True))
    app.lock()
    app.quit.assert_called_once()
    assert app.overlay is None


def test_close_mode_falls_back_to_cover(app, monkeypatch):
    app.cfg.lock_action = "close"
    monkeypatch.setattr(main.watcher, "close_browser", mock.Mock(return_value=False))
    cover = mock.Mock()
    monkeypatch.setattr(app, "_cover", cover)
    app.lock()
    cover.assert_called_once()
    app.quit.assert_not_called()


def test_lock_is_not_reentrant(app, monkeypatch):
    cover = mock.Mock()
    monkeypatch.setattr(app, "_cover", cover)
    app.lock()
    app.lock()
    cover.assert_called_once()


def test_polls_rearm_after_exception(app, monkeypatch):
    after = mock.Mock()
    monkeypatch.setattr(app.root, "after", after)
    monkeypatch.setattr(app.idle, "check", mock.Mock(side_effect=RuntimeError))
    app._poll_idle()
    after.assert_called_once_with(app.IDLE_MS, app._poll_idle)


def test_browser_exit_needs_confirmation(app, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(app.root, "after", mock.Mock())
    app._seen_browser = True
    monkeypatch.setattr(main.watcher, "find_browser_pids", mock.Mock(return_value=set()))
    app._poll_browser()
    app.quit.assert_not_called()  # a single empty poll (e.g. a restart) is not an exit
    clock[0] += app.EXIT_CONFIRM_S
    app._poll_browser()
    app.quit.assert_called_once()


def test_browser_returning_cancels_exit(app, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(app.root, "after", mock.Mock())
    app._seen_browser = True
    pids = mock.Mock(return_value=set())
    monkeypatch.setattr(main.watcher, "find_browser_pids", pids)
    app._poll_browser()
    pids.return_value = {42}
    clock[0] += 5
    app._poll_browser()
    pids.return_value = set()
    clock[0] += 5
    app._poll_browser()
    app.quit.assert_not_called()


def test_revealed_hidden_window_is_rehidden_and_prompts(app, monkeypatch):
    app.hidden = [5, 6]
    monkeypatch.setattr(main.watcher, "is_visible", lambda h: h == 6)
    hide = mock.Mock()
    monkeypatch.setattr(main.watcher, "hide_window_async", hide)
    ask = mock.Mock()
    monkeypatch.setattr(app, "_ask_pin", ask)
    app._enforce_hidden()
    hide.assert_called_once_with(6)
    ask.assert_called_once_with(close_on_fail=False)  # fixture is cover mode


def test_restore_releases_windows_before_showing(app, monkeypatch):
    order = []
    monkeypatch.setattr(app.minimize, "release", lambda h: order.append(("release", list(h))))
    monkeypatch.setattr(main.watcher, "show_windows", lambda h: order.append(("show", list(h))))
    app.hidden = [3]
    app._restore_hidden()
    assert order == [("release", [3]), ("show", [3])]


def test_self_test_passes_without_touching_anything(monkeypatch):
    monkeypatch.setattr(main, "_acquire_single_instance", mock.Mock(side_effect=AssertionError))
    assert main.main(["--self-test"]) == 0
