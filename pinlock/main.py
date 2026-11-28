"""Entry point and the always-on guard.

PinLock runs in the tray. Every protected app starts out locked: as soon as
one of its windows appears - however the app was opened - the window is
hidden and PinLock asks for the PIN. The right PIN unlocks that app until
the next lock (hotkey, idle time, "Lock now") or until the app is closed.
"""

from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
from ctypes import wintypes
from dataclasses import dataclass, field
from tkinter import messagebox
from typing import Callable

from . import config as cfgmod
from . import crypto, theme, ui, watcher, watchdog

MUTEX_NAME = watchdog.GUARD_MUTEX
ACTIVATE_EVENT_NAME = watchdog.object_name("Activate")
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
    """Auto-reset event a second start sets to ask us to show the PIN prompt."""
    return _kernel32.CreateEventW(None, False, False, ACTIVATE_EVENT_NAME) or None


def _signal_running_instance() -> bool:
    handle = _kernel32.OpenEventW(EVENT_MODIFY_STATE, False, ACTIVATE_EVENT_NAME)
    if not handle:
        return False
    # We were just started by the user, so we may set the foreground; pass
    # that right on so the running PinLock's prompt gets keyboard focus.
    ctypes.windll.user32.AllowSetForegroundWindow(wintypes.DWORD(ASFW_ANY))
    try:
        return bool(_kernel32.SetEvent(handle))
    finally:
        _kernel32.CloseHandle(handle)


def _set_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor aware
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def _acquire_single_instance() -> int | None:
    """Return the mutex handle, or None if PinLock is already running."""
    handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return None
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        return None
    return handle


def _first_run(root: tk.Tk) -> cfgmod.Config | None:
    res = ui.run_setup(root, ui.SetupDefaults())
    if res is None or res.pin is None:
        return None
    cfg = cfgmod.Config(
        apps=res.apps,
        pin=crypto.hash_pin(res.pin),
        pin_kind=res.pin_kind,
        idle_timeout_s=res.idle_timeout_s,
        hotkey=res.hotkey,
        lock_on_windows_lock=res.lock_on_windows_lock,
    )
    cfgmod.save(cfg)
    _apply_autostart(root, res.start_at_login)
    return cfg


def _apply_autostart(root: tk.Misc, enabled: bool) -> None:
    try:
        cfgmod.set_autostart(enabled)
    except OSError as exc:
        log_error(traceback.format_exc())
        messagebox.showwarning(
            ui.APP_TITLE, f"Starting PinLock at sign-in could not be "
            f"{'turned on' if enabled else 'turned off'}:\n\n{exc}", parent=root)


def _persist(cfg: cfgmod.Config) -> None:
    # Retry briefly: antivirus or sync tools can hold the file for a moment.
    # If every try fails, the lockout is still enforced in memory.
    for attempt in range(3):
        try:
            cfgmod.save(cfg)
            return
        except cfgmod.ConfigError:
            log_error(traceback.format_exc())
            return
        except OSError:
            if attempt < 2:
                time.sleep(0.1)


def _refresh_versioned_paths(cfg: cfgmod.Config) -> None:
    """Follow apps that updated into a new app-<version> folder. If two
    entries end up as the same program, the later one is dropped."""
    changed = False
    kept: list[cfgmod.AppSpec] = []
    for app in cfg.apps:
        newer = cfgmod.resolve_exe(app.exe_path)
        if newer != app.exe_path:
            app.exe_path = newer
            changed = True
        if any(cfgmod.same_program(app.exe_path, k.exe_path) for k in kept):
            changed = True
            continue
        kept.append(app)
    if changed:
        cfg.apps = kept
        _persist(cfg)


