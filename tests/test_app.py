"""The always-on guard (main.App), with every Win32 call mocked."""

from __future__ import annotations

from unittest import mock

from conftest import CLOSE_EXE, COVER_EXE, enter_pin, key_of, make_app
from pinlock import config as cfgmod
from pinlock import main, ui, watcher

A, B = key_of(COVER_EXE), key_of(CLOSE_EXE)  # cover app, close app


def reveal(app, key, hwnd):
    """What the show hook reports after hiding a locked app's new window."""
    app._handle_event(watcher.EVENT_APP_REVEALED, (key, hwnd))


# --- start ---------------------------------------------------------------------

def test_apps_start_locked(two):
    assert two.registry.is_locked(A) and two.registry.is_locked(B)
    assert not two.states[A].unlocked


def test_right_after_setup_apps_start_unlocked(root, record, tmp_path, monkeypatch, win32):
    a = make_app(root, record, tmp_path, monkeypatch,
                 [cfgmod.AppSpec(name="X", exe_path=COVER_EXE)], start_unlocked=True)
    assert not a.registry.is_locked(A)


def test_windows_hidden_by_a_killed_run_stay_hidden(root, record, tmp_path, monkeypatch, win32):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    cfgmod.save_hidden_windows([77])
    a = make_app(root, record, tmp_path, monkeypatch,
                 [cfgmod.AppSpec(name="X", exe_path=COVER_EXE, lock_action="cover")])
    win32.running.return_value = {A: {5}}
    win32.app_windows.side_effect = lambda pids, include_hidden=False: [77] if include_hidden else []
    a._scan()
    assert a.states[A].hidden == [77] and a.waiting == [A] and a.prompt is not None
    a.prompt.dismiss()


# --- unlocking -----------------------------------------------------------------

def test_revealed_window_asks_and_right_pin_unlocks(app, win32):
    reveal(app, A, 10)
    assert app.states[A].hidden == [10] and isinstance(app.prompt, ui.PinDialog)
    enter_pin(app.prompt)
    assert app.prompt is None and app.states[A].unlocked
    assert not app.registry.is_locked(A)
    win32.show_windows.assert_called_once_with([10])
    assert app.states[A].hidden == []


def test_unlock_releases_minimize_lock_before_showing(app, win32, monkeypatch):
    order = []
    monkeypatch.setattr(app.minimize, "release", lambda h: order.append(("release", list(h))))
    win32.show_windows.side_effect = lambda h: order.append(("show", list(h)))
    app.states[A].hidden = [3]
    app._unlock(A)
    assert order == [("release", [3]), ("show", [3])]


def test_unlock_works_even_if_state_file_fails(app, win32, monkeypatch):
    monkeypatch.setattr(main.cfgmod, "clear_hidden_windows", mock.Mock(side_effect=PermissionError))
    app.states[A].hidden = [1, 2]
    app._unlock(A)
    assert app.states[A].unlocked and app.states[A].hidden == []
    win32.show_windows.assert_called_once_with([1, 2])


def test_one_prompt_for_several_apps(two, win32):
    reveal(two, A, 10)
    first = two.prompt
    reveal(two, B, 20)
    assert two.prompt is first  # joined, not a second window
    assert "Test App and Closer are locked" in first.panel.prompt_label.cget("text")
    enter_pin(first)
    assert two.states[A].unlocked and two.states[B].unlocked


def test_close_mode_joining_makes_the_prompt_one_try(two, win32):
    reveal(two, A, 10)
    assert two.prompt.panel._on_wrong is None  # cover app alone: normal tries
    reveal(two, B, 20)
    assert two.prompt.panel._on_wrong is not None
    assert "A wrong PIN closes Closer" in two.prompt.panel.prompt_label.cget("text")
    two.prompt.dismiss()


def test_wrong_pin_closes_close_mode_apps_only(two, win32):
    reveal(two, A, 10)
    reveal(two, B, 20)
    enter_pin(two.prompt, "0000")
    assert two.prompt is None
    two._close_async.assert_called_once_with(B)
    assert two.states[A].hidden == [10]  # cover app: stays hidden, not closed


