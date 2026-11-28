"""The watchdogs: restarting the guard after it is ended or frozen, and the
guard's side (heartbeat, keeping both watchdogs running).

Nothing here starts a process or touches a real window: the OS calls are
replaced by a small simulation with its own clock.
"""

from __future__ import annotations

import os
import time
import uuid
from unittest import mock

import pytest

from pinlock import config as cfgmod
from pinlock import main, watchdog, watcher

from conftest import COVER_EXE, key_of

OLD_PID = 1234


@pytest.fixture(autouse=True)
def own_appdata(tmp_path, monkeypatch):
    """Quit flags, hidden windows and logs go to a temp folder."""
    monkeypatch.setenv("APPDATA", str(tmp_path))


class FakeBeat:
    def __init__(self, cells: dict, name: str) -> None:
        self.cells, self.name = cells, name
        cells.setdefault(name, [0, 0])

    def write(self, pid: int) -> None:
        cell = self.cells[self.name]
        cell[0], cell[1] = pid, cell[1] + 1

    def read(self):
        return tuple(self.cells[self.name])

    def close(self) -> None:
        pass


class Launched:
    def __init__(self, guard) -> None:
        self.guard = guard

    def running(self) -> bool:
        return self.guard["alive"]

    def close(self) -> None:
        pass


class Sim:
    """A guard that ends (or freezes) after a while, and restarted guards
    that take UP_S to hold the mutex, BEAT_AT_S to beat and WD_S to have a
    watchdog - unless they are killed first."""

    UP_S, BEAT_AT_S, WD_S = 0.5, 1.0, 2.0

    def __init__(self, monkeypatch, *, ends_after=5.0, freezes_after=None, quit=False,
                 kill_new=(), sleep_jump_at=None, down=False, suspended=False) -> None:
        self.t = 1000.0
        self.t0 = self.t
        self.cells: dict = {}
        self.old = {"alive": True, "frozen": False}
        self.ends_after, self.freezes_after = ends_after, freezes_after
        self.quit, self.down = quit, down
        self.suspended = suspended  # frozen by "Suspend process" (vs hung)
        self.kill_new = list(kill_new)  # seconds after each start: that new guard is killed
        self.sleep_jump_at = sleep_jump_at
        self.new: list[dict] = []
        self.started_args: list[list[str]] = []
        self.terminated = False
        self.hider = mock.Mock()
        self.guard_beat = FakeBeat(self.cells, watchdog.GUARD_BEAT)
        m = mock.Mock()
        m.claim.return_value = 10
        m.open_guard.return_value = (11, 12)
        monkeypatch.setattr(watchdog, "_claim", m.claim)
        monkeypatch.setattr(watchdog, "_open_guard", m.open_guard)
        monkeypatch.setattr(watchdog, "_wait_ms", self._wait_ms)
        monkeypatch.setattr(watchdog, "_signaled", lambda h: self.quit and h == 12)
        monkeypatch.setattr(watchdog, "_close", m.close)
        monkeypatch.setattr(watchdog, "_terminate_handle", self._terminate)
        self.os = m

    # the old guard ------------------------------------------------------------
    def _step_old(self) -> None:
        age = self.t - self.t0
        if self.old["alive"] and age >= self.ends_after:
            self.old["alive"] = False
        if self.freezes_after is not None and age >= self.freezes_after:
            self.old["frozen"] = True
        if self.old["alive"] and not self.old["frozen"]:
            self.guard_beat.write(OLD_PID)

    def _wait_ms(self, handle, ms) -> bool:
        if not self.old["alive"]:
            return True  # already ended: a real wait returns at once
        if self.sleep_jump_at is not None and self.t - self.t0 >= self.sleep_jump_at:
            self.sleep_jump_at = None
            self.t += 30.0  # the PC slept: nobody ran
        self.t += ms / 1000
        self._step_old()
        return not self.old["alive"]

    def _terminate(self, handle) -> None:
        self.terminated = True
        self.old["alive"] = False

    # restarted guards ---------------------------------------------------------
    def start_guard(self, args):
        self.started_args.append(args)
        g = {"t0": self.t, "alive": True, "pid": 5000 + len(self.new),
             "kill_at": self.kill_new.pop(0) if self.kill_new else None}
        self.new.append(g)
        return Launched(g)

    def _current(self):
        return next((g for g in reversed(self.new) if g["alive"]), None)

    def sleep(self, s) -> None:
        self.t += s
        for g in self.new:
            if g["alive"] and g["kill_at"] is not None and self.t - g["t0"] >= g["kill_at"]:
                g["alive"] = False
        g = self._current()
        if g and self.t - g["t0"] >= self.BEAT_AT_S:
            self.guard_beat.write(g["pid"])

    def exists(self, name) -> bool:
        g = self._current()
        if g is None:
            return False
        age = self.t - g["t0"]
        return age >= (self.UP_S if name == watchdog.GUARD_MUTEX else self.WD_S)

    def run(self, restarts=0):
        self.code = watchdog.run_watchdog(
            OLD_PID, restarts, 1, hider=lambda: self.hider, start_guard=self.start_guard,
            exists=self.exists, down=lambda: self.down,
            beat=lambda name: FakeBeat(self.cells, name),
            suspended=lambda pid: self.suspended and self.old["frozen"] and pid == OLD_PID,
            clock=lambda: self.t, sleep=self.sleep)
        return self