def run(root: tk.Tk, activate_event: int | None = None, *, at_startup: bool = False,
        restarts: int = 0) -> int:
    try:
        cfg = cfgmod.load()
    except cfgmod.ConfigError as exc:
        messagebox.showerror(
            ui.APP_TITLE,
            f"The settings file could not be read:\n\n{exc}\n\n"
            f"To start over, delete:\n{exc.path or cfgmod.config_path()}",
            parent=root)
        return 1

    just_set_up = cfg is None
    if cfg is None:
        cfg = _first_run(root)
        if cfg is None:
            return 0
    elif cfg.migrated_from:
        messagebox.showinfo(
            ui.APP_TITLE,
            "Mullvad Locker is now PinLock. Your settings and PIN were copied over, and "
            f"{cfg.apps[0].name} is protected.\n\nPinLock now runs in the tray and locks "
            "your apps however they are opened.\n\n"
            f"The old settings were left in:\n{cfgmod.legacy_config_dir()}",
            parent=root)
    _refresh_versioned_paths(cfg)
    try:
        cfgmod.refresh_autostart()
    except OSError:
        log_error(traceback.format_exc())

    guard = crypto.PinGuard(cfg.pin, cfg, persist=lambda: _persist(cfg))
    # Right after setup the PIN was just typed: leave open apps alone.
    app = App(root, cfg, guard, activate_event, start_unlocked=just_set_up)
    app.announce = not at_startup  # started by hand: say that PinLock is running
    app.restarted = restarts > 0
    try:
        app.link = watchdog.GuardLink(restarts)
    except Exception:
        log_error(traceback.format_exc())
    return app.run()


EVENT_TRAY = "tray"  # payload: one of the ui.TRAY_* actions
EVENT_CLOSE_FAILED = "close_failed"  # payload: app key


@dataclass
class AppState:
    spec: cfgmod.AppSpec
    key: str
    unlocked: bool = False
    hidden: list[int] = field(default_factory=list)  # windows we hid, top-most first
    running: bool = False
    grace_until: float = 0.0  # unlocked but not started yet: don't relock before this
    shown_window: bool = False  # had an open window since it was unlocked
    no_window_since: float | None = None  # unlocked, but no open main window since then


NOTIFY_MAX = 255  # Windows limits a notification's text to 256 characters


RESTARTED_TEXT = ("PinLock was ended and has started again. Your apps are locked; "
                  "enter the PIN to use them.")


def _announce_text(names: list[str]) -> str:
    tail = " Its padlock icon is in the notification area."
    for shown in range(len(names), 0, -1):
        rest = len(names) - shown
        listed = names[:shown] + ([f"{rest} more"] if rest else [])
        text = f"PinLock is running and protecting {_join_names(listed)}.{tail}"
        if len(text) <= NOTIFY_MAX:
            return text
    return f"PinLock is running and protecting {len(names)} apps.{tail}"