def test_cover_mode_wrong_pin_keeps_asking(app, win32):
    reveal(app, A, 10)
    enter_pin(app.prompt, "0000")
    assert app.prompt is not None and app._close_async.call_count == 0
    app.prompt._cancel()
    assert app.states[A].hidden == [10] and not app.states[A].unlocked


def test_closing_app_does_not_prompt(two, win32):
    """While an app is closed it may show a 'close all tabs?' box."""
    two._closing.add(B)
    reveal(two, B, 20)
    assert two.prompt is None and two.states[B].hidden == [20]


def test_open_from_tray_asks_first_then_starts(app, win32):
    app._on_tray(ui.TRAY_OPEN_PREFIX + A)
    assert "Enter your PIN to open Test App" in app.prompt.panel.prompt_label.cget("text")
    win32.launch_app.assert_not_called()
    enter_pin(app.prompt)
    win32.launch_app.assert_called_once_with(COVER_EXE, "")
    assert app.states[A].unlocked


def test_open_unlocked_app_starts_directly(app, win32):
    app.states[A].unlocked = True
    app._open(A)
    win32.launch_app.assert_called_once()
    assert app.prompt is None


# --- background scan -----------------------------------------------------------

def test_scan_hides_locked_apps_the_hook_missed(app, win32):
    win32.running.return_value = {A: {5}}
    win32.app_windows.return_value = [10, 11]
    app._scan()
    win32.hide_windows.assert_called_once_with([10, 11])
    assert app.states[A].hidden == [11, 10] and app.prompt is not None
    app.prompt.dismiss()


def test_scan_leaves_unlocked_apps_alone(app, win32):
    app.states[A].unlocked = True
    win32.running.return_value = {A: {5}}
    win32.app_windows.return_value = [10]
    app._scan()
    win32.hide_windows.assert_not_called()


def test_closed_app_is_locked_again(app, win32):
    app.states[A].unlocked = True
    app.registry.set_locked(A, False)
    win32.running.return_value = {A: {5}}
    app._scan()
    win32.running.return_value = {}
    app._scan()
    assert not app.states[A].unlocked and app.registry.is_locked(A)


def test_unlocked_app_gets_time_to_start(app, win32, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: clock[0])
    app._unlock(A)  # e.g. "Open" from the tray: the app is not running yet
    app._scan()
    assert app.states[A].unlocked
    clock[0] += app.START_GRACE_S + 1
    app._scan()
    assert not app.states[A].unlocked  # never started: locked again


def test_exited_app_leaves_the_prompt(two, win32):
    reveal(two, A, 10)
    reveal(two, B, 20)
    win32.running.return_value = {A: {5}}
    two.states[B].running = True
    two._scan()
    assert two.waiting == [A]
    assert "Closer" not in two.prompt.panel.prompt_label.cget("text")
    two.prompt.dismiss()


# --- re-hiding -----------------------------------------------------------------

def test_revealed_hidden_window_is_rehidden_and_prompts(app, win32):
    app.states[A].hidden = [5, 6]
    win32.is_visible.side_effect = lambda h: h == 6
    app._enforce_hidden()
    win32.hide_window_async.assert_called_once_with(6)
    assert app.waiting == [A]
    app.prompt.dismiss()


def test_dialogs_of_a_hidden_window_are_hidden_too(app, win32):
    """Restoring a locked window makes Windows show its dialogs again."""
    app.states[A].hidden = [5]
    win32.owned_windows.side_effect = lambda owners: [8] if 5 in owners else []
    win32.window_pid.return_value = 42  # same process as the owner
    app._enforce_hidden()
    win32.hide_window_async.assert_called_once_with(8)
    assert app.states[A].hidden == [8, 5]
    app.prompt.dismiss()


# --- full lock -----------------------------------------------------------------

