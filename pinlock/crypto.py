"""PIN hashing (Argon2id), PIN rules and the wrong-PIN lockout."""

from __future__ import annotations

import base64
import binascii
import hmac
import re
import secrets
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from argon2.low_level import Type, hash_secret_raw

ALGORITHM = "argon2id"

# Defaults: 3 passes over 64 MiB with 4 lanes (~0.1-0.3 s on a modern PC).
DEFAULT_TIME_COST = 3
DEFAULT_MEMORY_COST_KIB = 64 * 1024
DEFAULT_PARALLELISM = 4
HASH_LEN = 32
SALT_LEN = 16

# Bounds applied to records read from disk, so a tampered config cannot make
# verification hang or allocate gigabytes.
_MAX_TIME_COST = 20
_MAX_MEMORY_COST_KIB = 1024 * 1024
_MAX_PARALLELISM = 16

NUMERIC_PIN_RE = re.compile(r"[0-9]{4,8}")
PASSWORD_MIN_LEN = 8
PASSWORD_MAX_LEN = 256

# Wrong-PIN lockout: the first FREE_ATTEMPTS failures cost nothing, then each
# further failure waits the next step (the last step repeats).
FREE_ATTEMPTS = 3
LOCKOUT_STEPS_S: tuple[int, ...] = (30, 120, 600)


class PinRecordError(ValueError):
    """The stored PIN record is missing fields or has invalid values."""


def _b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def _normalize(pin: str) -> bytes:
    return unicodedata.normalize("NFC", pin).encode("utf-8")


def _derive(pin: str, salt: bytes, time_cost: int, memory_cost: int,
            parallelism: int, hash_len: int) -> bytes:
    return hash_secret_raw(
        secret=_normalize(pin),
        salt=salt,
        time_cost=time_cost,
        memory_cost=memory_cost,
        parallelism=parallelism,
        hash_len=hash_len,
        type=Type.ID,
    )


def hash_pin(pin: str, *, time_cost: int = DEFAULT_TIME_COST,
             memory_cost: int = DEFAULT_MEMORY_COST_KIB,
             parallelism: int = DEFAULT_PARALLELISM) -> dict[str, Any]:
    """Return a JSON-safe record holding only the parameters, salt and hash."""
    salt = secrets.token_bytes(SALT_LEN)
    digest = _derive(pin, salt, time_cost, memory_cost, parallelism, HASH_LEN)
    return {
        "alg": ALGORITHM,
        "time_cost": time_cost,
        "memory_cost": memory_cost,
        "parallelism": parallelism,
        "salt": _b64e(salt),
        "hash": _b64e(digest),
    }


def _int_field(record: dict[str, Any], key: str, lo: int, hi: int) -> int:
    value = record.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
        raise PinRecordError(f"PIN record field {key!r} is invalid")
    return value


def _bytes_field(record: dict[str, Any], key: str, min_len: int) -> bytes:
    value = record.get(key)
    if not isinstance(value, str):
        raise PinRecordError(f"PIN record field {key!r} is invalid")
    try:
        data = _b64d(value)
    except (binascii.Error, ValueError) as exc:
        raise PinRecordError(f"PIN record field {key!r} is not base64") from exc
    if len(data) < min_len:
        raise PinRecordError(f"PIN record field {key!r} is too short")
    return data


def check_record(record: Any) -> None:
    """Raise PinRecordError unless *record* is a usable PIN record."""
    _parse_record(record)


def _parse_record(record: Any) -> tuple[bytes, bytes, int, int, int]:
    if not isinstance(record, dict) or record.get("alg") != ALGORITHM:
        raise PinRecordError("PIN record is missing or uses an unknown algorithm")
    t = _int_field(record, "time_cost", 1, _MAX_TIME_COST)
    p = _int_field(record, "parallelism", 1, _MAX_PARALLELISM)
    m = _int_field(record, "memory_cost", 8 * p, _MAX_MEMORY_COST_KIB)
    salt = _bytes_field(record, "salt", 8)
    digest = _bytes_field(record, "hash", 16)
    return salt, digest, t, m, p