def _join_names(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


class App:
    """The guard: tray icon, hooks, idle timer, PIN prompts."""

    EVENTS_MS = 50
    IDLE_MS = 1000
    SCAN_MS = 500  # fallback scan for windows the show hook missed
    START_GRACE_S = 30.0  # time an unlocked app gets to start before it relocks
    RELOCK_AFTER_S = 1.5  # unlocked app with no open window (closed to tray, minimized): relock
    RECOVER_S = 5.0  # after start: windows a watchdog hid meanwhile are picked up this long

    def __init__(self, root: tk.Tk, cfg: cfgmod.Config, guard: crypto.PinGuard,
                 activate_event: int | None = None, *, start_unlocked: bool = False) -> None:
        self.root = root
        self.cfg = cfg
        self.guard = guard
        self.registry = watcher.AppRegistry()
        self.states: dict[str, AppState] = {}
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.idle = watcher.IdleTimer(cfg.idle_timeout_s)
        self.minimize = watcher.MinimizeGuard(
            self.registry, mode_of=self._mode_of, hide=watcher.hide_window_async,
            post=self.events.put)
        self.show_guard = watcher.ShowGuard(self.registry, hide=watcher.hide_window_async,
                                            post=self.events.put)
        self.thread = watcher.EventThread(
            self.events, cfgmod.parse_hotkey(cfg.hotkey), self.minimize, activate_event,
            self.show_guard)
        self.prompt: ui.PinDialog | None = None  # PIN to unlock waiting apps
        self.waiting: list[str] = []  # app keys the prompt is for
        self.open_after: set[str] = set()  # start these once unlocked (tray "Open")
        self.task: ui.PinDialog | ui.SetupDialog | None = None  # tray Settings/Quit
        self.overlay: ui.CoverOverlay | None = None
        self.cover_keys: list[str] = []  # cover-mode apps behind the overlay
        self.tray: ui.Tray | None = None
        self._closing: set[str] = set()
        self._hide_started: dict[int, float] = {}  # hwnd -> when we first hid it
        self._warned_elevated: set[str] = set()
        self._quitting = False
        self._windows_locked = False
        self._shut_down = False
        self.announce = False
        self.restarted = False  # started again by the watchdog after being ended
        self.link: watchdog.GuardLink | None = None  # keeps a watchdog running
        self._recover = set(cfgmod.load_hidden_windows())  # from a killed earlier run
        self._recover_until = 0.0
        self._sync_apps(unlocked_new=start_unlocked)
        root.report_callback_exception = self._callback_error  # type: ignore[assignment]

    # --- apps ----------------------------------------------------------------

    def _mode_of(self, key: str) -> str:
        st = self.states.get(key)  # called from the hook thread too
        return st.spec.lock_action if st else cfgmod.DEFAULT_LOCK_ACTION

    def _sync_apps(self, *, unlocked_new: bool = False) -> None:
        """Make the guard match cfg.apps (at start and after Settings)."""
        keys = self.registry.set_apps([a.exe_path for a in self.cfg.apps],
                                      new_unlocked=unlocked_new)
        old = self.states
        new: dict[str, AppState] = {}
        for key, spec in zip(keys, self.cfg.apps):
            st = old.get(key)
            if st is None:
                st = AppState(spec=spec, key=key, unlocked=unlocked_new,
                              grace_until=time.monotonic() + self.START_GRACE_S)
            st.spec = spec
            new[key] = st
            self.registry.set_locked(key, not st.unlocked)
        self.states = new
        for key, st in old.items():
            if key not in new:  # no longer protected: give its windows back
                self.minimize.release(st.hidden)
                self.minimize.forget_app(key)
                watcher.show_windows(st.hidden)
                st.hidden = []
        self.waiting = [k for k in self.waiting if k in new]
        self.cover_keys = [k for k in self.cover_keys if k in new]
        self._save_hidden()

    def _names(self, keys: list[str]) -> list[str]:
        return [self.states[k].spec.name for k in keys if k in self.states]

    def _save_hidden(self) -> None:
        hidden = [h for st in self.states.values() for h in st.hidden]
        if hidden:
            _quietly(cfgmod.save_hidden_windows, hidden)
        else:
            _quietly(cfgmod.clear_hidden_windows)

    def _remember_hidden(self, key: str, hwnd: int) -> bool:
        """Track a window we hid, to show it again on unlock. Transient
        windows (tooltips, menus, notifications) stay hidden for good and do
        not count. Returns True if the window is now tracked."""
        st = self.states.get(key)
        if st is None or watcher.is_transient(hwnd):
            return False
        if hwnd not in st.hidden:
            st.hidden.insert(0, hwnd)
            self._hide_started.setdefault(hwnd, time.monotonic())
            self._save_hidden()
        return True

    # --- main loop -------------------------------------------------------------

    def run(self) -> int:
        self.thread.start_and_wait()
        # Guarding from here on: beat the heartbeat the watchdogs watch, and
        # for a few seconds pick up windows a watchdog hid during a restart.
        self._recover_until = time.monotonic() + self.RECOVER_S
        if self.link is not None:
            try:
                self.link.start()
            except Exception:
                log_error(traceback.format_exc())
        # Arm the polls first, so locking works even while a warning is open.
        self.root.after(self.EVENTS_MS, self._poll_events)
        self.root.after(self.IDLE_MS, self._poll_idle)
        self.root.after(0, self._poll_scan)
        self._start_tray()
        if self.announce or self.restarted:
            self.root.after(1500, self._announce)
        missing = [a.name for a in self.cfg.apps if cfgmod.check_app_path(a.exe_path)]
        if missing:
            self.root.after_idle(lambda: messagebox.showwarning(
                ui.APP_TITLE, f"{_join_names(missing)} could not be found. Check the app "
                "list in Settings.", parent=self.root))
        try:
            self.root.mainloop()
        finally:
            self._shutdown()
            if self.overlay is not None:
                self.overlay.destroy()
        return 0

    def _announce(self) -> None:
        if self.tray is not None:
            self.tray.notify(RESTARTED_TEXT if self.restarted
                             else _announce_text([a.name for a in self.cfg.apps]))

    def _start_tray(self) -> None:
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        try:
            self.tray = ui.Tray(post=lambda action: self.events.put((EVENT_TRAY, action)),
                                apps=[(st.key, st.spec.name) for st in self.states.values()])
            self.tray.start()
        except Exception:
            log_error(traceback.format_exc())
            self.tray = None
            self.root.after_idle(lambda: messagebox.showwarning(
                ui.APP_TITLE, "The tray icon could not be created. Locking still works, "
                "but Settings and Quit are not available.", parent=self.root))

    # Each poll re-arms itself in `finally`, so one exception cannot stop it.

    def _poll_events(self) -> None:
        if self._quitting:
            return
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
        elif kind == watcher.EVENT_APP_REVEALED:
            key, hwnd = payload  # type: ignore[misc]
            st = self.states.get(key)
            if st is None:
                return
            if st.unlocked:
                # Hidden while the PIN was being checked, reported after the
                # unlock: it belongs to the unlocked app, so give it back.
                watcher.show_windows([hwnd])
            elif self._remember_hidden(key, hwnd):
                self._request(key)
        elif kind == watcher.EVENT_RESTORE_ATTEMPT:
            key, hwnd = payload  # type: ignore[misc]
            self._remember_hidden(key, hwnd)
            self._request(key)
        elif kind == watcher.EVENT_HIDDEN_ON_MINIMIZE:
            key, hwnd = payload  # type: ignore[misc]
            self._remember_hidden(key, hwnd)
        elif kind == watcher.EVENT_ACTIVATE:
            self._on_activate()
        elif kind == EVENT_TRAY:
            self._on_tray(str(payload))
        elif kind == EVENT_CLOSE_FAILED:
            st = self.states.get(str(payload))
            if st is not None:
                log_error(f"could not close {st.spec.name}; its windows stay hidden")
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
        if self._quitting:
            return
        try:
            if self.idle.check():
                self.lock()
            self._check_windows_lock()
            theme.follow_system()  # Windows switched between light and dark
        except Exception:
            log_error(traceback.format_exc())
        finally:
            self.root.after(self.IDLE_MS, self._poll_idle)

    def _check_windows_lock(self) -> None:
        """Lock every app as soon as Windows locks (Win+L, lock screen)."""
        if not self.cfg.lock_on_windows_lock:
            self._windows_locked = False
            return
        locked = watcher.session_locked()
        if locked is None:
            return
        if locked and not self._windows_locked:
            self.lock()
        self._windows_locked = locked

    def _poll_scan(self) -> None:
        if self._quitting:
            return
        try:
            self._scan()
        except Exception:
            log_error(traceback.format_exc())
        finally:
            self.root.after(self.SCAN_MS, self._poll_scan)

    def _scan(self) -> None:
        """Which apps run; hide any locked app's window the hook missed;
        relock unlocked apps that no longer have an open window."""
        if self._quitting:
            return
        running = self.registry.running()
        now = time.monotonic()
        pending = self.minimize.pending()
        recover = self._recover
        if now < self._recover_until:
            recover = recover | set(cfgmod.load_hidden_windows())
        for key, st in self.states.items():
            pids = running.get(key, set())
            if not pids:
                waiting_to_start = st.unlocked and not st.running and now < st.grace_until
                if (st.running or st.hidden or st.unlocked) and not waiting_to_start:
                    self._app_exited(st)
                continue
            st.running = True
            if recover:
                # Windows hidden by a PinLock that was killed (or by a
                # watchdog meanwhile): keep them hidden until the PIN.
                for hwnd in watcher.app_windows(pids, include_hidden=True):
                    if hwnd in recover and not watcher.is_visible(hwnd):
                        self._remember_hidden(key, hwnd)
                        self._request(key)
            if key in self._closing:
                continue
            if st.unlocked:
                self._check_still_open(st, pids, pending, now)
                continue
            # (minimized windows waiting for the PIN stay on the taskbar)
            shown = watcher.hide_windows([h for h in watcher.app_windows(pids)
                                          if h not in pending])
            tracked = [h for h in shown if self._remember_hidden(key, h)]
            if tracked:
                self._request(key)
            self._check_unhideable(st, pids, now)
        self._recover = set()

    def _check_still_open(self, st: AppState, pids: set[int], pending: dict[int, str],
                          now: float) -> None:
        """An unlocked app that no longer has an open (not minimized) main
        window - its window was closed to the tray, or minimized - is locked
        again, so the next window it shows asks for the PIN. Minimized windows
        keep their own minimize lock."""
        open_windows = [h for h in watcher.app_windows(pids, main_only=True)
                        if not watcher.is_minimized(h) and h not in pending]
        if open_windows:
            st.shown_window = True
            st.no_window_since = None
            return
        if not st.shown_window:
            return  # still starting up
        if st.no_window_since is None:
            st.no_window_since = now
        elif now - st.no_window_since >= self.RELOCK_AFTER_S:
            st.unlocked = False
            st.shown_window = False
            st.no_window_since = None
            self.registry.set_locked(st.key, True)

    UNHIDEABLE_AFTER_S = 1.5

    def _check_unhideable(self, st: AppState, pids: set[int], now: float) -> None:
        """Windows that stay visible although we hid them: the app runs as
        administrator (Windows blocks a normal program from hiding or closing
        it) or it hangs. Cover the screen so its content is not usable, and
        explain the administrator case once."""
        stuck = [h for h in st.hidden if watcher.is_visible(h)
                 and now - self._hide_started.get(h, now) >= self.UNHIDEABLE_AFTER_S]
        if not stuck or st.key in self.cover_keys:
            return
        self._cover([st.key])
        from . import apps as appsmod
        if st.key not in self._warned_elevated and any(
                appsmod._process_elevated(p) for p in pids) and appsmod._process_elevated(None) is False:
            self._warned_elevated.add(st.key)
            name = st.spec.name
            self.root.after_idle(lambda: messagebox.showwarning(
                ui.APP_TITLE, f"{name} is running as administrator, so Windows does not let "
                "PinLock hide or close it. The screen is covered instead.\n\nTo protect it "
                "properly, don't run it as administrator, or run PinLock as administrator "
                "too.", parent=self.root))

    def _app_exited(self, st: AppState) -> None:
        """Closed or crashed: it is locked again the next time it opens."""
        st.running = False
        st.unlocked = False
        st.shown_window = False
        st.no_window_since = None
        self.registry.set_locked(st.key, True)
        self.minimize.forget_app(st.key)
        for hwnd in st.hidden:
            self._hide_started.pop(hwnd, None)
        st.hidden = []
        self._save_hidden()
        if st.key in self.waiting:
            self.waiting.remove(st.key)
            self.open_after.discard(st.key)
            if not self.waiting and self.prompt is not None:
                self.prompt.dismiss()
                self.prompt = None
            else:
                self._update_prompt()

    def _enforce_hidden(self) -> None:
        """Re-hide windows we hid that something showed again, including
        dialogs Windows shows along with a restored owner."""
        all_hidden = {h for st in self.states.values() for h in st.hidden}
        if not all_hidden:
            return
        owned = watcher.owned_windows(all_hidden)
        for st in list(self.states.values()):
            revealed = [h for h in st.hidden if watcher.is_visible(h)]
            mine = [h for h in owned if h not in st.hidden
                    and watcher.window_pid(h) in self._pids_of(st)]
            for hwnd in revealed + mine:
                watcher.hide_window_async(hwnd)
            tracked = []
            for hwnd in mine:  # above its owner when shown again
                if not watcher.is_transient(hwnd):
                    st.hidden.insert(0, hwnd)
                    self._hide_started.setdefault(hwnd, time.monotonic())
                    tracked.append(hwnd)
            if tracked:
                self._save_hidden()
            if revealed or tracked:
                self._request(st.key)

    def _pids_of(self, st: AppState) -> set[int]:
        return {watcher.window_pid(h) for h in st.hidden}

    # --- PIN prompt for locked apps ---------------------------------------------

    def _strict(self, keys: list[str]) -> bool:
        """Close-mode apps with something hidden get one try (wrong = closed)."""
        return any(self.states[k].spec.lock_action == "close" and self.states[k].hidden
                   for k in keys if k in self.states)

    def _prompt_texts(self) -> tuple[str, bool, str]:
        names = self._names(self.waiting)
        opening = [k for k in self.waiting if k in self.open_after
                   and not self.states[k].hidden]
        if opening and len(opening) == len(self.waiting):
            text = f"Enter your PIN to open {_join_names(names)}."
        else:
            verb = "is" if len(names) == 1 else "are"
            text = f"{_join_names(names)} {verb} locked. Enter your PIN to unlock."
        strict = self._strict(self.waiting)
        if strict:
            closing = self._names([k for k in self.waiting if self._strict([k])])
            text += f" A wrong PIN closes {_join_names(closing)}."
            cancel = "Close " + (ui.short_name(closing[0]) if len(closing) == 1 else "them")
        else:
            cancel = "Cancel"
        return text, strict, cancel

    def _request(self, key: str) -> None:
        """Ask for the PIN to unlock *key* (joins an open prompt)."""
        if key not in self.states or key in self._closing:
            return  # (an app being closed may show a "close tabs?" box: ignore)
        if self._quitting:
            return
        joined = key not in self.waiting
        if joined:
            self.waiting.append(key)
        if self.overlay is not None:
            return  # asked for after the cover is unlocked
        if self.prompt is not None:
            if joined:  # don't pull focus again and again for the same app
                self._update_prompt()
                self.prompt.bring_to_front()
            return
        text, strict, cancel = self._prompt_texts()
        self.prompt = ui.PinDialog(self.root, self.guard, text, on_done=self._prompt_done,
                                   fail_on_wrong=strict, cancel_text=cancel)

    def _update_prompt(self) -> None:
        if self.prompt is not None and self.waiting:
            text, strict, cancel = self._prompt_texts()
            self.prompt.retarget(text, fail_on_wrong=strict, cancel_text=cancel)

    def _prompt_done(self, ok: bool) -> None:
        keys, self.waiting = self.waiting, []
        opens, self.open_after = self.open_after & set(keys), self.open_after - set(keys)
        self.prompt = None
        if ok:
            for key in keys:
                self._unlock(key)
            for key in opens:
                st = self.states.get(key)
                if st is not None:
                    _launch(st.spec)
            return
        for key in keys:  # wrong PIN or Cancel
            if self._strict([key]):
                self._close_async(key)
            # cover mode: its windows simply stay hidden

    def _unlock(self, key: str) -> None:
        st = self.states.get(key)
        if st is None:
            return
        st.unlocked = True
        st.shown_window = False
        st.no_window_since = None
        st.grace_until = time.monotonic() + self.START_GRACE_S
        self.registry.set_locked(key, False)
        self.idle.reset()
        hidden, st.hidden = st.hidden, []
        for hwnd in hidden:
            self._hide_started.pop(hwnd, None)
        # Unlocked by PIN: our own restore of these must not re-lock them.
        self.minimize.release(hidden)
        watcher.show_windows(hidden)
        self._save_hidden()

    def _on_activate(self) -> None:
        """PinLock started again, or "Unlock…" in the tray."""
        if self.overlay is not None:
            self.overlay.focus()
        elif self.prompt is not None:
            self.prompt.bring_to_front()
        elif self.task is not None:
            self.task.bring_to_front()
        else:
            hidden = [k for k, st in self.states.items() if st.hidden]
            for key in hidden:
                self._request(key)
            if not hidden:
                self.root.after_idle(lambda: messagebox.showinfo(
                    ui.APP_TITLE, "PinLock is running and nothing is waiting to be "
                    "unlocked.\n\nUse the padlock icon in the taskbar's notification area to "
                    "open apps, lock them or change settings.", parent=self.root))

    def _open(self, key: str) -> None:
        st = self.states.get(key)
        if st is None:
            return
        if st.unlocked:
            _launch(st.spec)
            return
        self.open_after.add(key)
        self._request(key)

    # --- full lock (hotkey / idle / tray) ---------------------------------------

    def lock(self) -> None:
        """Lock every app: close-mode apps are closed, cover-mode apps that
        were open are hidden behind the cover screen."""
        if self._quitting:
            return
        self._dismiss_dialogs()
        self.waiting, self.open_after = [], set()
        try:
            running = self.registry.running()
        except OSError:
            log_error(traceback.format_exc())
            running = {}
        cover: list[str] = []
        for key, st in self.states.items():
            was_unlocked = st.unlocked
            st.unlocked = False
            st.shown_window = False
            st.no_window_since = None
            self.registry.set_locked(key, True)
            pids = running.get(key, set())
            if not pids:
                continue
            try:
                newly = [h for h in watcher.hide_windows(watcher.app_windows(pids))
                         if not watcher.is_transient(h)]
            except OSError:
                log_error(traceback.format_exc())
                newly = []
            now = time.monotonic()
            for hwnd in newly:
                self._hide_started.setdefault(hwnd, now)
            st.hidden = newly + [h for h in st.hidden if h not in newly]
            if st.spec.lock_action == "close":
                self._close_async(key)
            elif was_unlocked and st.hidden:
                cover.append(key)
        self._save_hidden()
        if cover:
            self._cover(cover)

    def _cover(self, keys: list[str]) -> None:
        self.cover_keys += [k for k in keys if k not in self.cover_keys]
        names = self._names(self.cover_keys)
        verb = "is" if len(names) == 1 else "are"
        message = f"{_join_names(names)} {verb} locked."
        close_text = "Close " + (ui.short_name(names[0]) if len(names) == 1 else "them")
        if self.overlay is not None:
            self.overlay.set_message(message, close_text)
            return
        try:
            self.overlay = ui.CoverOverlay(
                self.root, self.guard, message=message, close_text=close_text,
                get_monitors=watcher.monitors, on_unlock=self._cover_unlocked,
                on_close_app=self._cover_close)
        except Exception:
            # No cover: the windows are hidden anyway; nothing is shown unlocked.
            log_error(traceback.format_exc())
            self.cover_keys = []

    def _cover_unlocked(self) -> None:
        self.overlay = None
        keys, self.cover_keys = self.cover_keys, []
        for key in keys:
            self._unlock(key)
        pending = [k for k in self.waiting if k not in keys]
        opens, self.waiting, self.open_after = self.open_after, [], set()
        for key in pending:  # the same PIN covers apps that asked meanwhile
            if key in self.states:
                self._unlock(key)
                if key in opens:
                    _launch(self.states[key].spec)

    def _cover_close(self) -> None:
        self.overlay = None
        keys, self.cover_keys = self.cover_keys, []
        for key in keys:
            self._close_async(key)
        if self.waiting:
            waiting, self.waiting = self.waiting, []
            for key in waiting:
                self._request(key)

    def _close_async(self, key: str) -> None:
        """Close an app without freezing the UI (it may take a few seconds).
        Its windows are already hidden; if it cannot be closed they stay so."""
        st = self.states.get(key)
        if st is None or key in self._closing:
            return
        self._closing.add(key)
        exe, hidden = st.spec.exe_path, list(st.hidden)

        def work() -> None:
            try:
                if not watcher.close_app(exe, hidden):
                    self.events.put((EVENT_CLOSE_FAILED, key))
            except Exception:
                log_error(traceback.format_exc())
            finally:
                self._closing.discard(key)

        threading.Thread(target=work, name=f"close {st.spec.name}", daemon=True).start()

    # --- tray menu ---------------------------------------------------------------

    def _on_tray(self, action: str) -> None:
        if action == ui.TRAY_LOCK:
            self.lock()
        elif action == ui.TRAY_SHOW:
            self._on_activate()
        elif action.startswith(ui.TRAY_OPEN_PREFIX):
            if self.overlay is not None:
                self.overlay.focus()
            else:
                self._open(action[len(ui.TRAY_OPEN_PREFIX):])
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
            text, then = ("Enter your PIN to quit PinLock. Your apps will no longer be "
                          "locked until PinLock runs again."), self._quit_pin_done
        # A close-mode app with locked windows gets one try here as everywhere
        # else: otherwise the tray would be a way to keep guessing.
        pending = set(self.minimize.pending().values())
        at_risk = [k for k, st in self.states.items() if st.spec.lock_action == "close"
                   and (st.hidden or k in pending)]
        strict = bool(at_risk)
        if strict:
            text += f" A wrong PIN closes {_join_names(self._names(at_risk))}."

        def done(ok: bool) -> None:
            if not ok and strict:
                self.task = None
                for key in at_risk:
                    self._close_async(key)
            else:
                then(ok)

        self.task = ui.PinDialog(self.root, self.guard, text, on_done=done, fail_on_wrong=strict,
                                 cancel_text="Close apps" if strict else "Cancel")

    def _quit_pin_done(self, ok: bool) -> None:
        self.task = None
        if ok and self.overlay is None:
            # Stop guarding right now - a message box that happens to be open
            # can keep the main loop from returning for a while - and give
            # every window back only after the hooks are gone.
            self._quitting = True
            if self.link is not None:
                self.link.release()  # a PIN-confirmed Quit: the watchdog lets go
            self._shutdown()
            self.quit()

    def _shutdown(self) -> None:
        """Stop the hooks, give back hidden windows (when quitting) and remove
        the tray icon. Safe to call twice."""
        if self._shut_down:
            return
        self._shut_down = True
        self.thread.stop()
        if self._quitting:
            try:
                self._restore_all()
            except Exception:
                log_error(traceback.format_exc())
        if self.tray is not None:
            self.tray.stop()

    def _restore_all(self) -> None:
        """Quit: show every window we hid, including ones only reported in
        events that were never handled."""
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            if kind in (watcher.EVENT_APP_REVEALED, watcher.EVENT_RESTORE_ATTEMPT,
                        watcher.EVENT_HIDDEN_ON_MINIMIZE):
                key, hwnd = payload  # type: ignore[misc]
                st = self.states.get(key)
                if st is not None and hwnd not in st.hidden and not watcher.is_transient(hwnd):
                    st.hidden.insert(0, hwnd)
        for st in self.states.values():
            hidden, st.hidden = st.hidden, []
            self.minimize.release(hidden)
            watcher.show_windows(hidden)
        _quietly(cfgmod.clear_hidden_windows)

    def _settings_pin_done(self, ok: bool) -> None:
        self.task = None
        if not ok or self.overlay is not None:
            return
        cfg = self.cfg
        self.task = ui.SetupDialog(
            self.root,
            ui.SetupDefaults(apps=tuple(cfg.apps), pin_kind=cfg.pin_kind,
                             idle_timeout_s=cfg.idle_timeout_s, hotkey=cfg.hotkey,
                             lock_on_windows_lock=cfg.lock_on_windows_lock,
                             start_at_login=_autostart_enabled()),
            pin_required=False, title="PinLock settings", on_done=self._settings_done)

    _SETTING_FIELDS = ("pin", "pin_kind", "apps", "idle_timeout_s", "hotkey",
                       "lock_on_windows_lock")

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
        cfg.apps = list(res.apps)
        cfg.idle_timeout_s = res.idle_timeout_s
        cfg.hotkey = res.hotkey
        cfg.lock_on_windows_lock = res.lock_on_windows_lock
        try:
            cfgmod.save(cfg)
        except (OSError, cfgmod.ConfigError) as exc:
            for name, value in old.items():
                setattr(cfg, name, value)
            messagebox.showerror(ui.APP_TITLE, f"Settings could not be saved:\n\n{exc}",
                                 parent=self.root)
            return
        # Apply right away.
        if res.start_at_login != _autostart_enabled():
            _apply_autostart(self.root, res.start_at_login)
        if new_record is not None:
            self.guard.set_record(new_record)
        self.idle.timeout_s = cfg.idle_timeout_s
        self.idle.reset()
        if cfg.hotkey != old["hotkey"]:
            self.thread.set_hotkey(cfgmod.parse_hotkey(cfg.hotkey))
        if [(a.name, a.exe_path) for a in cfg.apps] != [(a.name, a.exe_path) for a in old["apps"]]:
            # Apps just added start unlocked if they are open right now: the
            # PIN was entered to get here.
            self._sync_apps(unlocked_new=True)
            self._start_tray()
        else:
            self._sync_apps()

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


def _autostart_enabled() -> bool:
    try:
        return cfgmod.autostart_active()
    except OSError:
        return False


def _launch(spec: cfgmod.AppSpec) -> None:
    try:
        watcher.launch_app(spec.exe_path, spec.launch)
    except OSError:
        log_error(traceback.format_exc())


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
            ui.APP_TITLE, f"PinLock hit an unexpected error.\n\nDetails were saved to:\n{log}",
            parent=root)
    except tk.TclError:
        pass