def test_lock_closes_close_apps_and_covers_cover_apps(two, win32):
    for key in (A, B):
        two._unlock(key)
    win32.running.return_value = {A: {5}, B: {6}}
    win32.app_windows.side_effect = lambda pids, include_hidden=False: [10] if pids == {5} else [20]
    with mock.patch.object(main.ui, "CoverOverlay") as overlay:
        two.lock()
    assert two.registry.is_locked(A) and two.registry.is_locked(B)
    two._close_async.assert_called_once_with(B)
    assert two.states[A].hidden == [10] and two.states[B].hidden == [20]
    assert two.cover_keys == [A]
    assert overlay.call_args.kwargs["message"] == "Test App is locked."


def test_lock_without_open_apps_shows_no_cover(two, win32):
    with mock.patch.object(main.ui, "CoverOverlay") as overlay:
        two.lock()
    overlay.assert_not_called()
    two._close_async.assert_not_called()


def test_cover_unlock_shows_the_apps(two, win32):
    two.states[A].hidden = [10]
    two.cover_keys = [A]
    two.overlay = mock.Mock()
    two._cover_unlocked()
    assert two.overlay is None and two.states[A].unlocked
    win32.show_windows.assert_called_with([10])


def test_cover_close_button_closes_them(two, win32):
    two.cover_keys = [A]
    two.overlay = mock.Mock()
    two._cover_close()
    two._close_async.assert_called_once_with(A)


def test_lock_dismisses_open_prompt(app, win32):
    reveal(app, A, 10)
    dlg = app.prompt
    app.lock()
    assert app.prompt is None and not dlg.winfo_exists() and app.waiting == []
    assert app.states[A].hidden == [10]  # still hidden and locked


def test_lock_survives_a_broken_cover(two, win32):
    two._unlock(A)
    win32.running.return_value = {A: {5}}
    win32.app_windows.return_value = [10]
    with mock.patch.object(main.ui, "CoverOverlay", side_effect=RuntimeError("no display")):
        two.lock()
    assert two.overlay is None
    assert two.states[A].hidden == [10] and two.registry.is_locked(A)  # still hidden


# --- settings changes -----------------------------------------------------------

def test_removed_app_gets_its_windows_back(two, win32):
    two.states[B].hidden = [20]
    two.cfg.apps = two.cfg.apps[:1]
    two._sync_apps()
    assert B not in two.states
    win32.show_windows.assert_called_with([20])


def test_polls_rearm_after_exception(app, monkeypatch):
    after = mock.Mock()
    monkeypatch.setattr(app.root, "after", after)
    monkeypatch.setattr(app.idle, "check", mock.Mock(side_effect=RuntimeError))
    app._poll_idle()
    after.assert_called_once_with(app.IDLE_MS, app._poll_idle)


def test_self_test_passes_without_touching_anything(monkeypatch):
    monkeypatch.setattr(main, "_acquire_single_instance", mock.Mock(side_effect=AssertionError))
    assert main.main(["--self-test"]) == 0


def test_start_follows_app_update_to_new_folder(tmp_path, monkeypatch, record):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    (tmp_path / "Disc" / "app-1.0.10").mkdir(parents=True)
    (tmp_path / "Disc" / "app-1.0.10" / "Disc.exe").write_bytes(b"MZ")
    old_path = str(tmp_path / "Disc" / "app-1.0.9" / "Disc.exe")
    cfg = cfgmod.Config(apps=[cfgmod.AppSpec(name="Disc", exe_path=old_path)], pin=record)
    main._refresh_versioned_paths(cfg)
    assert cfg.apps[0].exe_path == str(tmp_path / "Disc" / "app-1.0.10" / "Disc.exe")
    assert cfgmod.load().apps[0].exe_path == cfg.apps[0].exe_path  # saved


# --- review fixes ----------------------------------------------------------------

def test_window_hidden_during_pin_check_is_given_back(app, win32):
    """Hidden by the hook while the PIN was checked, reported after the unlock."""
    app._unlock(A)
    win32.show_windows.reset_mock()
    reveal(app, A, 33)
    win32.show_windows.assert_called_once_with([33])
    assert app.prompt is None and app.states[A].hidden == []


def test_tooltips_and_popups_never_prompt_or_come_back(app, win32):
    win32.is_transient.return_value = True
    reveal(app, A, 44)
    assert app.prompt is None and app.states[A].hidden == []


