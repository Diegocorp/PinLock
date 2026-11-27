"""tkinter UI: PIN prompt, cover overlay, setup/settings dialog and tray icon."""

from __future__ import annotations

import base64
import io
import math
import os
import threading
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any, Callable

from . import config as cfgmod
from . import apps as appsmod
from . import crypto, watcher

APP_TITLE = "PinLock"
ERROR_COLOR = "#b00020"
WARN_COLOR = "#9a5b00"
HINT_COLOR = "#666666"
COVER_WARNING = ("Cover only hides the screen. The app keeps running underneath, "
                 "so whatever is open in it stays in memory.")


def format_duration(seconds: float) -> str:
    total = max(0, math.ceil(seconds))
    minutes, secs = divmod(total, 60)
    return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"


def short_name(name: str, limit: int = 24) -> str:
    """For buttons: "Mullvad Browser" stays, very long names are cut."""
    return name if len(name) <= limit else name[:limit - 1].rstrip() + "…"


def _center(win: tk.Toplevel) -> None:
    win.update_idletasks()
    w, h = win.winfo_reqwidth(), win.winfo_reqheight()
    x = (win.winfo_screenwidth() - w) // 2
    y = (win.winfo_screenheight() - h) // 3
    win.geometry(f"+{max(0, x)}+{max(0, y)}")


def _bring_to_front(win: tk.Toplevel) -> None:
    if win.state() != "normal":
        win.deiconify()  # the prompt may have been minimized (e.g. Win+D)
    win.attributes("-topmost", True)
    win.lift()
    win.focus_force()