# --- watchdog side ------------------------------------------------------------


def test_ended_guard_is_replaced_and_apps_hidden_meanwhile(monkeypatch):
    sim = Sim(monkeypatch).run()
    assert sim.code == 0
    sim.hider.poll.assert_called()
    assert sim.started_args == [[cfgmod.STARTUP_FLAG, watchdog.RESTARTED_FLAG, "1"]]
    # Hiding stops once the new guard beats; done once it has a watchdog.
    sim.hider.set_active.assert_any_call(False)
    sim.hider.stop.assert_called_once()
    assert mock.call(10) in sim.os.close.call_args_list  # the slot was let go


def test_pin_confirmed_quit_lets_pinlock_end(monkeypatch):
    sim = Sim(monkeypatch, quit=True).run()
    assert sim.code == 0
    sim.hider.poll.assert_not_called()
    assert sim.started_args == []


def test_sign_out_does_not_restart(monkeypatch):
    sim = Sim(monkeypatch, down=True).run()
    assert sim.code == 0
    assert sim.started_args == []


def test_slot_already_on_duty(monkeypatch):
    sim = Sim(monkeypatch)
    sim.os.claim.return_value = None
    sim.run()
    assert sim.code == 0
    sim.os.open_guard.assert_not_called()


def test_guard_quit_before_the_watchdog_started(monkeypatch):
    cfgmod.write_quit_flag(OLD_PID)
    sim = Sim(monkeypatch)
    sim.os.open_guard.return_value = (None, None)
    sim.run()
    assert sim.code == 0
    assert sim.started_args == []
    sim.hider.poll.assert_not_called()


def test_guard_ended_before_the_watchdog_started_is_restarted(monkeypatch):
    cfgmod.write_quit_flag(999)  # an older Quit, of another PinLock
    sim = Sim(monkeypatch)
    sim.os.open_guard.return_value = (None, None)
    sim.run(restarts=1)
    assert sim.code == 0
    sim.hider.poll.assert_called()
    assert sim.started_args == [[cfgmod.STARTUP_FLAG, watchdog.RESTARTED_FLAG, "2"]]


def test_late_watchdog_leaves_a_running_guard_alone(monkeypatch):
    sim = Sim(monkeypatch)
    sim.os.open_guard.return_value = (None, None)
    sim.guard_beat.write(7777)  # a new guard is running
    sim.exists = lambda name: True
    sim.run()
    assert sim.started_args == []
    sim.hider.poll.assert_not_called()


def test_frozen_guard_is_ended_and_replaced(monkeypatch):
    sim = Sim(monkeypatch, ends_after=10**6, freezes_after=3.0).run()
    assert sim.terminated
    assert sim.started_args  # replaced
    sim.hider.poll.assert_called()


def test_suspended_guard_is_noticed_within_a_fraction_of_a_second(monkeypatch):
    sim = Sim(monkeypatch, ends_after=10**6, freezes_after=3.0, suspended=True).run()
    assert sim.terminated
    assert sim.new[0]["t0"] - (sim.t0 + 3.0) < watchdog.LATE_S + 0.25


def test_hung_guard_is_ended_only_after_the_full_timeout(monkeypatch):
    sim = Sim(monkeypatch, ends_after=10**6, freezes_after=3.0).run()  # not suspended
    assert sim.new[0]["t0"] - (sim.t0 + 3.0) >= watchdog.STALE_S - watchdog.BEAT_S - 0.05


