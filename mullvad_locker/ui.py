"""tkinter UI: PIN prompt, cover overlay, setup/settings dialog and tray icon."""

from __future__ import annotations

import base64
import io
import math
import threading
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any, Callable

from . import config as cfgmod
from . import crypto, watcher

APP_TITLE = "Mullvad Locker"
ERROR_COLOR = "#b00020"
HINT_COLOR = "#666666"
COVER_WARNING = ("Cover only hides the screen. Mullvad keeps running underneath, "
                 "so its open tabs stay in memory.")


def format_duration(seconds: float) -> str:
    total = max(0, math.ceil(seconds))
    minutes, secs = divmod(total, 60)
    return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"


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

        ttk.Label(self, text=prompt, wraplength=320).grid(row=0, column=0, columnspan=2, sticky="w")
        self.var = tk.StringVar()
        self.entry = ttk.Entry(self, textvariable=self.var, show="•", width=34)
        self.entry.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 4))
        self.status = ttk.Label(self, text="", foreground=ERROR_COLOR, wraplength=320)
        self.status.grid(row=2, column=0, columnspan=2, sticky="w")
        self.ok_btn = ttk.Button(self, text="Unlock", command=self.submit, default="active")
        self.ok_btn.grid(row=3, column=0, sticky="e", padx=(0, 6), pady=(10, 0))
        ttk.Button(self, text=cancel_text, command=self._cancel).grid(
            row=3, column=1, sticky="w", pady=(10, 0))
        self.columnconfigure(0, weight=1)
        self.columnconfigure(1, weight=1)
        self.entry.bind("<Return>", lambda _e: self.submit())
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._tick()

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


def ask_pin(master: tk.Misc, guard: crypto.PinGuard,
            prompt: str = "Enter your PIN to open Mullvad Browser.") -> bool:
    dlg = PinDialog(master, guard, prompt)
    master.wait_window(dlg)
    return dlg.result


class CoverOverlay:
    """Black, borderless, always-on-top windows over every monitor.

    The PIN panel sits on the primary monitor. This is only a screen cover:
    Mullvad keeps running underneath.
    """

    KEEP_ON_TOP_MS = 500
    MONITOR_CHECK_MS = 2000

    def __init__(self, master: tk.Misc, guard: crypto.PinGuard, *,
                 get_monitors: Callable[[], list[watcher.Monitor]],
                 on_unlock: Callable[[], None], on_close_browser: Callable[[], None]) -> None:
        self._master = master
        self._guard = guard
        self._get_monitors = get_monitors
        self._on_unlock = on_unlock
        self._on_close_browser = on_close_browser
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
                self._panel = PinPanel(win, self._guard, "Mullvad Browser is locked.",
                                       on_success=self._unlock, on_cancel=self._close_browser,
                                       cancel_text="Close Mullvad")
                self._panel.place(relx=0.5, rely=0.4, anchor="center")
            win.bind("<Button-1>", lambda _e: self.focus())
            self._windows.append(win)
        self._master.update_idletasks()
        self.focus()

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

    def _close_browser(self) -> None:
        self.destroy()
        self._on_close_browser()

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
    browser_path: str
    idle_timeout_s: int
    hotkey: str
    lock_action: str


@dataclass(frozen=True)
class SetupDefaults:
    browser_path: str = ""
    pin_kind: str = "numeric"
    idle_timeout_s: int = cfgmod.DEFAULT_IDLE_TIMEOUT_S
    hotkey: str = cfgmod.DEFAULT_HOTKEY
    lock_action: str = cfgmod.DEFAULT_LOCK_ACTION


class SetupDialog(tk.Toplevel):
    """First-run setup; also reused later for Settings (with pin_required=False)."""

    def __init__(self, master: tk.Misc, defaults: SetupDefaults, *,
                 pin_required: bool = True, title: str = "Set up Mullvad Locker",
                 on_done: Callable[[SetupResult | None], None] | None = None) -> None:
        super().__init__(master)
        self.result: SetupResult | None = None
        self._pin_required = pin_required
        self._current_kind = defaults.pin_kind
        self._on_done = on_done
        self._finished = False

        self.title(title)
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        frm = ttk.Frame(self, padding=16)
        frm.grid(sticky="nsew")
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

        # Browser
        section("Mullvad Browser")
        self.path_var = tk.StringVar(value=defaults.browser_path)
        ttk.Entry(frm, textvariable=self.path_var, width=56).grid(
            row=row, column=0, columnspan=2, sticky="ew")
        ttk.Button(frm, text="Browse…", command=self._browse).grid(
            row=row, column=2, sticky="w", padx=(6, 0))
        row += 1
        if not defaults.browser_path:
            ttk.Label(frm, text="Mullvad Browser was not found automatically.",
                      foreground=HINT_COLOR).grid(row=row, column=0, columnspan=3, sticky="w")
            row += 1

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
        ttk.Label(frm, text="When locked:").grid(row=row, column=0, sticky="nw", pady=2)
        actions = ttk.Frame(frm)
        actions.grid(row=row, column=1, columnspan=2, sticky="w", pady=2)
        self.action_var = tk.StringVar(value=defaults.lock_action)
        ttk.Radiobutton(actions, text="Close Mullvad (ends the session; open tabs are lost)",
                        value="close", variable=self.action_var).pack(anchor="w")
        ttk.Radiobutton(actions, text="Cover the screen (Mullvad keeps running)",
                        value="cover", variable=self.action_var).pack(anchor="w")
        ttk.Label(actions, text=COVER_WARNING, foreground=HINT_COLOR,
                  wraplength=380).pack(anchor="w", padx=(20, 0))
        row += 1

        self.error = ttk.Label(frm, text="", foreground=ERROR_COLOR, wraplength=460)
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

    def _browse(self) -> None:
        current = self.path_var.get()
        initial = str(Path(current).parent) if current else None
        chosen = filedialog.askopenfilename(
            parent=self, title="Choose mullvadbrowser.exe", initialdir=initial,
            filetypes=[("Mullvad Browser", cfgmod.BROWSER_EXE), ("Programs", "*.exe")])
        if chosen:
            self.path_var.set(str(Path(chosen)))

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
        path = self.path_var.get().strip().strip('"')
        err = cfgmod.check_browser_path(path)
        if err:
            return err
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
        return SetupResult(pin=new_pin, pin_kind=kind, browser_path=path,
                           idle_timeout_s=minutes * 60, hotkey=hotkey,
                           lock_action=self.action_var.get())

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


class Tray:
    """Notification-area icon. Menu clicks arrive on pystray's own thread, so
    they are only forwarded to *post*; the tk thread acts on them."""

    def __init__(self, post: Callable[[str], None]) -> None:
        import pystray

        self._post = post
        item = pystray.MenuItem
        menu = pystray.Menu(
                # Always enabled: pystray does not re-read enabled= when the menu
            # opens, and showing does nothing when nothing is hidden anyway.
            item("Show Mullvad…", self._cb(TRAY_SHOW), default=True),
            item("Lock now", self._cb(TRAY_LOCK)),
            pystray.Menu.SEPARATOR,
            item("Settings…", self._cb(TRAY_SETTINGS)),
            item("Quit Mullvad Locker…", self._cb(TRAY_QUIT)),
        )
        self._icon = pystray.Icon("MullvadLocker", make_icon(64), APP_TITLE, menu)
        self._thread: threading.Thread | None = None

    def _cb(self, action: str) -> Callable[..., None]:
        return lambda _icon, _item: self._post(action)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._icon.run, name="tray", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        try:
            self._icon.stop()
        except Exception:
            pass
        if self._thread is not None:
            self._thread.join(2.0)
