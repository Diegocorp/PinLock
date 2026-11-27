"""Tray actions, PIN-gated Settings/Quit, applying settings live."""

from __future__ import annotations

import queue
import threading
import time
from unittest import mock

import pytest

from conftest import CLOSE_EXE, COVER_EXE, key_of
from pinlock import config as cfgmod
from pinlock import crypto, main, ui, watcher

A = key_of(COVER_EXE)

TEST_RECORD = crypto.hash_pin("5678", time_cost=1, memory_cost=64, parallelism=1)


def settings(**over: object) -> ui.SetupResult:
    apps = over.pop("apps", None) or [cfgmod.AppSpec(
        name="Test App", exe_path=COVER_EXE, lock_action=str(over.pop("lock_action", "close")))]
    base = dict(pin=None, pin_kind="numeric", apps=apps, idle_timeout_s=600, hotkey="Ctrl+Alt+K")
    base.update(over)
    return ui.SetupResult(**base)  # type: ignore[arg-type]


@pytest.fixture()
def live(app, monkeypatch):
    """App whose event thread is a mock and whose saves succeed."""
    app.thread = mock.Mock()
    app._start_tray = mock.Mock()  # type: ignore[method-assign]
    monkeypatch.setattr(main.cfgmod, "save", mock.Mock())
    monkeypatch.setattr(main.crypto, "hash_pin", mock.Mock(return_value=TEST_RECORD))
    return app


def test_settings_apply_without_restart(live):
    live._settings_done(settings(pin="5678"))
    assert live.idle.timeout_s == 600
    assert live._mode_of(A) == "close"
    live.thread.set_hotkey.assert_called_once_with(cfgmod.parse_hotkey("Ctrl+Alt+K"))
    assert live.guard.attempt("5678").ok
    assert not live.guard.attempt("1234").ok
    main.cfgmod.save.assert_called_once()


def test_unchanged_hotkey_is_not_reregistered(live):
    live._settings_done(settings(hotkey=live.cfg.hotkey))
    live.thread.set_hotkey.assert_not_called()


def test_settings_save_failure_changes_nothing(live, monkeypatch):
    monkeypatch.setattr(main.cfgmod, "save", mock.Mock(side_effect=PermissionError("denied")))
    monkeypatch.setattr(main.messagebox, "showerror", mock.Mock())
    before = cfgmod.to_dict(live.cfg)
    live._settings_done(settings(pin="5678"))
    assert cfgmod.to_dict(live.cfg) == before
    assert live.guard.attempt("1234").ok  # old PIN still in force
    assert live._mode_of(A) == "cover" and live.idle.timeout_s == before["idle_timeout_s"]
    main.messagebox.showerror.assert_called_once()


def test_added_app_is_protected_at_once_and_tray_rebuilt(live):
    extra = cfgmod.AppSpec(name="Closer", exe_path=CLOSE_EXE, lock_action="close")
    live._settings_done(settings(apps=[live.cfg.apps[0], extra]))
    key = key_of(CLOSE_EXE)
    assert key in live.states and live.registry.keys() == [A, key]
    # Added from Settings (PIN just entered): if it is open now it stays usable.
    assert live.states[key].unlocked
    live._start_tray.assert_called_once()
    assert live.registry.is_locked(A)  # existing app keeps its state


def test_settings_and_quit_need_pin(live, monkeypatch):
    for action in (ui.TRAY_SETTINGS, ui.TRAY_QUIT):
        live._on_tray(action)
        assert isinstance(live.task, ui.PinDialog)
        live.task.panel.var.set("0000")
        live.task.panel.submit()  # wrong PIN: dialog stays, nothing happens
        assert isinstance(live.task, ui.PinDialog)
        live.task.dismiss()
        live.task = None
    live.quit.assert_not_called()