def test_pc_sleep_is_not_mistaken_for_a_frozen_guard(monkeypatch):
    sim = Sim(monkeypatch, ends_after=40.0, sleep_jump_at=2.0).run()
    assert not sim.terminated  # it only ended later, by itself


def test_quick_endings_count_up(monkeypatch):
    sim = Sim(monkeypatch, ends_after=5.0).run(restarts=2)
    assert sim.started_args[0][-1] == "3"


def test_a_stable_run_resets_the_count(monkeypatch):
    sim = Sim(monkeypatch, ends_after=watchdog.STABLE_S + 1).run(restarts=3)
    assert sim.started_args[0][-1] == "1"


def test_repeated_quick_endings_pause_with_apps_hidden(monkeypatch):
    sim = Sim(monkeypatch, ends_after=5.0).run(restarts=watchdog.QUICK_RESTARTS)
    assert sim.code == 0
    pause = sim.new[0]["t0"] - (sim.t0 + 5.0)
    assert pause >= watchdog.BACKOFF_S - 0.2
    assert sim.hider.poll.call_count >= watchdog.BACKOFF_S / watchdog.DOWN_POLL_S * 0.9


def test_new_guard_killed_while_starting_is_started_again_at_once(monkeypatch):
    sim = Sim(monkeypatch, kill_new=[0.3, 0.7]).run()  # before the mutex, before beating
    assert sim.code == 0
    assert len(sim.started_args) == 3
    starts = [g["t0"] for g in sim.new]
    assert starts[1] - starts[0] < 1.0 and starts[2] - starts[1] < 1.5


def test_new_guard_killed_before_its_watchdog_is_up(monkeypatch):
    sim = Sim(monkeypatch, kill_new=[1.5]).run()  # beating, but no watchdog yet
    assert sim.code == 0
    assert len(sim.started_args) == 2
    calls = [c.args[0] for c in sim.hider.set_active.call_args_list]
    assert False in calls and calls[calls.index(False):].count(True) >= 1  # hiding again


def test_never_gives_up_while_pinlock_keeps_being_ended(monkeypatch):
    sim = Sim(monkeypatch, kill_new=[0.2] * 6).run()
    assert sim.code == 0
    assert len(sim.started_args) == 7
    starts = [g["t0"] for g in sim.new]
    # After QUICK_RESTARTS attempts it pauses between them.
    q = watchdog.QUICK_RESTARTS
    assert starts[q] - starts[q - 1] >= watchdog.BACKOFF_S - 0.2


def test_hide_protected_records_windows_for_the_next_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    cfgmod.save_hidden_windows([7])
    registry = mock.Mock()
    registry.running.return_value = {"a": {1}, "b": {2}}
    monkeypatch.setattr(watcher, "app_windows", lambda pids: [100 + min(pids)])
    monkeypatch.setattr(watcher, "hide_windows", lambda hwnds: list(hwnds))
    recorded: set[int] = set()
    assert watchdog.hide_protected(registry, recorded, extra=[55]) == [101, 102]
    assert cfgmod.load_hidden_windows() == [7, 55, 101, 102]
    cfgmod.clear_hidden_windows()
    watchdog.hide_protected(registry, recorded)  # nothing new: no write
    assert not cfgmod.hidden_state_path().exists()


def test_hide_protected_without_windows_leaves_file_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    registry = mock.Mock()
    registry.running.return_value = {}
    assert watchdog.hide_protected(registry) == []
    assert not cfgmod.hidden_state_path().exists()


# --- heartbeats -----------------------------------------------------------------


def test_pulse_stops_only_after_stale_time():
    p = watchdog.Pulse()
    t = 0.0
    for i in range(5):
        p.see(("x", i), t)
        t += 0.1
    last = t - 0.1
    assert p.alive() and not p.stopped()
    while t - last < watchdog.STALE_S - 0.05:
        p.see(("x", 4), t)
        t += 0.1
    assert not p.stopped()
    for _ in range(3):
        p.see(("x", 4), t)
        t += 0.1
    assert p.stopped() and not p.alive()


def test_pulse_ignores_time_the_observer_was_paused():
    p = watchdog.Pulse()
    p.see(1, 0.0)
    p.see(1, 0.1)
    p.see(1, 30.0)  # we slept 30 s ourselves
    assert not p.stopped()