def verify_pin(pin: str, record: dict[str, Any]) -> bool:
    """Check *pin* against *record* using a constant-time comparison."""
    salt, expected, t, m, p = _parse_record(record)
    actual = _derive(pin, salt, t, m, p, len(expected))
    return hmac.compare_digest(actual, expected)


def validate_pin(pin: str, kind: str) -> str | None:
    """Return an error message if *pin* breaks the rules for *kind*, else None."""
    if kind == "numeric":
        if not NUMERIC_PIN_RE.fullmatch(pin):
            return "A numeric PIN must be 4 to 8 digits (0-9)."
        return None
    if kind == "password":
        if len(pin) < PASSWORD_MIN_LEN:
            return f"A password must be at least {PASSWORD_MIN_LEN} characters."
        if len(pin) > PASSWORD_MAX_LEN:
            return f"A password can be at most {PASSWORD_MAX_LEN} characters."
        if pin != pin.strip():
            return "A password cannot start or end with a space."
        return None
    return f"Unknown PIN type {kind!r}."


def lockout_delay(failed_attempts: int) -> int:
    """Seconds to wait after reaching *failed_attempts* consecutive failures."""
    if failed_attempts < FREE_ATTEMPTS:
        return 0
    step = min(failed_attempts - FREE_ATTEMPTS, len(LOCKOUT_STEPS_S) - 1)
    return LOCKOUT_STEPS_S[step]


class LockoutState(Protocol):
    failed_attempts: int
    lockout_until: float


@dataclass(frozen=True)
class AttemptResult:
    ok: bool
    checked: bool  # False when the attempt was refused because of a lockout
    locked_for: float  # seconds until the next attempt is allowed


class PinGuard:
    """Verifies PINs while enforcing and persisting the lockout.

    *state* is any object with ``failed_attempts`` and ``lockout_until``
    attributes (the Config). *persist* is called after every change so the
    counter survives restarts.
    """

    def __init__(self, record: dict[str, Any], state: LockoutState,
                 persist: Callable[[], None] = lambda: None,
                 clock: Callable[[], float] = time.time) -> None:
        self._record = record
        self._state = state
        self._persist = persist
        self._clock = clock

    def set_record(self, record: dict[str, Any]) -> None:
        """Switch to a new PIN (after it was changed in Settings)."""
        self._record = record

    def remaining(self) -> float:
        """Seconds left in the current lockout (0 when attempts are allowed)."""
        now = self._clock()
        left = self._state.lockout_until - now
        longest = LOCKOUT_STEPS_S[-1]
        if left > longest:
            # The clock was moved back: cap the wait instead of freezing it.
            self._state.lockout_until = now + longest
            self._persist()
            left = longest
        return max(0.0, left)

    def attempts_before_delay(self) -> int:
        return max(0, FREE_ATTEMPTS - self._state.failed_attempts)

    def attempt(self, pin: str) -> AttemptResult:
        left = self.remaining()
        if left > 0:
            return AttemptResult(ok=False, checked=False, locked_for=left)
        # Count the failure *before* the slow hash, so killing the process
        # mid-check does not give a free attempt; undo it on success.
        self._state.failed_attempts += 1
        delay = lockout_delay(self._state.failed_attempts)
        # 0.0 (not "now") when there is no delay, so a backwards clock step
        # cannot turn a free failure into a lockout.
        self._state.lockout_until = self._clock() + delay if delay else 0.0
        self._persist()
        if verify_pin(pin, self._record):
            self._state.failed_attempts = 0
            self._state.lockout_until = 0.0
            self._persist()
            return AttemptResult(ok=True, checked=True, locked_for=0.0)
        return AttemptResult(ok=False, checked=True, locked_for=self.remaining())