def test_prompt_does_not_steal_focus_repeatedly(app, win32, monkeypatch):
    reveal(app, A, 10)
    front = mock.Mock()
    monkeypatch.setattr(app.prompt, "bring_to_front", front)
    app._request(A)
    app._request(A)
    front.assert_not_called()
    app.prompt.dismiss()


def test_window_that_will_not_hide_gets_covered(app, win32, monkeypatch):
    """E.g. the app runs as administrator: Windows blocks hiding it."""
    clock = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: clock[0])
    win32.running.return_value = {A: {5}}
    win32.app_windows.return_value = [10]
    app._scan()  # hides it (or tries to) and asks
    win32.is_visible.side_effect = lambda h: h == 10  # ...but it stays visible
    win32.app_windows.return_value = []
    clock[0] += app.UNHIDEABLE_AFTER_S + 0.1
    with mock.patch.object(main.ui, "CoverOverlay") as overlay,             mock.patch("pinlock.apps._process_elevated", lambda pid: pid is not None):
        app._scan()
    overlay.assert_called_once()
    assert app.cover_keys == [A] and A in app._warned_elevated
    app.prompt.dismiss()


def test_apps_added_unlocked_have_no_locked_gap(two):
    two.cfg.apps.append(cfgmod.AppSpec(name="New", exe_path=r"C:\z\new.exe"))
    two._sync_apps(unlocked_new=True)
    new = key_of(r"C:\z\new.exe")
    assert not two.registry.is_locked(new) and two.states[new].unlocked
    assert two.registry.is_locked(A)  # existing apps keep their state


# --- stage 3: Windows lock, start at sign-in ------------------------------------

def test_windows_lock_locks_every_app_once(app, monkeypatch):
    states = iter([False, True, True, False, True])
    monkeypatch.setattr(main.watcher, "session_locked", lambda: next(states))
    lock = mock.Mock()
    monkeypatch.setattr(app, "lock", lock)
    for _ in range(5):
        app._check_windows_lock()
    assert lock.call_count == 2  # on each change to locked, not while it stays locked


def test_windows_lock_can_be_turned_off(app, monkeypatch):
    app.cfg.lock_on_windows_lock = False
    monkeypatch.setattr(main.watcher, "session_locked", lambda: True)
    lock = mock.Mock()
    monkeypatch.setattr(app, "lock", lock)
    app._check_windows_lock()
    lock.assert_not_called()


def test_unknown_windows_lock_state_changes_nothing(app, monkeypatch):
    monkeypatch.setattr(main.watcher, "session_locked", lambda: None)
    lock = mock.Mock()
    monkeypatch.setattr(app, "lock", lock)
    app._check_windows_lock()
    lock.assert_not_called()


def test_second_start_at_sign_in_stays_quiet(monkeypatch):
    monkeypatch.setattr(main, "_set_dpi_awareness", lambda: None)
    monkeypatch.setattr(main, "_acquire_single_instance", lambda: None)  # already running
    signal = mock.Mock(return_value=True)
    monkeypatch.setattr(main, "_signal_running_instance", signal)
    assert main.main(["--startup"]) == 0
    signal.assert_not_called()  # no "nothing to unlock" box at every sign-in


def test_start_notification_fits_windows_limit():
    few = main._announce_text(["Mullvad Browser", "Discord"])
    assert "protecting Mullvad Browser and Discord." in few
    many = main._announce_text([f"Some quite long application name {i:02d}" for i in range(32)])
    assert len(many) <= main.NOTIFY_MAX and "more" in many
    huge = main._announce_text(["n" * 80] * 32)
    assert len(huge) <= main.NOTIFY_MAX


# --- added in the final review -------------------------------------------

