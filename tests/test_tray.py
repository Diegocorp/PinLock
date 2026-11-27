"""Stage 4: tray actions, PIN-gated Settings/Quit, applying settings live."""

from __future__ import annotations

import queue
import threading
import time
from unittest import mock

import pytest

from mullvad_locker import config as cfgmod
from mullvad_locker import crypto, main, ui, watcher

TEST_RECORD = crypto.hash_pin("5678", time_cost=1, memory_cost=64, parallelism=1)


def settings(**over: object) -> ui.SetupResult:
    base = dict(pin=None, pin_kind="numeric", browser_path=r"C:\x\mullvadbrowser.exe",
                idle_timeout_s=600, hotkey="Ctrl+Alt+K", lock_action="close")
    base.update(over)
    return ui.SetupResult(**base)  # type: ignore[arg-type]


@pytest.fixture()
def live(app, monkeypatch):
    """App whose event thread is a mock and whose saves succeed."""
    app.thread = mock.Mock()
    monkeypatch.setattr(main.cfgmod, "save", mock.Mock())
    monkeypatch.setattr(main.crypto, "hash_pin", mock.Mock(return_value=TEST_RECORD))
    return app


def test_settings_apply_without_restart(live):
    live._settings_done(settings(pin="5678"))
    assert live.idle.timeout_s == 600
    assert live.minimize.mode == "close"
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
    assert live.minimize.mode == "cover" and live.idle.timeout_s == before["idle_timeout_s"]
    main.messagebox.showerror.assert_called_once()


def test_new_browser_path_waits_for_next_start(live, monkeypatch):
    info = mock.Mock()
    monkeypatch.setattr(main.messagebox, "showinfo", info)
    live._settings_done(settings(browser_path=r"D:\other\mullvadbrowser.exe"))
    assert live.cfg.browser_path == r"D:\other\mullvadbrowser.exe"
    assert live.browser_path == r"C:\x\mullvadbrowser.exe"
    info.assert_called_once()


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


def test_quit_with_pin_restores_hidden_windows(live, monkeypatch):
    shown = mock.Mock()
    monkeypatch.setattr(main.watcher, "show_windows", shown)
    live.hidden = [7]
    live._on_tray(ui.TRAY_QUIT)
    live.task.panel.var.set("1234")
    live.task.panel.submit()
    shown.assert_called_once_with([7])
    live.quit.assert_called_once()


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


def test_lock_closes_tray_dialogs(live, monkeypatch):
    monkeypatch.setattr(live, "_cover", mock.Mock())
    live._on_tray(ui.TRAY_SETTINGS)
    dlg = live.task
    live._on_tray(ui.TRAY_LOCK)
    assert live.task is None and not dlg.winfo_exists()
    live._cover.assert_called_once()


def test_settings_while_locked_focuses_cover(live):
    live.overlay = mock.Mock()
    live._on_tray(ui.TRAY_SETTINGS)
    live.overlay.focus.assert_called_once()
    assert live.task is None


def test_pin_kind_change_requires_new_pin(root):
    dlg = ui.SetupDialog(root, ui.SetupDefaults(browser_path="x"), pin_required=False)
    dlg.kind_var.set("password")
    assert dlg._collect() == "Enter a new PIN to change the PIN type."
    dlg.dismiss()


def test_tray_icon_image():
    img = ui.make_icon(64)
    assert img.size == (64, 64) and img.mode == "RGBA"


def test_tray_menu_posts_actions():
    posted: list[str] = []
    tray = ui.Tray(post=posted.append)
    items = list(tray._icon.menu.items)
    texts = [i.text for i in items if i.text != "- - - -"]
    assert texts == ["Show Mullvad…", "Lock now", "Settings…", "Quit Mullvad Locker…"]
    items[1](tray._icon)
    assert posted == [ui.TRAY_LOCK]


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
    live.cfg.lock_action = "close"
    monkeypatch.setattr(live.minimize, "pending", lambda: {10})
    close = mock.Mock()
    monkeypatch.setattr(live, "_fail_closed", close)
    for action in (ui.TRAY_SETTINGS, ui.TRAY_QUIT):
        live._on_tray(action)
        live.task.panel.var.set("0000")
        live.task.panel.submit()
        assert live.task is None
    assert close.call_count == 2


def test_close_mode_tray_cancel_with_hidden_window_fails_closed(live, monkeypatch):
    live.cfg.lock_action = "close"
    live.hidden = [5]
    close = mock.Mock()
    monkeypatch.setattr(live, "_fail_closed", close)
    live._on_tray(ui.TRAY_SETTINGS)
    live.task._cancel()
    close.assert_called_once()


def test_tray_settings_waits_for_open_unlock_prompt(live):
    live.prompt = mock.Mock()
    live._on_tray(ui.TRAY_QUIT)
    live.prompt.bring_to_front.assert_called_once()
    assert live.task is None


def test_cover_mode_tray_wrong_pin_keeps_browser(live, monkeypatch):
    live.hidden = [5]  # fixture is cover mode
    close = mock.Mock()
    monkeypatch.setattr(live, "_fail_closed", close)
    live._on_tray(ui.TRAY_QUIT)
    live.task.panel.var.set("0000")
    live.task.panel.submit()
    assert isinstance(live.task, ui.PinDialog)
    close.assert_not_called()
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
