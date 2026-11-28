"""The Windows 11 style theme: palettes, drawing, live light/dark switching."""

from __future__ import annotations

from unittest import mock

import pytest

from pinlock import config as cfgmod
from pinlock import crypto, theme, ui, watcher

from conftest import PIN


@pytest.fixture()
def themed(root):
    t = theme.install(root, dark=True)
    assert t is not None
    yield t


def test_accent_follows_windows_like_windows_11():
    dark = theme.build_palette(True, "#f46762")
    light = theme.build_palette(False, "#d20e1e")
    assert dark.accent == "#f46762" and dark.on_accent == "#000000"
    assert light.accent == "#d20e1e" and light.on_accent == "#ffffff"
    assert dark.select not in (theme.DARK.select, dark.surface)  # tinted with the accent
    assert theme.build_palette(True, None) is theme.DARK


def test_theme_draws_and_uses_its_elements(themed, root):
    assert themed.style.theme_use() == theme.THEME_NAME
    for name in ("btn", "acc", "field", "card", "panel", "switch_on", "radio_off", "logo"):
        assert themed.image(name), name
    assert "PL.Accent.border" in themed.style.element_names()
    assert themed.style.layout("Accent.TButton")
    assert themed.palette.dark


def test_switching_mode_repaints_open_windows(themed, root):
    import tkinter as tk
    win = tk.Toplevel(root)
    changed = mock.Mock()
    themed.window(win, on_change=changed)
    assert win.cget("background") == themed.palette.surface
    photo = themed.image("btn")
    assert themed.set_palette(theme.build_palette(False))
    assert win.cget("background") == theme.LIGHT.surface
    changed.assert_called_once()
    assert themed.image("btn") is photo  # redrawn in place
    assert not themed.set_palette(theme.build_palette(False))  # nothing changed
    win.destroy()


def test_install_never_fails(root, monkeypatch):
    monkeypatch.setattr(theme, "Theme", mock.Mock(side_effect=RuntimeError("no")))
    assert theme.install(root) is None
    assert theme.palette() is theme.LIGHT and theme.image("logo") == ""


def test_theme_is_forgotten_with_its_root():
    import tkinter as tk
    r = tk.Tk()
    r.withdraw()
    theme.install(r, dark=False)
    assert theme.current() is not None
    r.destroy()
    assert theme.current() is None


def test_every_view_builds_with_the_theme(themed, root, record, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    cfg = cfgmod.Config(apps=[cfgmod.AppSpec(name="A", exe_path=r"C:\x\a.exe")], pin=record)
    guard = crypto.PinGuard(record, cfg)
    d = ui.PinDialog(root, guard, "A is locked.")
    d.panel.var.set(PIN)
    d.panel.submit()
    assert d.result is True
    s = ui.SetupDialog(root, ui.SetupDefaults(apps=tuple(cfg.apps)), pin_required=False)
    e = ui.AppEditDialog(s, cfg.apps[0], "Edit app")
    e.destroy()
    s.dismiss()
    cover = ui.CoverOverlay(root, guard, message="A is locked.", close_text="Close A",
                            get_monitors=lambda: [watcher.Monitor(0, 0, 300, 300, True)], on_unlock=lambda: None,
                            on_close_app=lambda: None)
    assert cover._clock is not None and ":" in cover._clock.cget("text")
    cover.destroy()


def test_make_icon_sizes():
    for size in (16, 32, 64):
        assert ui.make_icon(size).size == (size, size)


def test_big_element_images_do_not_make_widgets_big(themed, root):
    from tkinter import ttk
    btn = ttk.Button(root, text="OK", style="Accent.TButton")
    entry = ttk.Entry(root, width=6)
    root.update_idletasks()
    assert btn.winfo_reqwidth() < theme.px(200)  # the image is 320 px wide
    assert entry.winfo_reqheight() < theme.px(60)
    btn.destroy()
    entry.destroy()


def test_dialogs_are_built_hidden_and_shown_complete(themed, root):
    shown = []
    real_show = ui._show
    def spy(win):
        shown.append((win.winfo_ismapped(), len(win.winfo_children())))
        real_show(win)
    ui._show = spy
    try:
        s = ui.SetupDialog(root, ui.SetupDefaults())
    finally:
        ui._show = real_show
    assert shown == [(0, shown[0][1])] and shown[0][1] > 0  # hidden until complete
    assert s.winfo_ismapped() and float(s.attributes("-alpha")) == 1.0
    s.dismiss()
