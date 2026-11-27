"""Entry point: first-run setup, PIN check, then launch Mullvad Browser."""

from __future__ import annotations

import ctypes
import os
import queue
import sys
import time
import tkinter as tk
import traceback
from ctypes import wintypes
from tkinter import messagebox
from typing import Callable

from . import config as cfgmod
from . import crypto, ui, watcher

MUTEX_NAME = "Local\\MullvadLocker.SingleInstance"
ACTIVATE_EVENT_NAME = "Local\\MullvadLocker.Activate"
ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
ASFW_ANY = 0xFFFFFFFF

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateEventW.restype = wintypes.HANDLE
_kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.OpenEventW.restype = wintypes.HANDLE
_kernel32.SetEvent.argtypes = [wintypes.HANDLE]
_kernel32.SetEvent.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


def _create_activate_event() -> int | None:
    """Auto-reset event a second launch sets to ask us to show the PIN prompt."""
    return _kernel32.CreateEventW(None, False, False, ACTIVATE_EVENT_NAME) or None


def _signal_running_instance() -> bool:
    handle = _kernel32.OpenEventW(EVENT_MODIFY_STATE, False, ACTIVATE_EVENT_NAME)
    if not handle:
        return False
    # We were just started by the user, so we may set the foreground; pass
    # that right on so the running launcher's PIN prompt gets keyboard focus.
    ctypes.windll.user32.AllowSetForegroundWindow(wintypes.DWORD(ASFW_ANY))
    try:
        return bool(_kernel32.SetEvent(handle))
    finally:
        _kernel32.CloseHandle(handle)


class LockError(Exception):
    """A running Mullvad Browser could not be closed or hidden."""


def _set_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor aware
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def _acquire_single_instance() -> int | None:
    """Return the mutex handle, or None if another launcher is already running."""
    handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return None
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        return None
    return handle


def _first_run(root: tk.Tk) -> cfgmod.Config | None:
    defaults = ui.SetupDefaults(browser_path=cfgmod.detect_browser_path() or "")
    res = ui.run_setup(root, defaults)
    if res is None or res.pin is None:
        return None
    cfg = cfgmod.Config(
        browser_path=res.browser_path,
        pin=crypto.hash_pin(res.pin),
        pin_kind=res.pin_kind,
        idle_timeout_s=res.idle_timeout_s,
        hotkey=res.hotkey,
        lock_action=res.lock_action,
    )
    cfgmod.save(cfg)
    return cfg


def _persist(cfg: cfgmod.Config) -> None:
    # Retry briefly: antivirus or sync tools can hold the file for a moment.
    # If every try fails, the lockout is still enforced in memory.
    for attempt in range(3):
        try:
            cfgmod.save(cfg)
            return
        except OSError:
            if attempt < 2:
                time.sleep(0.1)


def _previously_hidden(pids: set[int]) -> list[int]:
    """Mullvad windows we hid in an earlier run that was killed or crashed."""
    remembered = set(cfgmod.load_hidden_windows())
    if not remembered:
        return []
    return [h for h in watcher.browser_windows(pids, include_hidden=True)
            if h in remembered and not watcher.is_visible(h)]


def _lock_existing(cfg: cfgmod.Config) -> list[int]:
    """Lock a Mullvad that is already running. Returns the windows now hidden."""
    path = cfg.browser_path
    pids = watcher.find_browser_pids(path)
    if not pids:
        cfgmod.clear_hidden_windows()
        return []
    if cfg.lock_action == "close" and watcher.close_browser(path):
        cfgmod.clear_hidden_windows()
        return []
    # Cover mode, or closing failed: hide whatever is still on screen.
    pids = watcher.find_browser_pids(path)
    hidden = _previously_hidden(pids)
    hidden += watcher.hide_windows(watcher.browser_windows(pids))
    if hidden:
        cfgmod.save_hidden_windows(hidden)
    if watcher.browser_windows(watcher.find_browser_pids(path)):
        raise LockError("Mullvad Browser windows are still visible")
    return hidden


def _close_hidden(cfg: cfgmod.Config) -> None:
    if watcher.close_browser(cfg.browser_path):
        cfgmod.clear_hidden_windows()