class PinPanel(ttk.Frame):
    """PIN entry with lockout countdown; used by the dialog and the cover overlay."""

    def __init__(self, master: tk.Misc, guard: crypto.PinGuard, prompt: str, *,
                 on_success: Callable[[], None], on_cancel: Callable[[], None],
                 on_wrong: Callable[[], None] | None = None,
                 cancel_text: str = "Cancel") -> None:
        super().__init__(master, padding=16)
        self.guard = guard
        self._on_success = on_success
        self._on_cancel = on_cancel
        self._on_wrong = on_wrong
        self._locked = False
        self._after_id: str | None = None

        self.prompt_label = ttk.Label(self, text=prompt, wraplength=320)
        self.prompt_label.grid(row=0, column=0, columnspan=2, sticky="w")
        self.var = tk.StringVar()
        self.entry = ttk.Entry(self, textvariable=self.var, show="•", width=34)
        self.entry.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 4))
        self.status = ttk.Label(self, text="", foreground=ERROR_COLOR, wraplength=320)
        self.status.grid(row=2, column=0, columnspan=2, sticky="w")
        self.ok_btn = ttk.Button(self, text="Unlock", command=self.submit, default="active")
        self.ok_btn.grid(row=3, column=0, sticky="e", padx=(0, 6), pady=(10, 0))
        self.cancel_btn = ttk.Button(self, text=cancel_text, command=self._cancel)
        self.cancel_btn.grid(row=3, column=1, sticky="w", pady=(10, 0))
        self.columnconfigure(0, weight=1)
        self.columnconfigure(1, weight=1)
        self.entry.bind("<Return>", lambda _e: self.submit())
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
        self.title(APP_TITLE)
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.panel = PinPanel(self, guard, prompt, on_success=self._success,
                              on_cancel=self._cancel, cancel_text=cancel_text,
                              on_wrong=self._cancel if fail_on_wrong else None)
        self.panel.grid(sticky="nsew")
        self.bind("<Escape>", lambda _e: self._cancel())
        _center(self)
        _bring_to_front(self)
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
    """Black, borderless, always-on-top windows over every monitor.

    The PIN panel sits on the primary monitor. This is only a screen cover:
    the app keeps running underneath.
    """

    KEEP_ON_TOP_MS = 500
    MONITOR_CHECK_MS = 2000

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
        self._layout: list[watcher.Monitor] = []
        self._top_id: str | None = None
        self._mon_id: str | None = None
        self._closed = False
        self._build()
        self._top_id = master.after(self.KEEP_ON_TOP_MS, self._keep_on_top)
        self._mon_id = master.after(self.MONITOR_CHECK_MS, self._check_monitors)

    def _build(self) -> None:
        self._destroy_windows()
        mons = self._get_monitors() or [watcher.Monitor(
            0, 0, self._master.winfo_screenwidth(), self._master.winfo_screenheight(), True)]
        self._layout = list(mons)
        primary = next((m for m in mons if m.primary), mons[0])
        for mon in mons:
            win = tk.Toplevel(self._master, background="black")
            win.overrideredirect(True)
            win.geometry(f"{mon.width}x{mon.height}+{mon.x}+{mon.y}")
            win.attributes("-topmost", True)
            # Alt+F4 / WM_CLOSE must not dismiss the cover.
            win.protocol("WM_DELETE_WINDOW", lambda: None)
            win.bind("<Alt-F4>", lambda _e: "break")
            if mon is primary:
                self._panel = PinPanel(win, self._guard, self._message,
                                       on_success=self._unlock, on_cancel=self._close_app,
                                       cancel_text=self._close_text)
                self._panel.place(relx=0.5, rely=0.4, anchor="center")
            win.bind("<Button-1>", lambda _e: self.focus())
            self._windows.append(win)
        self._master.update_idletasks()
        self.focus()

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

    def destroy(self) -> None:
        if self._closed:
            return
        self._closed = True
        for after_id in (self._top_id, self._mon_id):
            if after_id is not None:
                try:
                    self._master.after_cancel(after_id)
                except tk.TclError:
                    pass
        self._destroy_windows()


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
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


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

        self.title(title)
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        frm = ttk.Frame(self, padding=16)
        frm.grid(sticky="nsew")
        frm.columnconfigure(2, weight=1)  # the wide app list's extra width goes here
        row = 0

        def section(text: str) -> None:
            nonlocal row
            ttk.Label(frm, text=text, font=("Segoe UI", 10, "bold")).grid(
                row=row, column=0, columnspan=3, sticky="w", pady=(10 if row else 0, 4))
            row += 1

        # PIN
        section("PIN" if pin_required else "PIN (leave blank to keep the current one)")
        self.kind_var = tk.StringVar(value=defaults.pin_kind)
        kinds = ttk.Frame(frm)
        kinds.grid(row=row, column=0, columnspan=3, sticky="w")
        ttk.Radiobutton(kinds, text="Numeric PIN (4-8 digits)", value="numeric",
                        variable=self.kind_var).pack(side="left")
        ttk.Radiobutton(kinds, text=f"Password ({crypto.PASSWORD_MIN_LEN}+ characters)",
                        value="password", variable=self.kind_var).pack(side="left", padx=(12, 0))
        row += 1
        self.pin_var = tk.StringVar()
        self.pin2_var = tk.StringVar()
        ttk.Label(frm, text="PIN:").grid(row=row, column=0, sticky="w", pady=2)
        self.pin_entry = ttk.Entry(frm, textvariable=self.pin_var, show="•", width=30)
        self.pin_entry.grid(row=row, column=1, sticky="w", pady=2)
        row += 1
        ttk.Label(frm, text="Confirm:").grid(row=row, column=0, sticky="w", pady=2)
        ttk.Entry(frm, textvariable=self.pin2_var, show="•", width=30).grid(
            row=row, column=1, sticky="w", pady=2)
        row += 1

        # Apps
        section("Apps to protect")
        lst = ttk.Frame(frm)
        lst.grid(row=row, column=0, columnspan=3, sticky="ew")
        self.tree = ttk.Treeview(lst, columns=("action", "path"), height=5, selectmode="browse")
        self.tree.heading("#0", text="App")
        self.tree.heading("action", text="When locked")
        self.tree.heading("path", text="Program")
        self.tree.column("#0", width=150)
        self.tree.column("action", width=110)
        self.tree.column("path", width=260)
        self.tree.grid(row=0, column=0, sticky="ew")
        self.tree.bind("<Double-1>", lambda _e: self._edit())
        side = ttk.Frame(lst)
        side.grid(row=0, column=1, sticky="n", padx=(6, 0))
        ttk.Button(side, text="Add…", command=self._add).pack(fill="x")
        ttk.Button(side, text="Edit…", command=self._edit).pack(fill="x", pady=4)
        ttk.Button(side, text="Remove", command=self._remove).pack(fill="x")
        row += 1
        ttk.Label(frm, text="Each app stays locked until you enter the PIN for it, however it "
                  "is opened.", foreground=HINT_COLOR, wraplength=520).grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(4, 0))
        row += 1
        self._refresh_list()

        # Locking
        section("Locking")
        ttk.Label(frm, text="Lock after idle:").grid(row=row, column=0, sticky="w", pady=2)
        idle = ttk.Frame(frm)
        idle.grid(row=row, column=1, columnspan=2, sticky="w", pady=2)
        self.idle_var = tk.StringVar(value=str(defaults.idle_timeout_s // 60))
        ttk.Spinbox(idle, from_=0, to=cfgmod.MAX_IDLE_TIMEOUT_S // 60, width=6,
                    textvariable=self.idle_var).pack(side="left")
        ttk.Label(idle, text="minutes (0 = off)").pack(side="left", padx=(6, 0))
        row += 1
        ttk.Label(frm, text="Lock hotkey:").grid(row=row, column=0, sticky="w", pady=2)
        self.hotkey_var = tk.StringVar(value=defaults.hotkey)
        ttk.Entry(frm, textvariable=self.hotkey_var, width=20).grid(
            row=row, column=1, sticky="w", pady=2)
        row += 1
        self.winlock_var = tk.BooleanVar(value=defaults.lock_on_windows_lock)
        ttk.Checkbutton(frm, text="Also lock when Windows locks (Win+L)",
                        variable=self.winlock_var).grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(4, 0))
        row += 1
        self.autostart_var = tk.BooleanVar(value=defaults.start_at_login)
        ttk.Checkbutton(frm, text="Start PinLock when I sign in to Windows",
                        variable=self.autostart_var).grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(2, 0))
        row += 1
        ttk.Label(frm, text="PinLock only protects your apps while it is running.",
                  foreground=HINT_COLOR).grid(row=row, column=0, columnspan=3, sticky="w",
                                              padx=(20, 0))
        row += 1
        self.error = ttk.Label(frm, text="", foreground=ERROR_COLOR, wraplength=520)
        self.error.grid(row=row, column=0, columnspan=3, sticky="w", pady=(10, 0))
        row += 1
        buttons = ttk.Frame(frm)
        buttons.grid(row=row, column=0, columnspan=3, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Save", command=self._save, default="active").pack(side="left")
        ttk.Button(buttons, text="Cancel", command=self._cancel).pack(side="left", padx=(6, 0))

        self.bind("<Return>", lambda _e: self._save())
        self.bind("<Escape>", lambda _e: self._cancel())
        _center(self)
        _bring_to_front(self)
        self.pin_entry.focus_set()

    def _refresh_list(self, select: int | None = None) -> None:
        self.tree.delete(*self.tree.get_children())
        for i, app in enumerate(self.apps):
            self.tree.insert("", "end", iid=str(i), text=app.name,
                             values=(ACTION_LABELS.get(app.lock_action, app.lock_action),
                                     app.exe_path))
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
        self.title(title)
        self.resizable(False, False)
        owner = master.winfo_toplevel()
        if owner.winfo_viewable():
            self.transient(owner)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        frm = ttk.Frame(self, padding=16)
        frm.grid(sticky="nsew")

        ttk.Label(frm, text="Name:").grid(row=0, column=0, sticky="w", pady=2)
        self.name_var = tk.StringVar(value=app.name)
        ttk.Entry(frm, textvariable=self.name_var, width=34).grid(row=0, column=1, sticky="w")
        ttk.Label(frm, text="Program:").grid(row=1, column=0, sticky="w", pady=2)
        self.path_var = tk.StringVar(value=app.exe_path)
        self.launch_var = tk.StringVar(value=app.launch)
        ttk.Label(frm, textvariable=self.path_var, wraplength=380).grid(
            row=1, column=1, sticky="w", pady=2)
        ttk.Button(frm, text="Change…", command=self._change).grid(
            row=1, column=2, sticky="nw", padx=(6, 0))
        self.launch_label = ttk.Label(frm, text="", foreground=HINT_COLOR, wraplength=460)
        self.launch_label.grid(row=2, column=0, columnspan=3, sticky="w")
        self.warn_label = ttk.Label(frm, text="", foreground=WARN_COLOR, wraplength=460)
        self.warn_label.grid(row=3, column=0, columnspan=3, sticky="w")

        ttk.Label(frm, text="When locked:").grid(row=4, column=0, sticky="nw", pady=(8, 2))
        actions = ttk.Frame(frm)
        actions.grid(row=4, column=1, columnspan=2, sticky="w", pady=(8, 2))
        self.action_var = tk.StringVar(value=app.lock_action)
        ttk.Radiobutton(actions, text="Close it (ends its session; unsaved work in it "
                        "can be lost)", value="close", variable=self.action_var).pack(anchor="w")
        ttk.Radiobutton(actions, text="Cover the screen (it keeps running)",
                        value="cover", variable=self.action_var).pack(anchor="w")
        ttk.Label(actions, text=COVER_WARNING, foreground=HINT_COLOR,
                  wraplength=360).pack(anchor="w", padx=(20, 0))

        self.error = ttk.Label(frm, text="", foreground=ERROR_COLOR, wraplength=460)
        self.error.grid(row=5, column=0, columnspan=3, sticky="w", pady=(8, 0))
        buttons = ttk.Frame(frm)
        buttons.grid(row=6, column=0, columnspan=3, sticky="e", pady=(8, 0))
        ttk.Button(buttons, text="OK", command=self._ok, default="active").pack(side="left")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="left", padx=(6, 0))
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self.destroy())
        self._refresh_notes()
        _center(self)
        _bring_to_front(self)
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
        path = self.path_var.get()
        notes: list[str] = []
        if path and os.path.isfile(path):
            try:
                notes = appsmod.app_warnings(path)
            except OSError:
                notes = []
        self.warn_label.configure(text="\n".join(f"⚠ {n}" for n in notes))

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
        self.title("Choose the app to protect")
        owner = master.winfo_toplevel()
        if owner.winfo_viewable():  # a hidden owner would hide this window too
            self.transient(owner)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        frm = ttk.Frame(self, padding=12)
        frm.grid(sticky="nsew")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(0, weight=1)

        self.tabs = ttk.Notebook(frm)
        self.tabs.grid(row=0, column=0, columnspan=4, sticky="nsew")
        self._lists: dict[str, tuple[ttk.Treeview, list[appsmod.Candidate]]] = {}
        for key, label in (("start", "Start menu"), ("running", "Running apps")):
            box = ttk.Frame(self.tabs, padding=4)
            tree = ttk.Treeview(box, columns=("path",), height=14, selectmode="browse")
            tree.heading("#0", text="App")
            tree.heading("path", text="Program")
            tree.column("#0", width=220)
            tree.column("path", width=380)
            bar = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
            tree.configure(yscrollcommand=bar.set)
            tree.grid(row=0, column=0, sticky="nsew")
            bar.grid(row=0, column=1, sticky="ns")
            box.columnconfigure(0, weight=1)
            box.rowconfigure(0, weight=1)
            tree.bind("<Double-1>", lambda _e: self._ok())
            self.tabs.add(box, text=label)
            self._lists[key] = (tree, [])
        ttk.Label(frm, text="Tip: for apps that start through a launcher or updater, open the "
                  "app first and pick it under Running apps.", foreground=HINT_COLOR,
                  wraplength=600).grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self.error = ttk.Label(frm, text="", foreground=ERROR_COLOR)
        self.error.grid(row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Button(frm, text="Browse for a file…", command=self._browse).grid(
            row=3, column=0, sticky="w", pady=(8, 0))
        ttk.Button(frm, text="Refresh", command=self._fill).grid(
            row=3, column=1, sticky="e", padx=(0, 6), pady=(8, 0))
        ttk.Button(frm, text="Choose", command=self._ok, default="active").grid(
            row=3, column=2, sticky="e", padx=(0, 6), pady=(8, 0))
        ttk.Button(frm, text="Cancel", command=self.destroy).grid(
            row=3, column=3, sticky="e", pady=(8, 0))
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self._ok())
        self._fill()
        _center(self)
        _bring_to_front(self)
        self.grab_set()

    def _fill(self) -> None:
        self.configure(cursor="watch")
        self.update_idletasks()
        try:
            for key, source in (("start", appsmod.start_menu_apps),
                                ("running", appsmod.running_apps)):
                tree, _old = self._lists[key]
                tree.delete(*tree.get_children())
                try:
                    items = source()
                except Exception:  # show an empty list rather than fail
                    items = []
                for i, cand in enumerate(items):
                    tree.insert("", "end", iid=str(i), text=cand.name, values=(cand.exe_path,))
                self._lists[key] = (tree, items)
        finally:
            self.configure(cursor="")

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
    """A padlock drawn with Pillow, so no image file has to be shipped."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    u = size / 64
    shackle = max(2, round(6 * u))
    d.rounded_rectangle((18 * u, 6 * u, 46 * u, 40 * u), radius=14 * u,
                        outline=(225, 225, 230, 255), width=shackle)
    d.rounded_rectangle((10 * u, 28 * u, 54 * u, 60 * u), radius=6 * u, fill=(41, 77, 161, 255))
    d.ellipse((28 * u, 36 * u, 36 * u, 44 * u), fill=(255, 255, 255, 255))
    d.rectangle((30.5 * u, 42 * u, 33.5 * u, 52 * u), fill=(255, 255, 255, 255))
    return img


def set_window_icon(root: tk.Tk) -> Any:
    """Use the padlock for every window. Returns the PhotoImage (keep a reference)."""
    try:
        buf = io.BytesIO()
        make_icon(64).save(buf, format="PNG")
        photo = tk.PhotoImage(master=root, data=base64.b64encode(buf.getvalue()).decode("ascii"))
        root.iconphoto(True, photo)
        return photo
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
