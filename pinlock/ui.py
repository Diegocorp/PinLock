"""tkinter UI: PIN prompt, cover screen, setup/settings, app picker and tray icon.

The look (Windows 11 style, light or dark like Windows) comes from theme.py;
without it (tests) everything still works with the default ttk look.
"""

from __future__ import annotations

import base64
import ctypes
import io
import math
import os
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any, Callable

from . import config as cfgmod
from . import apps as appsmod
from . import crypto, theme, watcher

APP_TITLE = "PinLock"
COVER_WARNING = ("Cover only hides the screen. The app keeps running underneath, "
                 "so whatever is open in it stays in memory.")


def format_duration(seconds: float) -> str:
    total = max(0, math.ceil(seconds))
    minutes, secs = divmod(total, 60)
    return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"


def short_name(name: str, limit: int = 24) -> str:
    """For buttons: "Mullvad Browser" stays, very long names are cut."""
    return name if len(name) <= limit else name[:limit - 1].rstrip() + "…"


def _bring_to_front(win: tk.Toplevel) -> None:
    if win.state() != "normal":
        win.deiconify()  # the prompt may have been minimized (e.g. Win+D)
    win.attributes("-topmost", True)
    win.lift()
    win.focus_force()


def _caps_lock_on() -> bool:
    try:
        return bool(ctypes.windll.user32.GetKeyState(0x14) & 1)
    except (AttributeError, OSError):
        return False


# --- building blocks ------------------------------------------------------------

px = theme.px


def _button(parent: tk.Misc, text: str, command: Callable[[], None], *, icon: str = "",
            accent: bool = False, footer: bool = False, **kw: Any) -> ttk.Button:
    """A themed button, optionally with a Fluent icon in front of the text."""
    style = ("Footer." if footer else "") + ("Accent.TButton" if accent else "TButton")
    image = theme.image(f"icon_{icon}_on_accent" if accent else f"icon_{icon}") if icon else ""
    btn = ttk.Button(parent, text=text, command=command, style=style, **kw)
    if image:
        btn.configure(image=image, compound="left")
    return btn


def _header(parent: tk.Misc, title: str, subtitle: str = "", *, wrap: int = 460) -> ttk.Frame:
    """Logo, title and an optional line under it."""
    head = ttk.Frame(parent)
    logo = theme.image("logo")
    col = 0
    if logo:
        ttk.Label(head, image=logo).grid(row=0, column=0, rowspan=2, sticky="nw",
                                         padx=(0, px(14)))
        col = 1
    ttk.Label(head, text=title, style="Title.TLabel").grid(row=0, column=col, sticky="w")
    if subtitle:
        ttk.Label(head, text=subtitle, style="Subtitle.TLabel", wraplength=px(wrap),
                  justify="left").grid(row=1, column=col, sticky="w", pady=(px(2), 0))
    head.columnconfigure(col, weight=1)
    return head


def _card(parent: tk.Misc, title: str = "", hint: str = "", *, wrap: int = 360) -> ttk.Frame:
    """A rounded card with an optional section title; returns its content frame."""
    card = ttk.Frame(parent, style="Card.TFrame", padding=(px(18), px(14), px(18), px(16)))
    row = 0
    if title:
        ttk.Label(card, text=title, style="Section.TLabel").grid(row=0, column=0, sticky="w")
        row += 1
    if hint:
        ttk.Label(card, text=hint, style="Hint.TLabel", wraplength=px(wrap),
                  justify="left").grid(row=row, column=0, sticky="w", pady=(px(2), 0))
        row += 1
    content = ttk.Frame(card)
    content.grid(row=row, column=0, sticky="nsew", pady=(px(12) if row else 0, 0))
    card.columnconfigure(0, weight=1)
    card.rowconfigure(row, weight=1)
    card.content = content  # type: ignore[attr-defined]
    return card


def _footer(parent: tk.Misc) -> ttk.Frame:
    """The grey band at the bottom of a dialog, for its buttons."""
    return ttk.Frame(parent, style="Footer.TFrame", padding=(px(24), px(18)))


def _dialog(win: tk.Toplevel, title: str) -> None:
    """Start building a dialog - hidden, so it appears once, complete."""
    win.withdraw()
    win.title(title)
    win.resizable(False, False)
    theme.themed_window(win)


def _show(win: tk.Toplevel) -> None:
    """Lay out the finished dialog while hidden, then show it in one go:
    centred, with its title bar already dark or light, and in front."""
    win.update_idletasks()
    w, h = win.winfo_reqwidth(), win.winfo_reqheight()
    x = (win.winfo_screenwidth() - w) // 2
    y = (win.winfo_screenheight() - h) // 3
    win.geometry(f"+{max(0, x)}+{max(0, y)}")
    try:
        win.attributes("-alpha", 0.0)  # mapped but invisible: the frame exists...
        win.deiconify()
        win.update_idletasks()
        theme.title_bar(win)  # ...so the title bar can be set before anyone sees it
    finally:
        win.attributes("-alpha", 1.0)
    _bring_to_front(win)


# --- PIN ------------------------------------------------------------------------