def run(root: tk.Tk, activate_event: int | None = None) -> int:
    try:
        cfg = cfgmod.load()
    except cfgmod.ConfigError as exc:
        messagebox.showerror(
            ui.APP_TITLE,
            f"The settings file could not be read:\n\n{exc}\n\n"
            f"To start over, delete:\n{cfgmod.config_path()}",
            parent=root)
        return 1

    just_set_up = cfg is None
    if cfg is None:
        cfg = _first_run(root)
        if cfg is None:
            return 0

    err = cfgmod.check_browser_path(cfg.browser_path)
    if err:
        messagebox.showerror(ui.APP_TITLE, f"Cannot start Mullvad Browser.\n\n{err}", parent=root)
        return 1

    guard = crypto.PinGuard(cfg.pin, cfg, persist=lambda: _persist(cfg))
    if just_set_up:
        # The PIN was just chosen; restore anything left hidden by an old run.
        hidden = _previously_hidden(watcher.find_browser_pids(cfg.browser_path))
    else:
        try:
            hidden = _lock_existing(cfg)
        except LockError:
            messagebox.showerror(
                ui.APP_TITLE,
                "Mullvad Browser is already running and could not be locked.\n\n"
                "Close it yourself, then start Mullvad Locker again.",
                parent=root)
            return 1

        try:
            unlocked = ui.ask_pin(root, guard)
        except BaseException:
            if hidden:
                _close_hidden(cfg)  # fail closed
            raise
        if not unlocked:
            if hidden:
                _close_hidden(cfg)
            return 0

    if hidden:
        watcher.show_windows(hidden)
        cfgmod.clear_hidden_windows()
    else:
        # If Mullvad is still running, this just opens a new window in it.
        watcher.launch_browser(cfg.browser_path)
    return App(root, cfg, guard, activate_event).run()


EVENT_TRAY = "tray"  # payload: one of the ui.TRAY_* actions