def test_quit_with_pin_restores_hidden_windows(live, win32):
    shown = win32.show_windows
    live.states[A].hidden = [7]
    live._on_tray(ui.TRAY_QUIT)
    # A window hidden at the last moment, only reported in a queued event:
    live.events.put((watcher.EVENT_APP_REVEALED, (A, 8)))
    live.task.panel.var.set("1234")
    live.task.panel.submit()
    live.quit.assert_called_once()
    assert live._quitting
    live.thread.stop.assert_called_once()  # hooks gone before the windows come back
    shown.assert_called_once_with([8, 7])
    assert live.states[A].hidden == []
    live.lock()  # nothing is guarded any more, even if a modal box delays the exit
    assert live.states[A].hidden == []


def test_settings_pin_opens_settings_dialog(live):
    live._on_tray(ui.TRAY_SETTINGS)
    live.task.panel.var.set("1234")
    live.task.panel.submit()
    assert isinstance(live.task, ui.SetupDialog)
    live.task.dismiss()


def test_second_click_reuses_open_dialog(live):
    live._on_tray(ui.TRAY_SETTINGS)
    first = live.task
    live._on_tray(ui.TRAY_QUIT)
    assert live.task is first
    first.dismiss()


def test_lock_closes_tray_dialogs(live):
    live._on_tray(ui.TRAY_SETTINGS)
    dlg = live.task
    live._on_tray(ui.TRAY_LOCK)
    assert live.task is None and not dlg.winfo_exists()


def test_settings_while_locked_focuses_cover(live):
    live.overlay = mock.Mock()
    live._on_tray(ui.TRAY_SETTINGS)
    live.overlay.focus.assert_called_once()
    assert live.task is None


def test_pin_kind_change_requires_new_pin(root):
    dlg = ui.SetupDialog(root, ui.SetupDefaults(), pin_required=False)
    dlg.kind_var.set("password")
    assert dlg._collect() == "Enter a new PIN to change the PIN type."
    dlg.dismiss()


def test_setup_needs_at_least_one_app(root):
    dlg = ui.SetupDialog(root, ui.SetupDefaults())
    dlg.pin_var.set("1234")
    dlg.pin2_var.set("1234")
    assert dlg._collect() == "Add at least one app to protect."
    dlg.dismiss()


def test_setup_lists_apps_and_removes_them(root, tmp_path):
    exe = tmp_path / "a.exe"
    exe.write_bytes(b"MZ")
    apps = (cfgmod.AppSpec(name="A", exe_path=str(exe), lock_action="cover"),)
    dlg = ui.SetupDialog(root, ui.SetupDefaults(apps=apps), pin_required=False)
    assert dlg.tree.item("0", "text") == "A"
    assert dlg.tree.item("0", "values")[0] == "Cover the screen"
    res = dlg._collect()
    assert isinstance(res, ui.SetupResult) and res.apps == list(apps)
    dlg.tree.selection_set("0")
    dlg._remove()
    assert dlg.apps == [] and not dlg.tree.get_children()
    dlg.dismiss()


def test_setup_rejects_duplicate_apps(root, tmp_path):
    exe = tmp_path / "a.exe"
    exe.write_bytes(b"MZ")
    dlg = ui.SetupDialog(root, ui.SetupDefaults(
        apps=(cfgmod.AppSpec(name="A", exe_path=str(exe)),)), pin_required=False)
    assert dlg._duplicate(cfgmod.AppSpec(name="Again", exe_path=str(exe).upper()), None)
    assert not dlg._duplicate(cfgmod.AppSpec(name="A", exe_path=str(exe)), 0)  # itself
    dlg.dismiss()


def test_tray_icon_image():
    img = ui.make_icon(64)
    assert img.size == (64, 64) and img.mode == "RGBA"


def test_tray_menu_posts_actions():
    posted: list[str] = []
    tray = ui.Tray(post=posted.append, apps=[("k1", "Mullvad Browser"), ("k2", "R&D Notes")])
    items = list(tray._icon.menu.items)
    texts = [i.text for i in items if i.text != "- - - -"]
    assert texts == ["Unlock…", "Open", "Lock now", "Settings…", "Quit PinLock…"]
    items[2](tray._icon)
    sub = list(items[1].submenu.items)
    assert [i.text for i in sub] == ["Mullvad Browser", "R&&D Notes"]
    sub[0](tray._icon)
    assert posted == [ui.TRAY_LOCK, ui.TRAY_OPEN_PREFIX + "k1"]