def test_hotkey_idle_and_tray_each_lock_every_app(app, win32, monkeypatch):
    monkeypatch.setattr(app.root, "after", mock.Mock())  # don't re-arm the poll
    monkeypatch.setattr(main.watcher, "session_locked", lambda: False)
    monkeypatch.setattr(app.idle, "check", lambda: True)
    triggers = [lambda: app._handle_event(watcher.EVENT_HOTKEY, None),
                app._poll_idle,
                lambda: app._handle_event(main.EVENT_TRAY, ui.TRAY_LOCK)]
    for trigger in triggers:
        app._unlock(A)
        assert not app.registry.is_locked(A)
        trigger()
        assert app.registry.is_locked(A) and not app.states[A].unlocked


def test_wrong_pin_delay_survives_cancel_and_a_new_prompt(app, win32):
    """Cancelling and re-opening the prompt must not reset the lockout."""
    reveal(app, A, 10)
    for _ in range(3):
        enter_pin(app.prompt, "0000")
    assert app.cfg.failed_attempts == 3 and app.prompt.panel._locked
    app.prompt._cancel()
    reveal(app, A, 11)  # asks again with a fresh dialog
    assert app.prompt.panel._locked
    enter_pin(app.prompt)  # even the right PIN is refused while locked out
    assert app.prompt is not None and not app.states[A].unlocked
    assert app.states[A].hidden == [11, 10]
    app.prompt.dismiss()


def test_closing_a_one_try_prompt_window_closes_the_app(two, win32):
    """The window's X (WM_DELETE_WINDOW) counts as a failed one-try unlock."""
    reveal(two, B, 20)
    dlg = two.prompt
    assert dlg.panel._on_wrong is not None
    assert dlg.panel.cancel_btn.cget("text") == "Close Closer"
    dlg.tk.call(dlg.protocol("WM_DELETE_WINDOW"))
    assert two.prompt is None and not dlg.winfo_exists()
    two._close_async.assert_called_once_with(B)
    assert not two.states[B].unlocked and two.registry.is_locked(B)


def test_hidden_windows_are_recorded_until_unlock(app, win32):
    """A killed PinLock must be able to find the windows it hid."""
    reveal(app, A, 10)
    reveal(app, A, 11)
    assert cfgmod.load_hidden_windows() == [11, 10]
    enter_pin(app.prompt)
    assert cfgmod.load_hidden_windows() == []
    assert not cfgmod.hidden_state_path().exists()


def test_quit_restores_windows_only_after_the_hooks_stop(app, win32, monkeypatch):
    order = []
    app.thread = mock.Mock()
    app.thread.stop.side_effect = lambda: order.append("stop")
    win32.show_windows.side_effect = lambda h: order.append(("show", list(h)))
    win32.running.return_value = {A: {5}}  # still running: the scan keeps its state
    monkeypatch.setattr(main.ui, "Tray", mock.Mock())
    monkeypatch.setattr(main.messagebox, "showwarning", mock.Mock())
    monkeypatch.setattr(app.idle, "check", lambda: False)
    monkeypatch.setattr(main.watcher, "session_locked", lambda: False)
    reveal(app, A, 7)
    app.prompt.dismiss()
    app.prompt = None
    assert cfgmod.load_hidden_windows() == [7]
    app._quitting = True  # what a correct Quit PIN sets before root.quit()
    app.root.after(50, app.root.quit)
    assert app.run() == 0
    assert order == ["stop", ("show", [7])]
    assert app.states[A].hidden == [] and cfgmod.load_hidden_windows() == []
    main.ui.Tray.return_value.stop.assert_called_once()


def test_unreadable_settings_never_offer_a_fresh_setup(root, tmp_path, monkeypatch):
    """A new setup would let whoever is at the keyboard choose a new PIN."""
    monkeypatch.setenv("APPDATA", str(tmp_path))
    path = cfgmod.config_path()
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(main.messagebox, "showerror", mock.Mock())
    monkeypatch.setattr(main.ui, "run_setup", mock.Mock(side_effect=AssertionError))
    monkeypatch.setattr(main, "App", mock.Mock(side_effect=AssertionError))
    assert main.run(root) == 1
    main.messagebox.showerror.assert_called_once()
    assert path.read_text(encoding="utf-8") == "{not json"  # left for the user