class App:
    """Runs in the background after unlock: idle timer, hotkey, minimize lock,
    tray menu, "launcher started again" requests, and exit when Mullvad is gone."""

    EVENTS_MS = 50
    IDLE_MS = 1000
    BROWSER_MS = 1500
    STARTUP_GRACE_S = 30.0  # how long to wait for a freshly launched browser
    EXIT_CONFIRM_S = 8.0  # browser must stay gone this long (covers restarts/updates)

    def __init__(self, root: tk.Tk, cfg: cfgmod.Config, guard: crypto.PinGuard,
                 activate_event: int | None = None) -> None:
        self.root = root
        self.cfg = cfg
        self.guard = guard
        # The browser being protected; a path changed in Settings is used next start.
        self.browser_path = cfg.browser_path
        self.locked = False  # full lock: cover overlay showing
        self.overlay: ui.CoverOverlay | None = None
        self.prompt: ui.PinDialog | None = None  # PIN to show hidden windows
        self.task: ui.PinDialog | ui.SetupDialog | None = None  # tray Settings/Quit
        self.tray: ui.Tray | None = None
        self.hidden: list[int] = []  # windows we hid, top-most first
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.idle = watcher.IdleTimer(cfg.idle_timeout_s)
        self.minimize = watcher.MinimizeGuard(
            watcher.BrowserMatcher(cfg.browser_path), hide=watcher.hide_window_async,
            post=self.events.put, mode=cfg.lock_action)
        self.thread = watcher.EventThread(
            self.events, cfgmod.parse_hotkey(cfg.hotkey), self.minimize, activate_event)
        self._started = time.monotonic()
        self._seen_browser = False
        self._absent_since: float | None = None
        root.report_callback_exception = self._callback_error  # type: ignore[assignment]

    def run(self) -> int:
        self.thread.start_and_wait()
        # Arm the polls first, so locking works even while a warning is open.
        self.root.after(self.EVENTS_MS, self._poll_events)
        self.root.after(self.IDLE_MS, self._poll_idle)
        self.root.after(self.BROWSER_MS, self._poll_browser)
        try:
            self.tray = ui.Tray(post=lambda action: self.events.put((EVENT_TRAY, action)))
            self.tray.start()
        except Exception:
            log_error(traceback.format_exc())
            self.tray = None
            self.root.after_idle(lambda: messagebox.showwarning(
                ui.APP_TITLE, "The tray icon could not be created. Locking still works; "
                "to quit, close Mullvad Browser.", parent=self.root))
        try:
            self.root.mainloop()
        finally:
            self.thread.stop()
            if self.tray is not None:
                self.tray.stop()
            if self.overlay is not None:
                self.overlay.destroy()
        return 0

    # --- polling ---------------------------------------------------------
    # Each poll re-arms itself in `finally`, so one exception cannot stop it.

    def _poll_events(self) -> None:
        try:
            while True:
                try:
                    kind, payload = self.events.get_nowait()
                except queue.Empty:
                    break
                self._handle_event(kind, payload)
            self._enforce_hidden()
        except Exception:
            log_error(traceback.format_exc())
        finally:
            self.root.after(self.EVENTS_MS, self._poll_events)

    def _handle_event(self, kind: str, payload: object) -> None:
        if kind == watcher.EVENT_HOTKEY:
            self.lock()
        elif kind == watcher.EVENT_HIDDEN_ON_MINIMIZE:
            self._remember_hidden(int(payload))  # type: ignore[call-overload]
        elif kind == watcher.EVENT_RESTORE_ATTEMPT:
            self._remember_hidden(int(payload))  # type: ignore[call-overload]
            self._ask_pin(close_on_fail=self.cfg.lock_action == "close")
        elif kind == watcher.EVENT_ACTIVATE:
            self._on_activate()
        elif kind == EVENT_TRAY:
            self._on_tray(str(payload))
        elif kind == watcher.EVENT_HOTKEY_FAILED:
            # Shown from its own callback: a modal box inside this poll would
            # hold up tray clicks and hotkey presses until it is dismissed.
            self.root.after_idle(lambda: messagebox.showwarning(
                ui.APP_TITLE,
                f"The lock hotkey {self.cfg.hotkey} could not be registered "
                f"(Windows error {payload}). Another program is probably using it.\n\n"
                "Idle locking still works. Choose a different hotkey in Settings.",
                parent=self.root))
        elif kind == watcher.EVENT_THREAD_ERROR:
            log_error(f"event thread: {payload}")

    def _poll_idle(self) -> None:
        try:
            if not self.locked and self.idle.check():
                self.lock()
        except Exception:
            log_error(traceback.format_exc())
        finally:
            self.root.after(self.IDLE_MS, self._poll_idle)

    def _poll_browser(self) -> None:
        try:
            pids = watcher.find_browser_pids(self.browser_path)
        except Exception:
            log_error(traceback.format_exc())
            pids = {0}  # unknown: assume still running rather than quitting
        if pids:
            self._seen_browser = True
            self._absent_since = None
        else:
            now = time.monotonic()
            if self._absent_since is None:
                self._absent_since = now
            gone_long_enough = now - self._absent_since >= self.EXIT_CONFIRM_S
            if gone_long_enough and (
                    self._seen_browser or now - self._started > self.STARTUP_GRACE_S):
                # Mullvad was closed or crashed: nothing left to protect.
                self.quit()
                return
        self.root.after(self.BROWSER_MS, self._poll_browser)

    # --- minimize lock and second launch -----------------------------------

    def _enforce_hidden(self) -> None:
        """Re-hide any locked window that something else made visible again
        (e.g. Mullvad raising itself to open a link from another app)."""
        revealed = [h for h in self.hidden if watcher.is_visible(h)]
        for hwnd in revealed:
            watcher.hide_window_async(hwnd)
        if revealed and not self.locked:
            self._ask_pin(close_on_fail=self.cfg.lock_action == "close")

    def _remember_hidden(self, hwnd: int) -> None:
        if hwnd not in self.hidden:
            self.hidden.insert(0, hwnd)
            _quietly(cfgmod.save_hidden_windows, self.hidden)

    def _ask_pin(self, *, close_on_fail: bool) -> None:
        """PIN prompt for hidden windows. With *close_on_fail* (close mode), a
        wrong PIN or Cancel closes Mullvad."""
        if self.locked:
            return  # the cover overlay already asks, and restores everything
        if self.prompt is not None:
            self.prompt.bring_to_front()
            return
        self.prompt = ui.PinDialog(
            self.root, self.guard, "Mullvad Browser is locked. Enter your PIN to show it.",
            on_done=lambda ok: self._prompt_done(ok, close_on_fail),
            fail_on_wrong=close_on_fail,
            cancel_text="Close Mullvad" if close_on_fail else "Cancel")

    def _prompt_done(self, ok: bool, close_on_fail: bool) -> None:
        self.prompt = None
        if ok:
            self._restore_hidden()
        elif close_on_fail:
            self._fail_closed()
        # cover mode + Cancel: the windows simply stay hidden

    def _on_activate(self) -> None:
        if self.overlay is not None:
            self.overlay.focus()
        elif self.prompt is not None:
            self.prompt.bring_to_front()
        elif self.hidden:
            self._ask_pin(close_on_fail=self.cfg.lock_action == "close")

    def _restore_hidden(self) -> None:
        self.locked = False
        self.idle.reset()
        hidden, self.hidden = self.hidden, []
        # Unlocked by PIN: our own restore of these must not re-lock them.
        self.minimize.release(hidden)
        watcher.show_windows(hidden)
        _quietly(cfgmod.clear_hidden_windows)

    # --- tray menu ---------------------------------------------------------

    def _on_tray(self, action: str) -> None:
        if action == ui.TRAY_LOCK:
            self.lock()
        elif action == ui.TRAY_SHOW:
            self._on_activate()
        elif action in (ui.TRAY_SETTINGS, ui.TRAY_QUIT):
            if self.overlay is not None:
                self.overlay.focus()  # unlock the screen first
            elif self.prompt is not None:
                self.prompt.bring_to_front()  # answer the unlock prompt first
            elif self.task is not None:
                self.task.bring_to_front()
            else:
                self._open_tray_pin(action)

    def _open_tray_pin(self, action: str) -> None:
        if action == ui.TRAY_SETTINGS:
            text, then = "Enter your PIN to open Settings.", self._settings_pin_done
        else:
            text, then = ("Enter your PIN to quit Mullvad Locker. Mullvad Browser stays "
                          "open but will no longer be locked."), self._quit_pin_done
        # In close mode a locked Mullvad gets one try, here as everywhere else:
        # otherwise the tray would be a way to keep guessing with it running.
        strict = self.cfg.lock_action == "close" and bool(self.hidden or self.minimize.pending())
        if strict:
            text += " A wrong PIN closes Mullvad Browser."

        def done(ok: bool) -> None:
            if not ok and strict:
                self.task = None
                self._fail_closed()
            else:
                then(ok)

        self.task = ui.PinDialog(self.root, self.guard, text, on_done=done, fail_on_wrong=strict,
                                 cancel_text="Close Mullvad" if strict else "Cancel")

    def _quit_pin_done(self, ok: bool) -> None:
        self.task = None
        if ok and not self.locked:
            self._restore_hidden()  # never leave windows stranded hidden
            self.quit()

    def _settings_pin_done(self, ok: bool) -> None:
        self.task = None
        if not ok or self.locked:
            return
        cfg = self.cfg
        self.task = ui.SetupDialog(
            self.root,
            ui.SetupDefaults(browser_path=cfg.browser_path, pin_kind=cfg.pin_kind,
                             idle_timeout_s=cfg.idle_timeout_s, hotkey=cfg.hotkey,
                             lock_action=cfg.lock_action),
            pin_required=False, title="Mullvad Locker settings", on_done=self._settings_done)

    _SETTING_FIELDS = ("pin", "pin_kind", "browser_path", "idle_timeout_s", "hotkey",
                       "lock_action")

    def _settings_done(self, res: ui.SetupResult | None) -> None:
        self.task = None
        if res is None:
            return
        cfg = self.cfg
        old = {f: getattr(cfg, f) for f in self._SETTING_FIELDS}
        new_record = crypto.hash_pin(res.pin) if res.pin is not None else None
        if new_record is not None:
            cfg.pin = new_record
        cfg.pin_kind = res.pin_kind
        cfg.browser_path = res.browser_path
        cfg.idle_timeout_s = res.idle_timeout_s
        cfg.hotkey = res.hotkey
        cfg.lock_action = res.lock_action
        try:
            cfgmod.save(cfg)
        except (OSError, cfgmod.ConfigError) as exc:
            for field, value in old.items():
                setattr(cfg, field, value)
            messagebox.showerror(ui.APP_TITLE, f"Settings could not be saved:\n\n{exc}",
                                 parent=self.root)
            return
        # Apply right away.
        if new_record is not None:
            self.guard.set_record(new_record)
        self.idle.timeout_s = cfg.idle_timeout_s
        self.idle.reset()
        self.minimize.mode = cfg.lock_action
        if cfg.hotkey != old["hotkey"]:
            self.thread.set_hotkey(cfgmod.parse_hotkey(cfg.hotkey))
        if os.path.normcase(cfg.browser_path) != os.path.normcase(str(old["browser_path"])):
            messagebox.showinfo(
                ui.APP_TITLE, "The new Mullvad Browser location will be used the next "
                "time you start Mullvad Locker.", parent=self.root)

    # --- full lock (hotkey / idle) ---------------------------------------

    def lock(self) -> None:
        if self.locked:
            return
        self.locked = True
        self._dismiss_dialogs()
        try:
            if self.cfg.lock_action == "close":
                if watcher.close_browser(self.browser_path):
                    _quietly(cfgmod.clear_hidden_windows)
                    self.quit()
                    return
                # Could not close it: fall back to covering.
            self._cover()
        except Exception:
            log_error(traceback.format_exc())
            if self.overlay is None:
                self._fail_closed()

    def _fail_closed(self) -> None:
        """End the session, and always stop the launcher."""
        try:
            watcher.close_browser(self.browser_path)
        except Exception:
            log_error(traceback.format_exc())
        finally:
            self.quit()

    def _cover(self) -> None:
        pids = watcher.find_browser_pids(self.browser_path)
        # Hiding also removes taskbar buttons and Alt+Tab previews.
        newly = watcher.hide_windows(watcher.browser_windows(pids))
        self.hidden = newly + [h for h in self.hidden if h not in newly]
        if self.hidden:
            _quietly(cfgmod.save_hidden_windows, self.hidden)
        self.overlay = ui.CoverOverlay(
            self.root, self.guard, get_monitors=watcher.monitors,
            on_unlock=self._unlocked, on_close_browser=self._close_and_quit)

    def _unlocked(self) -> None:
        self.overlay = None
        self._restore_hidden()

    def _close_and_quit(self) -> None:
        self.overlay = None
        self._fail_closed()

    def _dismiss_dialogs(self) -> None:
        for name in ("prompt", "task"):
            dlg = getattr(self, name)
            if dlg is not None:
                setattr(self, name, None)
                dlg.dismiss()

    def quit(self) -> None:
        self._dismiss_dialogs()
        if self.overlay is not None:
            self.overlay.destroy()
            self.overlay = None
        self.root.quit()

    def _callback_error(self, exc: type[BaseException], val: BaseException, tb: object) -> None:
        log_error("".join(traceback.format_exception(exc, val, tb)))  # type: ignore[arg-type]


