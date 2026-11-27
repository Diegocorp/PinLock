from __future__ import annotations

from unittest import mock

import pytest

from mullvad_locker import watcher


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