class PinPanel(ttk.Frame):
    """PIN entry with lockout countdown; used by the dialog and the cover screen.

    *band*: buttons in a grey footer band (dialog) or on the card (cover)."""

    def __init__(self, master: tk.Misc, guard: crypto.PinGuard, prompt: str, *,
                 on_success: Callable[[], None], on_cancel: Callable[[], None],
                 on_wrong: Callable[[], None] | None = None,
                 cancel_text: str = "Cancel", band: bool = True,
                 title: str = APP_TITLE) -> None:
        super().__init__(master)
        self.guard = guard
        self._on_success = on_success
        self._on_cancel = on_cancel
        self._on_wrong = on_wrong
        self._locked = False
        self._after_id: str | None = None

        body = ttk.Frame(self, padding=(px(24), px(22), px(24), px(14)) if band else 0)
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        _header(body, title).grid(row=0, column=0, sticky="ew")
        self.prompt_label = ttk.Label(body, text=prompt, wraplength=px(340), justify="left")
        self.prompt_label.grid(row=1, column=0, sticky="w", pady=(px(14), 0))
        self.var = tk.StringVar()
        self.entry = ttk.Entry(body, textvariable=self.var, show="●", width=22,
                               justify="center", font="PinLockPin")
        self.entry.grid(row=2, column=0, sticky="ew", pady=(px(14), px(4)))
        self.caps = ttk.Label(body, text="", style="Caps.TLabel")
        self.caps.grid(row=3, column=0, sticky="w")
        self.status = ttk.Label(body, text="", style="Error.TLabel", wraplength=px(340),
                                justify="left")
        self.status.grid(row=4, column=0, sticky="w")

        buttons = _footer(self) if band else ttk.Frame(self)
        buttons.grid(row=1, column=0, sticky="ew", pady=(0 if band else px(16), 0))
        buttons.columnconfigure((0, 1), weight=1, uniform="btn")
        self.ok_btn = _button(buttons, "Unlock", self.submit, accent=True, footer=band,
                              default="active")
        self.ok_btn.grid(row=0, column=0, sticky="ew", padx=(0, px(4)))
        self.cancel_btn = _button(buttons, cancel_text, self._cancel, footer=band)
        self.cancel_btn.grid(row=0, column=1, sticky="ew", padx=(px(4), 0))
        self.columnconfigure(0, weight=1)

        self.entry.bind("<Return>", lambda _e: self.submit())
        for seq in ("<KeyRelease>", "<FocusIn>"):
            self.entry.bind(seq, lambda _e: self._check_caps(), add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._tick()

    def retarget(self, prompt: str, on_wrong: Callable[[], None] | None,
                 cancel_text: str) -> None:
        """Change what the panel asks for (e.g. a second app got locked)."""
        self.prompt_label.configure(text=prompt)
        self._on_wrong = on_wrong
        self.cancel_btn.configure(text=cancel_text)

    def focus_entry(self) -> None:
        if not self._locked:
            self.entry.focus_force()

    def _check_caps(self) -> None:
        self.caps.configure(text="Caps Lock is on." if _caps_lock_on() else "")

    def _set_locked(self, locked: bool) -> None:
        self._locked = locked
        state = "disabled" if locked else "normal"
        self.entry.configure(state=state)
        self.ok_btn.configure(state=state)
        if not locked:
            self.entry.focus_force()

    def _tick(self) -> None:
        self._after_id = None
        left = self.guard.remaining()
        if left > 0:
            if not self._locked:
                self._set_locked(True)
            self.status.configure(
                text=f"Too many wrong attempts. Try again in {format_duration(left)}.")
            self._after_id = self.after(250, self._tick)
        elif self._locked:
            self._set_locked(False)
            self.status.configure(text="")

    def submit(self) -> None:
        if self._locked:
            return
        pin = self.var.get()
        if not pin:
            return
        self.var.set("")
        top = self.winfo_toplevel()
        top.configure(cursor="watch")
        top.update_idletasks()
        try:
            res = self.guard.attempt(pin)
        finally:
            top.configure(cursor="")
        if res.ok:
            self._stop_tick()
            self._on_success()
            return
        if res.checked and self._on_wrong is not None:
            self._stop_tick()
            self._on_wrong()
            return
        if res.locked_for <= 0:
            left = self.guard.attempts_before_delay()
            extra = f" {left} more before a delay." if left else ""
            self.status.configure(text=f"Wrong PIN.{extra}")
        self._tick()

    def _cancel(self) -> None:
        self._stop_tick()
        self._on_cancel()

    def _stop_tick(self) -> None:
        if self._after_id is not None:
            self.after_cancel(self._after_id)
            self._after_id = None

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self:
            self._stop_tick()


class PinDialog(tk.Toplevel):
    """Small PIN window. *on_done(ok)* fires once on unlock, cancel or (with
    *fail_on_wrong*) the first wrong PIN; destroying it with dismiss() does not."""

    def __init__(self, master: tk.Misc, guard: crypto.PinGuard, prompt: str, *,
                 on_done: Callable[[bool], None] | None = None,
                 fail_on_wrong: bool = False, cancel_text: str = "Cancel") -> None:
        super().__init__(master)
        self.result = False
        self._on_done = on_done
        self._finished = False
        _dialog(self, APP_TITLE)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.panel = PinPanel(self, guard, prompt, on_success=self._success,
                              on_cancel=self._cancel, cancel_text=cancel_text,
                              on_wrong=self._cancel if fail_on_wrong else None)
        self.panel.grid(sticky="nsew")
        self.bind("<Escape>", lambda _e: self._cancel())
        _show(self)
        self.panel.focus_entry()

    def bring_to_front(self) -> None:
        _bring_to_front(self)
        self.panel.focus_entry()

    def retarget(self, prompt: str, *, fail_on_wrong: bool, cancel_text: str) -> None:
        self.panel.retarget(prompt, self._cancel if fail_on_wrong else None, cancel_text)

    def _finish(self, ok: bool) -> None:
        if self._finished:
            return
        self._finished = True
        self.result = ok
        self.destroy()
        if self._on_done is not None:
            self._on_done(ok)

    def _success(self) -> None:
        self._finish(True)

    def _cancel(self) -> None:
        self._finish(False)

    def dismiss(self) -> None:
        """Close without reporting a result (e.g. a full lock replaced it)."""
        self._finished = True
        try:
            self.destroy()
        except tk.TclError:
            pass


def ask_pin(master: tk.Misc, guard: crypto.PinGuard, prompt: str) -> bool:
    dlg = PinDialog(master, guard, prompt)
    master.wait_window(dlg)
    return dlg.result


class CoverOverlay:
    """Dark, borderless, always-on-top windows over every monitor, like the
    Windows lock screen: a clock and the PIN card on the primary monitor.

    This is only a screen cover: the app keeps running underneath.
    """

    KEEP_ON_TOP_MS = 500
    MONITOR_CHECK_MS = 2000
    CLOCK_MS = 1000

    def __init__(self, master: tk.Misc, guard: crypto.PinGuard, *, message: str, close_text: str,
                 get_monitors: Callable[[], list[watcher.Monitor]],
                 on_unlock: Callable[[], None], on_close_app: Callable[[], None]) -> None:
        self._master = master
        self._message = message
        self._close_text = close_text
        self._guard = guard
        self._get_monitors = get_monitors
        self._on_unlock = on_unlock
        self._on_close_app = on_close_app
        self._windows: list[tk.Toplevel] = []
        self._panel: PinPanel | None = None
        self._clock: tk.Label | None = None
        self._date: tk.Label | None = None
        self._layout: list[watcher.Monitor] = []
        self._top_id: str | None = None
        self._mon_id: str | None = None
        self._clock_id: str | None = None
        self._closed = False
        self._build()
        self._top_id = master.after(self.KEEP_ON_TOP_MS, self._keep_on_top)
        self._mon_id = master.after(self.MONITOR_CHECK_MS, self._check_monitors)
        self._update_clock()

    def _build(self) -> None:
        self._destroy_windows()
        pal = theme.palette()
        mons = self._get_monitors() or [watcher.Monitor(
            0, 0, self._master.winfo_screenwidth(), self._master.winfo_screenheight(), True)]
        self._layout = list(mons)
        primary = next((m for m in mons if m.primary), mons[0])
        for mon in mons:
            win = tk.Toplevel(self._master, background=pal.cover)
            win.overrideredirect(True)
            win.geometry(f"{mon.width}x{mon.height}+{mon.x}+{mon.y}")
            win.attributes("-topmost", True)
            # Alt+F4 / WM_CLOSE must not dismiss the cover.
            win.protocol("WM_DELETE_WINDOW", lambda: None)
            win.bind("<Alt-F4>", lambda _e: "break")
            if mon is primary:
                stack = tk.Frame(win, background=pal.cover)
                self._clock = tk.Label(stack, text="", font="PinLockClock",
                                       background=pal.cover, foreground=pal.cover_text)
                self._clock.pack()
                self._date = tk.Label(stack, text="", font="PinLockDate",
                                      background=pal.cover, foreground=pal.cover_text2)
                self._date.pack(pady=(0, px(36)))
                card = ttk.Frame(stack, style="Panel.TFrame", padding=px(30))
                card.pack()
                self._panel = PinPanel(card, self._guard, self._message, band=False,
                                       title="Locked", on_success=self._unlock,
                                       on_cancel=self._close_app, cancel_text=self._close_text)
                self._panel.pack()
                stack.place(relx=0.5, rely=0.42, anchor="center")
            win.bind("<Button-1>", lambda _e: self.focus())
            self._windows.append(win)
        self._master.update_idletasks()
        self._show_time()
        self.focus()

    def _show_time(self) -> None:
        if self._clock is not None and self._clock.winfo_exists():
            now = time.localtime()
            self._clock.configure(text=time.strftime("%H:%M", now))
            self._date.configure(text=time.strftime("%A, %d %B", now).replace(" 0", " "))

    def _update_clock(self) -> None:
        self._clock_id = None
        if self._closed:
            return
        try:
            self._show_time()
        finally:
            self._clock_id = self._master.after(self.CLOCK_MS, self._update_clock)

    def set_message(self, message: str, close_text: str) -> None:
        self._message, self._close_text = message, close_text
        if self._panel is not None and self._panel.winfo_exists():
            self._panel.retarget(message, None, close_text)

    def focus(self) -> None:
        if self._panel is not None and self._panel.winfo_exists():
            top = self._panel.winfo_toplevel()
            top.lift()
            top.focus_force()
            self._panel.focus_entry()

    def _intact(self) -> bool:
        return (self._panel is not None and bool(self._panel.winfo_exists())
                and all(w.winfo_exists() for w in self._windows))

    def _keep_on_top(self) -> None:
        if self._closed:
            return
        try:
            if not self._intact():
                self._build()  # something destroyed part of the cover
            for win in self._windows:
                win.attributes("-topmost", True)
                win.lift()
            # While locked, keystrokes belong in the PIN box, not a hidden app.
            if self._master.focus_get() is None:
                self.focus()
        finally:
            self._top_id = self._master.after(self.KEEP_ON_TOP_MS, self._keep_on_top)

    def _check_monitors(self) -> None:
        if self._closed:
            return
        try:
            current = self._get_monitors()
            if current and current != self._layout:
                self._build()  # a display was added, removed or rearranged
        finally:
            self._mon_id = self._master.after(self.MONITOR_CHECK_MS, self._check_monitors)

    def _unlock(self) -> None:
        self.destroy()
        self._on_unlock()

    def _close_app(self) -> None:
        self.destroy()
        self._on_close_app()

    def _destroy_windows(self) -> None:
        for win in self._windows:
            try:
                win.destroy()
            except tk.TclError:
                pass
        self._windows = []
        self._panel = None
        self._clock = self._date = None

    def destroy(self) -> None:
        if self._closed:
            return
        self._closed = True
        for after_id in (self._top_id, self._mon_id, self._clock_id):
            if after_id is not None:
                try:
                    self._master.after_cancel(after_id)
                except tk.TclError:
                    pass
        self._destroy_windows()


# --- setup / settings -------------------------------------------------------------

@dataclass(frozen=True)
class SetupResult:
    pin: str | None  # None when the PIN was left unchanged
    pin_kind: str
    apps: list[cfgmod.AppSpec]
    idle_timeout_s: int
    hotkey: str
    lock_on_windows_lock: bool = True
    start_at_login: bool = True


@dataclass(frozen=True)
class SetupDefaults:
    apps: tuple[cfgmod.AppSpec, ...] = ()
    pin_kind: str = "numeric"
    idle_timeout_s: int = cfgmod.DEFAULT_IDLE_TIMEOUT_S
    hotkey: str = cfgmod.DEFAULT_HOTKEY
    lock_on_windows_lock: bool = True
    start_at_login: bool = True


ACTION_LABELS = {"close": "Close it", "cover": "Cover the screen"}


def _same_program(a: str, b: str) -> bool:
    return cfgmod.same_program(a, b)


def _field(parent: tk.Misc, row: int, label: str, widget: tk.Widget, *,
           hint: str = "", top: int = 0) -> int:
    """A label above a field (Windows 11 style), and an optional hint right
    after the field."""
    ttk.Label(parent, text=label, style="Strong.TLabel").grid(
        row=row, column=0, columnspan=2, sticky="w", pady=(px(top), px(4)))
    line = ttk.Frame(parent)
    line.grid(row=row + 1, column=0, columnspan=2, sticky="w")
    widget.pack(in_=line, side="left")
    widget.lift(line)  # (created before its row, it would sit behind it)
    if hint:
        ttk.Label(line, text=hint, style="Hint.TLabel").pack(side="left", padx=(px(10), 0))
    return row + 2


class SetupDialog(tk.Toplevel):
    """First-run setup; also reused later for Settings (with pin_required=False)."""

    def __init__(self, master: tk.Misc, defaults: SetupDefaults, *,
                 pin_required: bool = True, title: str = "Set up PinLock",
                 on_done: Callable[[SetupResult | None], None] | None = None) -> None:
        super().__init__(master)
        self.result: SetupResult | None = None
        self._pin_required = pin_required
        self._current_kind = defaults.pin_kind
        self._on_done = on_done
        self._finished = False
        self.apps: list[cfgmod.AppSpec] = [cfgmod.AppSpec(**vars(a)) for a in defaults.apps]

        _dialog(self, title)
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        body = ttk.Frame(self, padding=(px(24), px(22), px(24), px(22)))
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(1, weight=1)
        subtitle = ("Choose your PIN and the apps it protects." if pin_required
                    else "Changes apply as soon as you save.")
        _header(body, title, subtitle, wrap=700).grid(row=0, column=0, columnspan=2,
                                                      sticky="ew", pady=(0, px(18)))
        left = ttk.Frame(body)
        left.grid(row=1, column=0, sticky="nsew", padx=(0, px(12)))
        left.columnconfigure(0, weight=1)

        # PIN
        pin_card = _card(left, "PIN" if pin_required else "Change PIN",
                         "" if pin_required else "Leave blank to keep your current PIN.")
        pin_card.grid(row=0, column=0, sticky="ew")
        pc = pin_card.content  # type: ignore[attr-defined]
        self.kind_var = tk.StringVar(value=defaults.pin_kind)
        kinds = ttk.Frame(pc)
        kinds.grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Radiobutton(kinds, text="  Numeric PIN (4–8 digits)", value="numeric",
                        variable=self.kind_var).pack(anchor="w")
        ttk.Radiobutton(kinds, text=f"  Password ({crypto.PASSWORD_MIN_LEN}+ characters)",
                        value="password", variable=self.kind_var).pack(anchor="w")
        self.pin_var = tk.StringVar()
        self.pin2_var = tk.StringVar()
        self.pin_entry = ttk.Entry(pc, textvariable=self.pin_var, show="●", width=30)
        row = _field(pc, 1, "New PIN" if not pin_required else "PIN", self.pin_entry, top=12)
        _field(pc, row, "Confirm",
               ttk.Entry(pc, textvariable=self.pin2_var, show="●", width=30), top=10)

        # Locking
        lock_card = _card(left, "Locking")
        lock_card.grid(row=1, column=0, sticky="ew", pady=(px(12), 0))
        lc = lock_card.content  # type: ignore[attr-defined]
        self.idle_var = tk.StringVar(value=str(defaults.idle_timeout_s // 60))
        row = _field(lc, 0, "Lock after idle",
                     ttk.Spinbox(lc, from_=0, to=cfgmod.MAX_IDLE_TIMEOUT_S // 60, width=6,
                                 textvariable=self.idle_var),
                     hint="minutes (0 = never)")
        self.hotkey_var = tk.StringVar(value=defaults.hotkey)
        row = _field(lc, row, "Lock hotkey",
                     ttk.Entry(lc, textvariable=self.hotkey_var, width=18),
                     hint="with Ctrl, Alt or Win", top=10)
        self.winlock_var = tk.BooleanVar(value=defaults.lock_on_windows_lock)
        ttk.Checkbutton(lc, text="  Also lock when Windows locks (Win+L)",
                        variable=self.winlock_var).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(px(14), 0))
        self.autostart_var = tk.BooleanVar(value=defaults.start_at_login)
        ttk.Checkbutton(lc, text="  Start PinLock when I sign in",
                        variable=self.autostart_var).grid(
            row=row + 1, column=0, columnspan=2, sticky="w", pady=(px(4), 0))
        ttk.Label(lc, text="PinLock only protects your apps while it is running.",
                  style="Hint.TLabel").grid(row=row + 2, column=0, columnspan=2, sticky="w",
                                           padx=(px(48), 0))

        # Apps
        apps_card = _card(body, "Apps to protect", "Each app stays locked until you enter "
                          "the PIN, however it is opened.", wrap=480)
        apps_card.grid(row=1, column=1, sticky="nsew")
        ac = apps_card.content  # type: ignore[attr-defined]
        ac.columnconfigure(0, weight=1)
        ac.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(ac, columns=("action", "path"), height=9, selectmode="browse")
        self.tree.heading("#0", text="App", anchor="w")
        self.tree.heading("action", text="When locked", anchor="w")
        self.tree.heading("path", text="Program", anchor="w")
        self.tree.column("#0", width=px(170), minwidth=px(120))
        self.tree.column("action", width=px(130), minwidth=px(100))
        self.tree.column("path", width=px(200), minwidth=px(120))
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<Double-1>", lambda _e: self._edit())
        self.empty = ttk.Label(ac, text="No apps yet. Click Add to choose one.",
                               style="Hint.TLabel")
        tools = ttk.Frame(ac)
        tools.grid(row=2, column=0, sticky="w", pady=(px(12), 0))
        _button(tools, "Add…", self._add, icon="add").pack(side="left")
        _button(tools, "Edit…", self._edit, icon="edit").pack(side="left", padx=px(8))
        _button(tools, "Remove", self._remove, icon="delete").pack(side="left")
        self._refresh_list()

        # Footer: errors, Save, Cancel
        footer = _footer(self)
        footer.grid(row=1, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.error = ttk.Label(footer, text="", style="Footer.Error.TLabel",
                               wraplength=px(560), justify="left")
        self.error.grid(row=0, column=0, sticky="w", padx=(0, px(16)))
        _button(footer, "Save", self._save, accent=True, footer=True,
                default="active").grid(row=0, column=1, padx=(0, px(8)))
        _button(footer, "Cancel", self._cancel, footer=True).grid(row=0, column=2)
        self.columnconfigure(0, weight=1)

        self.bind("<Return>", lambda _e: self._save())
        self.bind("<Escape>", lambda _e: self._cancel())
        _show(self)
        self.pin_entry.focus_set()

    def _refresh_list(self, select: int | None = None) -> None:
        self.tree.delete(*self.tree.get_children())
        for i, app in enumerate(self.apps):
            self.tree.insert("", "end", iid=str(i), text=app.name,
                             values=(ACTION_LABELS.get(app.lock_action, app.lock_action),
                                     app.exe_path))
        if self.apps:
            self.empty.place_forget()
        else:
            self.empty.place(in_=self.tree, relx=0.5, rely=0.45, anchor="center")
        if select is not None and 0 <= select < len(self.apps):
            self.tree.selection_set(str(select))

    def _selected(self) -> int | None:
        sel = self.tree.selection()
        return int(sel[0]) if sel else None

    def _duplicate(self, app: cfgmod.AppSpec, skip: int | None) -> bool:
        return any(_same_program(app.exe_path, other.exe_path)
                   for i, other in enumerate(self.apps) if i != skip)

    def _add(self) -> None:
        picked = pick_app(self)
        if picked is None:
            return
        draft = cfgmod.AppSpec(name=picked.name, exe_path=picked.exe_path, launch=picked.launch)
        if self._duplicate(draft, None):
            self.error.configure(text=f"{draft.name} is already in the list.")
            return
        app = edit_app(self, draft, title="Add app")
        if app is None:
            return
        if self._duplicate(app, None):
            self.error.configure(text=f"{app.name} is already in the list.")
            return
        self.apps.append(app)
        self.error.configure(text="")
        self._refresh_list(len(self.apps) - 1)

    def _edit(self) -> None:
        i = self._selected()
        if i is None:
            self.error.configure(text="Select an app in the list first.")
            return
        app = edit_app(self, self.apps[i], title="Edit app")
        if app is None:
            return
        if self._duplicate(app, i):
            self.error.configure(text=f"{app.name} is already in the list.")
            return
        self.apps[i] = app
        self.error.configure(text="")
        self._refresh_list(i)

    def _remove(self) -> None:
        i = self._selected()
        if i is None:
            self.error.configure(text="Select an app in the list first.")
            return
        del self.apps[i]
        self.error.configure(text="")
        self._refresh_list(min(i, len(self.apps) - 1))

    def _collect(self) -> SetupResult | str:
        kind = self.kind_var.get()
        pin, pin2 = self.pin_var.get(), self.pin2_var.get()
        new_pin: str | None = None
        if pin or pin2 or self._pin_required:
            err = crypto.validate_pin(pin, kind)
            if err:
                return err
            if pin != pin2:
                return "The two PIN entries do not match."
            new_pin = pin
        elif kind != self._current_kind:
            return "Enter a new PIN to change the PIN type."
        if not self.apps:
            return "Add at least one app to protect."
        if len(self.apps) > cfgmod.MAX_APPS:
            return f"PinLock can protect at most {cfgmod.MAX_APPS} apps."
        apps = []
        for app in self.apps:
            exe = cfgmod.resolve_exe(app.exe_path)
            err = cfgmod.check_app_path(exe) or cfgmod.check_launch_path(app.launch)
            if err:
                return f"{app.name}: {err}"
            apps.append(cfgmod.AppSpec(name=app.name, exe_path=exe, launch=app.launch,
                                       lock_action=app.lock_action))
        try:
            minutes = int(self.idle_var.get().strip())
        except ValueError:
            return "Idle timeout must be a whole number of minutes."
        if not 0 <= minutes <= cfgmod.MAX_IDLE_TIMEOUT_S // 60:
            return f"Idle timeout must be 0-{cfgmod.MAX_IDLE_TIMEOUT_S // 60} minutes."
        try:
            hotkey = cfgmod.format_hotkey(self.hotkey_var.get())
        except ValueError as exc:
            return f"Hotkey: {exc}."
        return SetupResult(pin=new_pin, pin_kind=kind, apps=apps,
                           idle_timeout_s=minutes * 60, hotkey=hotkey,
                           lock_on_windows_lock=bool(self.winlock_var.get()),
                           start_at_login=bool(self.autostart_var.get()))

    def _save(self) -> None:
        res = self._collect()
        if isinstance(res, str):
            self.error.configure(text=res)
            return
        self.pin_var.set("")
        self.pin2_var.set("")
        self._finish(res)

    def _cancel(self) -> None:
        self._finish(None)

    def _finish(self, res: SetupResult | None) -> None:
        if self._finished:
            return
        self._finished = True
        self.result = res
        self.destroy()
        if self._on_done is not None:
            self._on_done(res)

    def bring_to_front(self) -> None:
        _bring_to_front(self)

    def dismiss(self) -> None:
        """Close without reporting a result (e.g. a lock replaced it)."""
        self._finished = True
        self.pin_var.set("")
        self.pin2_var.set("")
        try:
            self.destroy()
        except tk.TclError:
            pass


class AppEditDialog(tk.Toplevel):
    """Name, program, start shortcut and lock action of one protected app."""

    def __init__(self, master: tk.Misc, app: cfgmod.AppSpec, title: str) -> None:
        super().__init__(master)
        self.result: cfgmod.AppSpec | None = None
        _dialog(self, title)
        owner = master.winfo_toplevel()
        if owner.winfo_viewable():
            self.transient(owner)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        body = ttk.Frame(self, padding=(px(24), px(22), px(24), px(22)))
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        _header(body, title, "How PinLock protects this app.").grid(
            row=0, column=0, sticky="ew", pady=(0, px(18)))

        info = _card(body)
        info.grid(row=1, column=0, sticky="ew")
        ic = info.content  # type: ignore[attr-defined]
        ic.columnconfigure(0, weight=1)
        self.name_var = tk.StringVar(value=app.name)
        ttk.Label(ic, text="Name", style="Strong.TLabel").grid(row=0, column=0, sticky="w",
                                                              pady=(0, px(4)))
        ttk.Entry(ic, textvariable=self.name_var, width=44).grid(row=1, column=0,
                                                                columnspan=2, sticky="ew")
        ttk.Label(ic, text="Program", style="Strong.TLabel").grid(
            row=2, column=0, sticky="w", pady=(px(14), px(4)))
        self.path_var = tk.StringVar(value=app.exe_path)
        self.launch_var = tk.StringVar(value=app.launch)
        ttk.Label(ic, textvariable=self.path_var, style="Subtitle.TLabel",
                  wraplength=px(380), justify="left").grid(row=3, column=0, sticky="w")
        _button(ic, "Change…", self._change, icon="folder").grid(
            row=3, column=1, sticky="e", padx=(px(12), 0))
        self.launch_label = ttk.Label(ic, text="", style="Hint.TLabel", wraplength=px(480),
                                      justify="left")
        self.launch_label.grid(row=4, column=0, columnspan=2, sticky="w", pady=(px(6), 0))
        self.warn_label = ttk.Label(ic, text="", style="Warn.TLabel", wraplength=px(480),
                                    justify="left")
        self.warn_label.grid(row=5, column=0, columnspan=2, sticky="w", pady=(px(4), 0))

        actions = _card(body, "When PinLock locks")
        actions.grid(row=2, column=0, sticky="ew", pady=(px(12), 0))
        acts = actions.content  # type: ignore[attr-defined]
        self.action_var = tk.StringVar(value=app.lock_action)
        for value, text, hint in (
                ("close", "Close it", "Safest: ends its session. Unsaved work in it can be "
                 "lost."),
                ("cover", "Cover the screen", COVER_WARNING)):
            ttk.Radiobutton(acts, text="  " + text, value=value,
                            variable=self.action_var).pack(anchor="w", pady=(px(4), 0))
            ttk.Label(acts, text=hint, style="Hint.TLabel", wraplength=px(440),
                      justify="left").pack(anchor="w", padx=(px(30), 0))

        footer = _footer(self)
        footer.grid(row=1, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.error = ttk.Label(footer, text="", style="Footer.Error.TLabel",
                               wraplength=px(300), justify="left")
        self.error.grid(row=0, column=0, sticky="w", padx=(0, px(16)))
        _button(footer, "OK", self._ok, accent=True, footer=True,
                default="active").grid(row=0, column=1, padx=(0, px(8)))
        _button(footer, "Cancel", self.destroy, footer=True).grid(row=0, column=2)
        self.columnconfigure(0, weight=1)

        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self.destroy())
        self._refresh_notes()
        _show(self)
        self.grab_set()

    def _change(self) -> None:
        picked = pick_app(self, self.path_var.get())
        if picked is None:
            return
        self.path_var.set(picked.exe_path)
        self.launch_var.set(picked.launch)
        self.name_var.set(picked.name)
        self._refresh_notes()

    def _refresh_notes(self) -> None:
        launch = self.launch_var.get()
        self.launch_label.configure(text=f"Starts with the shortcut {launch}" if launch else "")
        if launch:
            self.launch_label.grid()
        else:
            self.launch_label.grid_remove()
        path = self.path_var.get()
        notes: list[str] = []
        if path and os.path.isfile(path):
            try:
                notes = appsmod.app_warnings(path)
            except OSError:
                notes = []
        self.warn_label.configure(text="\n".join(f"⚠  {n}" for n in notes))
        if notes:
            self.warn_label.grid()
        else:
            self.warn_label.grid_remove()

    def _ok(self) -> None:
        path = cfgmod.resolve_exe(self.path_var.get())
        err = cfgmod.check_app_path(path) or cfgmod.check_launch_path(self.launch_var.get())
        name = self.name_var.get().strip() or appsmod.describe_exe(path)
        if not err and len(name) > cfgmod.MAX_APP_NAME_LEN:
            err = f"The name can be at most {cfgmod.MAX_APP_NAME_LEN} characters."
        if err:
            self.error.configure(text=err)
            return
        self.result = cfgmod.AppSpec(name=name, exe_path=path, launch=self.launch_var.get(),
                                     lock_action=self.action_var.get())
        self.destroy()


def edit_app(master: tk.Misc, app: cfgmod.AppSpec, title: str) -> cfgmod.AppSpec | None:
    dlg = AppEditDialog(master, app, title)
    master.wait_window(dlg)
    return dlg.result


class AppPicker(tk.Toplevel):
    """Choose an app from the Start menu, from running programs, or a file."""

    def __init__(self, master: tk.Misc, current: str = "") -> None:
        super().__init__(master)
        self.result: appsmod.Candidate | None = None
        self._current = current
        _dialog(self, "Choose the app to protect")
        self.resizable(True, True)
        owner = master.winfo_toplevel()
        if owner.winfo_viewable():  # a hidden owner would hide this window too
            self.transient(owner)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        body = ttk.Frame(self, padding=(px(24), px(22), px(24), px(18)))
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        _header(body, "Choose an app", "Tip: for apps that start through a launcher or "
                "updater, open the app first and pick it under Running apps.", wrap=560).grid(
            row=0, column=0, sticky="ew", pady=(0, px(16)))
        self.search_var = tk.StringVar()
        search = ttk.Entry(body, textvariable=self.search_var, width=40)
        search.grid(row=1, column=0, sticky="ew", pady=(0, px(10)))
        self._placeholder(search, "Search apps")
        self.search_var.trace_add("write", lambda *_a: self._show())

        self.tabs = ttk.Notebook(body)
        self.tabs.grid(row=2, column=0, sticky="nsew")
        self._lists: dict[str, tuple[ttk.Treeview, list[appsmod.Candidate]]] = {}
        for key, label in (("start", "Start menu"), ("running", "Running apps")):
            box = ttk.Frame(self.tabs, padding=(0, px(8), 0, 0))
            tree = ttk.Treeview(box, columns=("path",), height=12, selectmode="browse")
            tree.heading("#0", text="App", anchor="w")
            tree.heading("path", text="Program", anchor="w")
            tree.column("#0", width=px(230))
            tree.column("path", width=px(400))
            bar = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
            tree.configure(yscrollcommand=bar.set)
            tree.grid(row=0, column=0, sticky="nsew")
            bar.grid(row=0, column=1, sticky="ns")
            box.columnconfigure(0, weight=1)
            box.rowconfigure(0, weight=1)
            tree.bind("<Double-1>", lambda _e: self._ok())
            self.tabs.add(box, text=label)
            self._lists[key] = (tree, [])

        footer = _footer(self)
        footer.grid(row=1, column=0, sticky="ew")
        footer.columnconfigure(1, weight=1)
        _button(footer, "Browse for a file…", self._browse, icon="folder",
                footer=True).grid(row=0, column=0, sticky="w")
        self.error = ttk.Label(footer, text="", style="Footer.Error.TLabel",
                               wraplength=px(260), justify="left")
        self.error.grid(row=0, column=1, sticky="w", padx=px(12))
        _button(footer, "Refresh", self._fill, icon="refresh", footer=True).grid(
            row=0, column=2, padx=(0, px(8)))
        _button(footer, "Choose", self._ok, accent=True, footer=True,
                default="active").grid(row=0, column=3, padx=(0, px(8)))
        _button(footer, "Cancel", self.destroy, footer=True).grid(row=0, column=4)

        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self._ok())
        self._fill()
        _show(self)
        self.grab_set()

    def _placeholder(self, entry: ttk.Entry, text: str) -> None:
        """Grey hint text in an empty search box."""
        hint = ttk.Label(entry, text=text, style="Hint.TLabel", background=theme.palette().field)
        hint.bind("<Button-1>", lambda _e: entry.focus_set())

        def update(*_a: object) -> None:
            if self.search_var.get() or self.focus_get() is entry:
                hint.place_forget()
            else:
                hint.place(x=px(11), rely=0.5, anchor="w")

        entry.bind("<FocusIn>", update, add="+")
        entry.bind("<FocusOut>", update, add="+")
        self.search_var.trace_add("write", update)
        update()

    def _fill(self) -> None:
        self.configure(cursor="watch")
        self.update_idletasks()
        try:
            for key, source in (("start", appsmod.start_menu_apps),
                                ("running", appsmod.running_apps)):
                tree, _old = self._lists[key]
                try:
                    items = source()
                except Exception:  # show an empty list rather than fail
                    items = []
                self._lists[key] = (tree, items)
            self._show()
        finally:
            self.configure(cursor="")

    def _show(self) -> None:
        """Fill the lists, keeping only apps that match the search."""
        query = self.search_var.get().strip().casefold()
        for tree, items in self._lists.values():
            tree.delete(*tree.get_children())
            for i, cand in enumerate(items):
                if query and query not in cand.name.casefold() \
                        and query not in cand.exe_path.casefold():
                    continue
                tree.insert("", "end", iid=str(i), text=cand.name, values=(cand.exe_path,))

    def _ok(self) -> None:
        key = ("start", "running")[self.tabs.index(self.tabs.select())]
        tree, items = self._lists[key]
        sel = tree.selection()
        if not sel:
            self.error.configure(text="Select an app first.")
            return
        self._accept(items[int(sel[0])])

    def _browse(self) -> None:
        initial = str(Path(self._current).parent) if self._current else None
        chosen = filedialog.askopenfilename(
            parent=self, title="Choose a program or shortcut", initialdir=initial,
            filetypes=[("Programs and shortcuts", "*.exe *.lnk"), ("All files", "*.*")])
        if not chosen:
            return
        cand = appsmod.from_path(str(Path(chosen)))
        if cand is None:
            self.error.configure(text="That shortcut does not point to a program (.exe).")
            return
        self._accept(cand)

    def _accept(self, cand: appsmod.Candidate) -> None:
        err = cfgmod.check_app_path(cand.exe_path)
        if err:
            self.error.configure(text=err)
            return
        self.result = cand
        self.destroy()


def pick_app(master: tk.Misc, current: str = "") -> appsmod.Candidate | None:
    dlg = AppPicker(master, current)
    master.wait_window(dlg)
    return dlg.result


def run_setup(master: tk.Misc, defaults: SetupDefaults, **kwargs: object) -> SetupResult | None:
    dlg = SetupDialog(master, defaults, **kwargs)  # type: ignore[arg-type]
    master.wait_window(dlg)
    return dlg.result


# --- Icon and tray -------------------------------------------------------------

def make_icon(size: int = 64) -> Any:
    """A padlock drawn with Pillow (no image file is shipped): a blue body
    with a soft gradient, a silver shackle and a keyhole, smoothed by
    drawing at 4x and scaling down."""
    from PIL import Image, ImageDraw

    ss = 4
    S = size * ss
    u = S / 64
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((19 * u, 4 * u, 45 * u, 40 * u), radius=13 * u,
                        outline=(200, 207, 220, 255), width=max(ss, round(6.5 * u)))
    body = (8 * u, 26 * u, 56 * u, 61 * u)
    gradient = Image.new("RGBA", (S, S))
    top, bottom = (77, 141, 255), (29, 78, 216)
    gd = ImageDraw.Draw(gradient)
    for y in range(int(body[1]), int(body[3]) + 1):
        t = (y - body[1]) / (body[3] - body[1])
        gd.line((0, y, S, y), fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom))
                + (255,))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle(body, radius=9 * u, fill=255)
    img.paste(gradient, (0, 0), mask)
    d.ellipse((27 * u, 36 * u, 37 * u, 46 * u), fill=(255, 255, 255, 245))
    d.rounded_rectangle((29.5 * u, 42 * u, 34.5 * u, 53 * u), radius=2.5 * u,
                        fill=(255, 255, 255, 245))
    return img.resize((size, size), Image.LANCZOS)