def test_pulse_needs_a_change_to_count_as_alive():
    p = watchdog.Pulse()
    p.see((OLD_PID, 99), 0.0)
    p.see((OLD_PID, 99), 0.1)
    assert not p.alive()
    p.see((5000, 1), 0.2)
    assert p.alive()


def test_beat_goes_through_shared_memory():
    name = watchdog.object_name("Beat.Test." + uuid.uuid4().hex)
    a, b = watchdog.Beat(name), watchdog.Beat(name)
    try:
        assert b.read() == (0, 0)
        a.write(4321)
        pid, tick = b.read()
        assert pid == 4321 and tick > 0
    finally:
        a.close()
        b.close()


# --- guard side ---------------------------------------------------------------


class Link:
    def __init__(self) -> None:
        self.t = 1000.0
        self.cells: dict = {}
        self.up: set[str] = set()
        self.spawn = mock.Mock(return_value=True)
        self.terminate = mock.Mock(return_value=True)
        self.suspended: set[int] = set()
        self.link = watchdog.GuardLink(
            2, spawn=self.spawn, exists=lambda n: n in self.up, terminate=self.terminate,
            beat=lambda n: FakeBeat(self.cells, n), suspended=lambda pid: pid in self.suspended,
            clock=lambda: self.t)

    def tick(self, dt=0.1):
        self.t += dt
        self.link.tick()

    def wd_beats(self, slot, pid):
        FakeBeat(self.cells, watchdog.slot_beat(slot)).write(pid)


def test_link_keeps_two_watchdogs_and_replaces_an_ended_one():
    L = Link()
    L.tick()
    assert L.spawn.call_args_list == [
        mock.call([watchdog.WATCHDOG_FLAG, str(L.link.pid), "2", str(s)]) for s in watchdog.SLOTS]
    L.tick()  # still starting: not again
    assert L.spawn.call_count == 2
    L.up |= {watchdog.slot_mutex(s) for s in watchdog.SLOTS}
    L.tick()
    L.up.discard(watchdog.slot_mutex(1))  # ended in Task Manager
    L.tick()
    assert L.spawn.call_args == mock.call([watchdog.WATCHDOG_FLAG, str(L.link.pid), "2", "1"])
    assert L.spawn.call_count == 3


def test_link_beats_its_heartbeat():
    L = Link()
    L.tick()
    L.tick()
    pid, tick = L.cells[watchdog.GUARD_BEAT]
    assert pid == L.link.pid and tick == 2


def test_link_retries_a_watchdog_that_never_came_up():
    L = Link()
    L.tick()
    L.tick(watchdog.RESPAWN_AFTER_S)
    assert L.spawn.call_count == 4


def test_link_ends_a_frozen_watchdog():
    L = Link()
    L.up |= {watchdog.slot_mutex(s) for s in watchdog.SLOTS}
    for _ in range(5):
        L.wd_beats(1, 701)
        L.wd_beats(2, 702)
        L.tick()
    for _ in range(int(watchdog.STALE_S / 0.1) + 3):
        L.wd_beats(2, 702)  # slot 1 frozen, slot 2 fine
        L.tick()
    L.terminate.assert_called_once_with(701)


def test_link_ends_a_suspended_watchdog_quickly():
    L = Link()
    L.up |= {watchdog.slot_mutex(s) for s in watchdog.SLOTS}
    for _ in range(5):
        L.wd_beats(1, 701)
        L.wd_beats(2, 702)
        L.tick()
    L.suspended.add(701)
    for _ in range(int(watchdog.LATE_S / 0.1) + 2):
        L.wd_beats(2, 702)
        L.tick()
    L.terminate.assert_called_once_with(701)


def test_process_suspended_sees_a_real_suspended_process():
    import ctypes
    import subprocess
    import sys
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    ntdll = ctypes.WinDLL("ntdll")
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = ctypes.c_void_p
    handle = k32.OpenProcess(0x0800, False, child.pid)  # PROCESS_SUSPEND_RESUME
    try:
        time.sleep(0.3)
        assert not watchdog.process_suspended(child.pid)
        ntdll.NtSuspendProcess(ctypes.c_void_p(handle))
        assert watchdog.process_suspended(child.pid)
        ntdll.NtResumeProcess(ctypes.c_void_p(handle))
        assert not watchdog.process_suspended(child.pid)
        assert not watchdog.process_suspended(os.getpid())
    finally:
        k32.CloseHandle(ctypes.c_void_p(handle))
        child.kill()
        child.wait()


