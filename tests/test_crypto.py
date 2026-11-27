from __future__ import annotations

from dataclasses import dataclass

import pytest

from mullvad_locker import crypto

FAST = dict(time_cost=1, memory_cost=64, parallelism=1)


@dataclass
class State:
    failed_attempts: int = 0
    lockout_until: float = 0.0


class Clock:
    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture(scope="module")
def record() -> dict:
    return crypto.hash_pin("1234", **FAST)


def test_roundtrip(record: dict) -> None:
    assert crypto.verify_pin("1234", record)
    assert not crypto.verify_pin("1235", record)
    assert not crypto.verify_pin("", record)


def test_record_has_no_plaintext(record: dict) -> None:
    assert set(record) == {"alg", "time_cost", "memory_cost", "parallelism", "salt", "hash"}
    assert "1234" not in repr(record)


def test_salts_are_unique() -> None:
    a, b = crypto.hash_pin("1234", **FAST), crypto.hash_pin("1234", **FAST)
    assert a["salt"] != b["salt"] and a["hash"] != b["hash"]


def test_default_params_are_argon2id() -> None:
    rec = crypto.hash_pin("1234")
    assert rec["alg"] == "argon2id"
    assert rec["memory_cost"] == 64 * 1024 and rec["time_cost"] == 3
    assert crypto.verify_pin("1234", rec)


def test_unicode_is_normalized() -> None:
    rec = crypto.hash_pin("café-pass", **FAST)
    assert crypto.verify_pin("café-pass", rec)


@pytest.mark.parametrize("change", [
    {"alg": "pbkdf2"},
    {"time_cost": 0},
    {"time_cost": 10_000},
    {"memory_cost": 10**9},
    {"parallelism": True},
    {"salt": "not base64!"},
    {"hash": ""},
])
def test_bad_records_rejected(record: dict, change: dict) -> None:
    with pytest.raises(crypto.PinRecordError):
        crypto.verify_pin("1234", {**record, **change})


def test_missing_field_rejected(record: dict) -> None:
    bad = dict(record)
    del bad["salt"]
    with pytest.raises(crypto.PinRecordError):
        crypto.check_record(bad)


@pytest.mark.parametrize("pin,kind,ok", [
    ("1234", "numeric", True),
    ("12345678", "numeric", True),
    ("123", "numeric", False),
    ("123456789", "numeric", False),
    ("12a4", "numeric", False),
    ("١٢٣٤", "numeric", False),  # Arabic-Indic digits
    ("longenough", "password", True),
    ("short", "password", False),
    (" padded password", "password", False),
    ("x" * 257, "password", False),
    ("1234", "other", False),
])
def test_validate_pin(pin: str, kind: str, ok: bool) -> None:
    assert (crypto.validate_pin(pin, kind) is None) is ok


def test_lockout_schedule() -> None:
    assert [crypto.lockout_delay(n) for n in range(8)] == [0, 0, 0, 30, 120, 600, 600, 600]


def test_guard_lockout_flow(record: dict) -> None:
    clock, state, saves = Clock(), State(), []
    guard = crypto.PinGuard(record, state, persist=lambda: saves.append(1), clock=clock)

    for _ in range(2):
        r = guard.attempt("0000")
        assert r.checked and not r.ok and r.locked_for == 0
    assert guard.attempts_before_delay() == 1
    r = guard.attempt("0000")  # third failure -> 30 s
    assert r.checked and r.locked_for == pytest.approx(30)

    # Even the right PIN is refused (and not checked) while locked out.
    r = guard.attempt("1234")
    assert not r.ok and not r.checked
    assert state.failed_attempts == 3

    clock.t += 30
    r = guard.attempt("0000")  # fourth failure -> 2 min
    assert r.locked_for == pytest.approx(120)
    clock.t += 120
    r = guard.attempt("0000")  # fifth -> 10 min
    assert r.locked_for == pytest.approx(600)
    clock.t += 600
    r = guard.attempt("1234")
    assert r.ok and state.failed_attempts == 0 and state.lockout_until == 0
    assert saves


def test_failure_counted_before_hash(record: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """Killing the process during verification must not give a free attempt."""
    state = State()
    seen: list[int] = []
    guard = crypto.PinGuard(record, state, persist=lambda: seen.append(state.failed_attempts))

    def boom(pin: str, rec: dict) -> bool:
        raise KeyboardInterrupt

    monkeypatch.setattr(crypto, "verify_pin", boom)
    with pytest.raises(KeyboardInterrupt):
        guard.attempt("0000")
    assert state.failed_attempts == 1 and seen == [1]


def test_clock_rollback_is_capped(record: dict) -> None:
    clock = Clock()
    state = State(failed_attempts=5, lockout_until=clock.t + 10 * 24 * 3600)
    guard = crypto.PinGuard(record, state, clock=clock)
    assert guard.remaining() == pytest.approx(600)
    clock.t += 600
    assert guard.remaining() == 0


def test_lockout_persists_across_guards(record: dict) -> None:
    clock, state = Clock(), State()
    g1 = crypto.PinGuard(record, state, clock=clock)
    for _ in range(3):
        g1.attempt("0000")
    g2 = crypto.PinGuard(record, state, clock=clock)  # e.g. after a restart
    assert g2.remaining() == pytest.approx(30)


def test_free_failures_do_not_store_a_timestamp(record: dict) -> None:
    """A backwards clock step must not turn a free failure into a lockout."""
    clock, state = Clock(), State()
    guard = crypto.PinGuard(record, state, clock=clock)
    guard.attempt("0000")
    assert state.lockout_until == 0.0
    clock.t -= 300
    assert guard.remaining() == 0