def set_window_icon(root: tk.Tk) -> Any:
    """Use the padlock for every window. Returns the PhotoImages (keep a reference)."""
    try:
        photos = []
        for size in (64, 32, 16):
            buf = io.BytesIO()
            make_icon(size).save(buf, format="PNG")
            photos.append(tk.PhotoImage(master=root,
                                        data=base64.b64encode(buf.getvalue()).decode("ascii")))
        root.iconphoto(True, *photos)
        return photos
    except Exception:  # cosmetic only: never stop the launcher over an icon
        return None


TRAY_SHOW = "show"
TRAY_LOCK = "lock"
TRAY_SETTINGS = "settings"
TRAY_QUIT = "quit"
TRAY_OPEN_PREFIX = "open:"  # + app key


class Tray:
    """Notification-area icon. Menu clicks arrive on pystray's own thread, so
    they are only forwarded to *post*; the tk thread acts on them."""

    def __init__(self, post: Callable[[str], None],
                 apps: list[tuple[str, str]] = ()) -> None:  # type: ignore[assignment]
        """*apps*: (key, name) pairs for the Open submenu. The menu is fixed
        once built; create a new Tray when the app list changes."""
        import pystray

        self._post = post
        item = pystray.MenuItem
        open_items = [item(name.replace("&", "&&"), self._cb(TRAY_OPEN_PREFIX + key))
                      for key, name in apps]
        menu = pystray.Menu(
            # Always enabled: pystray does not re-read enabled= when the menu
            # opens, and unlocking does nothing when nothing is hidden anyway.
            item("Unlock…", self._cb(TRAY_SHOW), default=True),
            item("Open", pystray.Menu(*open_items), enabled=bool(open_items)),
            item("Lock now", self._cb(TRAY_LOCK)),
            pystray.Menu.SEPARATOR,
            item("Settings…", self._cb(TRAY_SETTINGS)),
            item("Quit PinLock…", self._cb(TRAY_QUIT)),
        )
        self._icon = pystray.Icon("PinLock", make_icon(64), APP_TITLE, menu)
        self._thread: threading.Thread | None = None

    def _cb(self, action: str) -> Callable[..., None]:
        return lambda _icon, _item: self._post(action)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._icon.run, name="tray", daemon=True)
        self._thread.start()

    def notify(self, message: str) -> None:
        """A notification from the tray icon (ignored if not possible)."""
        try:
            if self._icon.visible:
                # Windows' limits: 256 characters of text, 64 of title.
                self._icon.notify(message[:255], APP_TITLE[:63])
        except Exception:
            pass  # a missing notification must never break PinLock

    def stop(self) -> None:
        try:
            self._icon.stop()
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(2.0)