def _quietly(fn: Callable[..., object], *args: object) -> None:
    """Run a state-file write; log instead of raising if the disk refuses."""
    try:
        fn(*args)
    except OSError:
        log_error(traceback.format_exc())


def log_error(text: str) -> None:
    log = cfgmod.config_dir() / "error.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')}\n{text}\n")
    except OSError:
        pass


def _report_crash(root: tk.Tk | None) -> None:
    log_error(traceback.format_exc())
    log = cfgmod.config_dir() / "error.log"
    try:
        messagebox.showerror(
            ui.APP_TITLE, f"Mullvad Locker hit an unexpected error.\n\nDetails were saved to:\n{log}",
            parent=root)
    except tk.TclError:
        pass


def self_test(report: str | None = None) -> int:
    """`MullvadLocker.exe --self-test [report.txt]`: check that a build has
    everything it needs, without opening a window, touching Mullvad or the
    settings. Exit code 0 = OK; on failure the traceback goes to *report*
    (a windowed exe has no stderr)."""
    try:
        import io

        import pystray._win32  # noqa: F401  (loaded dynamically by pystray)

        rec = crypto.hash_pin("123456", time_cost=1, memory_cost=1024, parallelism=1)
        assert crypto.verify_pin("123456", rec) and not crypto.verify_pin("654321", rec)
        icon = ui.make_icon(64)
        icon.save(io.BytesIO(), format="PNG")  # window icon
        icon.save(io.BytesIO(), format="ICO")  # pystray's tray icon
        tk.Tcl().eval("info patchlevel")  # Tcl runtime present (creates no window)
        cfgmod.parse_hotkey(cfgmod.DEFAULT_HOTKEY)
        watcher.get_idle_seconds()
        assert watcher.monitors()
        return 0
    except BaseException:
        text = traceback.format_exc()
        if report:
            try:
                with open(report, "w", encoding="utf-8") as fh:
                    fh.write(text)
            except OSError:
                pass
        if sys.stderr is not None:
            sys.stderr.write(text)
        return 3


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--self-test"] and len(args) <= 2:
        return self_test(args[1] if len(args) == 2 else None)
    _set_dpi_awareness()
    mutex = _acquire_single_instance()
    if mutex is None and _signal_running_instance():
        return 0  # the running launcher shows its PIN prompt
    activate_event = _create_activate_event() if mutex is not None else None
    root: tk.Tk | None = None
    try:
        root = tk.Tk()
        root.withdraw()
        root._locker_icon = ui.set_window_icon(root)  # type: ignore[attr-defined]
        if mutex is None:
            messagebox.showinfo(ui.APP_TITLE, "Mullvad Locker is already running.", parent=root)
            return 0
        return run(root, activate_event)
    except Exception:
        _report_crash(root)
        return 1
    finally:
        if root is not None:
            try:
                root.destroy()
            except tk.TclError:
                pass


if __name__ == "__main__":
    sys.exit(main())