def self_test(report: str | None = None) -> int:
    """`PinLock.exe --self-test [report.txt]`: check that a build has
    everything it needs, without opening a window, touching any app or the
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
        hidden = tk.Tk()  # never shown: the theme draws its images in the bundle
        try:
            hidden.withdraw()
            drawn = theme.Theme(hidden, dark=True)
            assert drawn.image("logo") and drawn.image("acc") and drawn.image("icon_add")
        finally:
            hidden.destroy()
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
    if args[:1] == [watchdog.WATCHDOG_FLAG]:
        return watchdog.watchdog_main(args[1:])
    at_startup = cfgmod.STARTUP_FLAG in args
    restarts = 0
    if watchdog.RESTARTED_FLAG in args:
        try:
            restarts = max(0, int(args[args.index(watchdog.RESTARTED_FLAG) + 1]))
        except (IndexError, ValueError):
            restarts = 1
    _set_dpi_awareness()
    mutex = _acquire_single_instance()
    if mutex is None and (at_startup or _signal_running_instance()):
        return 0  # the running PinLock takes it from here
    activate_event = _create_activate_event() if mutex is not None else None
    root: tk.Tk | None = None
    try:
        root = tk.Tk()
        root.withdraw()
        theme.install(root)  # Windows 11 look, light or dark like Windows
        root._locker_icon = ui.set_window_icon(root)  # type: ignore[attr-defined]
        if mutex is None:
            messagebox.showinfo(ui.APP_TITLE, "PinLock is already running.", parent=root)
            return 0
        return run(root, activate_event, at_startup=at_startup, restarts=restarts)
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