def test_tray_open_menu_disabled_without_apps():
    tray = ui.Tray(post=lambda a: None)
    assert not list(tray._icon.menu.items)[1].enabled


# A combination nobody uses, so the real registration cannot clash.
MODS = cfgmod.MOD_CONTROL | cfgmod.MOD_ALT | cfgmod.MOD_SHIFT
VK_F22, VK_F23 = 0x85, 0x86


def _taken(vk: int) -> bool:
    """True if another thread already holds MODS+vk."""
    result: list[bool] = []

    def probe() -> None:
        ok = watcher.user32.RegisterHotKey(None, 99, MODS, vk)
        if ok:
            watcher.user32.UnregisterHotKey(None, 99)
        result.append(not ok)

    t = threading.Thread(target=probe)
    t.start()
    t.join()
    return result[0]


def test_event_thread_reregisters_hotkey():
    events: queue.Queue = queue.Queue()
    t = watcher.EventThread(events, (MODS, VK_F22))
    t.start_and_wait()
    try:
        assert _taken(VK_F22)
        t.set_hotkey((MODS, VK_F23))
        deadline = time.monotonic() + 2
        while _taken(VK_F22) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not _taken(VK_F22) and _taken(VK_F23)
        assert events.empty()
    finally:
        t.stop()
    assert not _taken(VK_F23)


def test_close_mode_tray_pin_with_locked_window_fails_closed(live, monkeypatch):
    """Close mode + a locked (minimized) window: the tray PIN gets one try too."""
    live.cfg.apps[0].lock_action = "close"
    monkeypatch.setattr(live.minimize, "pending", lambda: {10: A})
    for action in (ui.TRAY_SETTINGS, ui.TRAY_QUIT):
        live._on_tray(action)
        live.task.panel.var.set("0000")
        live.task.panel.submit()
        assert live.task is None
    assert live._close_async.call_args_list == [mock.call(A), mock.call(A)]


def test_close_mode_tray_cancel_with_hidden_window_fails_closed(live, monkeypatch):
    live.cfg.apps[0].lock_action = "close"
    live.states[A].hidden = [5]
    live._on_tray(ui.TRAY_SETTINGS)
    live.task._cancel()
    live._close_async.assert_called_once_with(A)


def test_tray_settings_waits_for_open_unlock_prompt(live):
    live.prompt = mock.Mock()
    live._on_tray(ui.TRAY_QUIT)
    live.prompt.bring_to_front.assert_called_once()
    assert live.task is None


def test_cover_mode_tray_wrong_pin_keeps_app(live, monkeypatch):
    live.states[A].hidden = [5]  # fixture is cover mode
    live._on_tray(ui.TRAY_QUIT)
    live.task.panel.var.set("0000")
    live.task.panel.submit()
    assert isinstance(live.task, ui.PinDialog)
    live._close_async.assert_not_called()
    live.task.dismiss()


def test_polls_run_even_if_tray_fails(app, monkeypatch):
    monkeypatch.setattr(main.ui, "Tray", mock.Mock(side_effect=ImportError("no pystray")))
    monkeypatch.setattr(app.thread, "start_and_wait", mock.Mock())
    monkeypatch.setattr(app.thread, "stop", mock.Mock())
    pending: list[int] = []

    def warning(*_a, **_k):  # while the (modal) warning is up, the polls must be armed
        pending.append(len(app.root.tk.splitlist(app.root.tk.call("after", "info"))))
        app.root.quit()

    monkeypatch.setattr(main.messagebox, "showwarning", warning)
    app.run()
    assert pending and pending[0] >= 3


def test_settings_turn_start_at_sign_in_on_and_off(live, fake_autostart):
    live._settings_done(settings(start_at_login=True))
    assert fake_autostart["cmd"] is not None
    live._settings_done(settings(start_at_login=False))
    assert fake_autostart["cmd"] is None


def test_settings_toggle_windows_lock(live):
    live._settings_done(settings(lock_on_windows_lock=False))
    assert live.cfg.lock_on_windows_lock is False