def test_link_clears_an_old_quit_flag_and_sets_it_on_quit():
    cfgmod.write_quit_flag(42)
    L = Link()
    assert cfgmod.read_quit_flag() is None
    L.link.release()
    assert cfgmod.read_quit_flag() == L.link.pid


def test_link_release_signals_quit_and_stops_spawning():
    L = Link()
    L.link.release()
    assert watchdog._signaled(L.link._quit_event)
    L.tick()
    L.spawn.assert_not_called()


def test_terminate_pid_refuses_other_programs(monkeypatch):
    monkeypatch.setattr(watcher, "process_image_path",
                        lambda pid: r"C:\x\PinLock.exe" if pid == os.getpid() else r"C:\x\other.exe")
    assert not watchdog.terminate_pid(999)
    assert not watchdog.terminate_pid(os.getpid())


def test_object_names_have_no_suffix_normally():
    assert watchdog.GUARD_MUTEX == "Local\\PinLock.SingleInstance"  # the installer's AppMutex
    assert main.MUTEX_NAME == watchdog.GUARD_MUTEX
    assert watchdog.quit_event_name(5) == "Local\\PinLock.Quit.5"
    assert watchdog.slot_mutex(2) == "Local\\PinLock.Watchdog.2"


def test_self_command_from_source_runs_the_package():
    argv, cwd = watchdog.self_command(["--watchdog", "1", "0", "1"])
    assert argv[1:] == ["-m", "pinlock", "--watchdog", "1", "0", "1"]
    assert cwd and (__import__("pathlib").Path(cwd) / "pinlock" / "watchdog.py").is_file()


def test_env_block_resets_pyinstaller_environment():
    import ctypes
    block = watchdog._env_block()
    text = ctypes.wstring_at(ctypes.addressof(block), len(block))
    assert "PYINSTALLER_RESET_ENVIRONMENT=1\0" in text
    assert text.endswith("\0\0")


# --- wiring in main -------------------------------------------------------------


def test_main_runs_the_watchdog(monkeypatch):
    run_wd = mock.Mock(return_value=0)
    monkeypatch.setattr(watchdog, "run_watchdog", run_wd)
    monkeypatch.setattr(main, "_acquire_single_instance", mock.Mock(side_effect=AssertionError))
    assert main.main([watchdog.WATCHDOG_FLAG, "42", "1", "2"]) == 0
    run_wd.assert_called_once_with(42, 1, 2)
    assert main.main([watchdog.WATCHDOG_FLAG, "42", "1"]) == 0
    assert run_wd.call_args == mock.call(42, 1, 1)
    assert main.main([watchdog.WATCHDOG_FLAG, "x"]) == 2
    assert main.main([watchdog.WATCHDOG_FLAG, "42", "1", "9"]) == 2


def test_main_passes_restart_count(monkeypatch):
    monkeypatch.setattr(main, "_acquire_single_instance", lambda: 1)
    monkeypatch.setattr(main, "_create_activate_event", lambda: None)
    run = mock.Mock(return_value=0)
    monkeypatch.setattr(main, "run", run)
    assert main.main([cfgmod.STARTUP_FLAG, watchdog.RESTARTED_FLAG, "2"]) == 0
    assert run.call_args.kwargs == {"at_startup": True, "restarts": 2}


def test_quit_releases_the_watchdogs(app):
    app.link = mock.Mock()
    app.thread = mock.Mock()  # (never started here)
    app._quit_pin_done(True)
    app.link.release.assert_called_once()


def test_wrong_quit_pin_keeps_the_watchdogs(app):
    app.link = mock.Mock()
    app._quit_pin_done(False)
    app.link.release.assert_not_called()


def test_restarted_guard_says_so(app):
    app.tray = mock.Mock()
    app.restarted = True
    app._announce()
    app.tray.notify.assert_called_once_with(main.RESTARTED_TEXT)


def test_windows_a_watchdog_hid_during_start_are_picked_up(app, win32):
    key = key_of(COVER_EXE)
    app._recover_until = time.monotonic() + 5
    cfgmod.save_hidden_windows([77])  # written by a watchdog after the guard started
    win32.running.return_value = {key: {1}}
    win32.app_windows.side_effect = lambda pids, **kw: [77] if kw.get("include_hidden") else []
    win32.is_visible.return_value = False
    app._scan()
    assert 77 in app.states[key].hidden
    assert key in app.waiting
