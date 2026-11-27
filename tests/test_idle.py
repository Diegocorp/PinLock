from __future__ import annotations

from unittest import mock

import pytest

from pinlock import watcher


@pytest.mark.parametrize("now,last,expected", [
    (10_000, 4_000, 6_000),
    (5, 0xFFFFFFFF - 4, 10),  # GetTickCount wrapped after ~49.7 days
    (1234, 1234, 0),
])
def test_idle_ms_from_ticks(now: int, last: int, expected: int) -> None:
    assert watcher.idle_ms_from_ticks(now, last) == expected


def test_get_idle_seconds_uses_last_input_info() -> None:
    def fake_last_input(ptr: object) -> int:
        ptr._obj.dwTime = 1_000  # type: ignore[attr-defined]
        return 1

    with mock.patch.object(watcher.user32, "GetLastInputInfo", side_effect=fake_last_input), \
            mock.patch.object(watcher.kernel32, "GetTickCount", return_value=301_000):
        assert watcher.get_idle_seconds() == pytest.approx(300.0)


def test_get_idle_seconds_failure_is_not_idle() -> None:
    with mock.patch.object(watcher.user32, "GetLastInputInfo", return_value=0):
        assert watcher.get_idle_seconds() == 0.0


def test_idle_timer_fires_once_and_rearms() -> None:
    idle = mock.Mock(return_value=0.0)
    timer = watcher.IdleTimer(300, idle_source=idle)
    assert not timer.check()
    idle.return_value = 299.9
    assert not timer.check()
    idle.return_value = 300.0
    assert timer.check()
    idle.return_value = 400.0
    assert not timer.check()  # still idle: do not fire again
    idle.return_value = 1.0
    assert not timer.check()  # user came back: re-armed
    idle.return_value = 301.0
    assert timer.check()


def test_idle_timer_disabled() -> None:
    timer = watcher.IdleTimer(0, idle_source=lambda: 10**9)
    assert not timer.check()


def test_idle_timer_reset() -> None:
    idle = mock.Mock(return_value=500.0)
    timer = watcher.IdleTimer(300, idle_source=idle)
    assert timer.check()
    timer.reset()
    assert timer.check()


def _fake_wts(monkeypatch, values, ok=True):
    import ctypes
    from pinlock import watcher
    buf = (ctypes.c_long * 8)(*values)
    freed = []

    def query(server, session, info, ppbuf, psize):
        if not ok:
            return False
        ppbuf._obj.value = ctypes.addressof(buf)
        psize._obj.value = ctypes.sizeof(buf)
        return True

    monkeypatch.setattr(watcher._wtsapi32, "WTSQuerySessionInformationW", query)
    monkeypatch.setattr(watcher._wtsapi32, "WTSFreeMemory", lambda p: freed.append(p))
    return freed


def test_session_locked_reads_the_lock_flag(monkeypatch):
    from pinlock import watcher
    # Level=1, padding, SessionId, SessionState=WTSActive(0), SessionFlags
    freed = _fake_wts(monkeypatch, [1, 0, 3, 0, 0])
    assert watcher.session_locked() is True  # WTS_SESSIONSTATE_LOCK
    _fake_wts(monkeypatch, [1, 0, 3, 0, 1])
    assert watcher.session_locked() is False  # WTS_SESSIONSTATE_UNLOCK
    _fake_wts(monkeypatch, [1, 0, 3, 0, -1])
    assert watcher.session_locked() is None  # unknown
    _fake_wts(monkeypatch, [1, 0, 3, 0, 0], ok=False)
    assert watcher.session_locked() is None
    assert freed  # the buffer is always given back


def test_session_locked_on_this_machine_is_a_bool():
    from pinlock import watcher
    assert watcher.session_locked() in (True, False, None)