def test_cover_close_button_asks_apps_that_waited_with_one_try(two, win32):
    two.overlay = mock.Mock()
    two.cover_keys = [A]
    reveal(two, B, 20)  # a close-mode app shows a window while the screen is covered
    assert two.prompt is None and two.waiting == [B]
    two._cover_close()
    two._close_async.assert_called_once_with(A)
    assert isinstance(two.prompt, ui.PinDialog) and two.waiting == [B]
    assert two.prompt.panel._on_wrong is not None
    assert "A wrong PIN closes Closer" in two.prompt.panel.prompt_label.cget("text")
    enter_pin(two.prompt, "0000")
    assert two._close_async.call_args_list == [mock.call(A), mock.call(B)]


# --- final review fixes ------------------------------------------------------------

def _open_windows(win32, monkeypatch, windows, minimized=()):
    win32.app_windows.side_effect = lambda pids, include_hidden=False, main_only=False: list(windows)
    monkeypatch.setattr(main.watcher, "is_minimized", lambda h: h in minimized)


def test_app_closed_to_the_tray_locks_again(app, win32, monkeypatch):
    """Discord/Signal/Telegram keep running after X: that still locks them."""
    clock = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: clock[0])
    app._unlock(A)
    win32.running.return_value = {A: {5}}
    _open_windows(win32, monkeypatch, [10])
    app._scan()
    assert app.states[A].unlocked
    _open_windows(win32, monkeypatch, [])  # window closed, process still running
    app._scan()
    clock[0] += app.RELOCK_AFTER_S + 0.1
    app._scan()
    assert not app.states[A].unlocked and app.registry.is_locked(A)


def test_minimizing_the_last_window_locks_the_app(app, win32, monkeypatch):
    """Otherwise starting the app again would open a new window without a PIN."""
    clock = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: clock[0])
    app._unlock(A)
    win32.running.return_value = {A: {5}}
    _open_windows(win32, monkeypatch, [10])
    app._scan()
    _open_windows(win32, monkeypatch, [10], minimized={10})
    app._scan()
    clock[0] += app.RELOCK_AFTER_S + 0.1
    app._scan()
    assert app.registry.is_locked(A)
    win32.hide_windows.assert_not_called()  # a locked minimized window stays on the taskbar...


def test_minimized_window_keeps_its_taskbar_button_when_app_relocks(app, win32, monkeypatch):
    monkeypatch.setattr(app.minimize, "pending", lambda: {10: A})
    win32.running.return_value = {A: {5}}
    _open_windows(win32, monkeypatch, [10], minimized={10})
    app._scan()  # app is locked; its minimize-locked window must not be hidden
    win32.hide_windows.assert_called_once_with([])


def test_app_that_never_showed_a_window_is_not_relocked(app, win32, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: clock[0])
    app._unlock(A)
    win32.running.return_value = {A: {5}}
    _open_windows(win32, monkeypatch, [])
    for _ in range(3):
        app._scan()
        clock[0] += app.RELOCK_AFTER_S
    assert app.states[A].unlocked  # still starting up (e.g. splash, slow launch)


def test_same_app_twice_after_an_update_does_not_crash_start(tmp_path, monkeypatch, record):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    new = tmp_path / "Disc" / "app-1.0.10"
    new.mkdir(parents=True)
    (new / "Disc.exe").write_bytes(b"MZ")
    old = str(tmp_path / "Disc" / "app-1.0.9" / "Disc.exe")  # folder removed by the update
    cfg = cfgmod.Config(apps=[cfgmod.AppSpec(name="Disc", exe_path=str(new / "Disc.exe")),
                              cfgmod.AppSpec(name="Disc (old)", exe_path=old)], pin=record)
    main._refresh_versioned_paths(cfg)
    assert [a.name for a in cfg.apps] == ["Disc"]
    assert [a.name for a in cfgmod.load().apps] == ["Disc"]


def test_persist_never_raises_on_an_invalid_config(record, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    cfg = cfgmod.Config(apps=[], pin=record)  # invalid: no apps
    main._persist(cfg)  # logged, not raised (it runs during PIN attempts)
