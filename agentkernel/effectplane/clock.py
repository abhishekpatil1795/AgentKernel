"""Injectable UTC clocks used by EffectPlane decisions and simulations."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from threading import RLock
from typing import Protocol


class Clock(Protocol):
    """Source of timezone-aware UTC time."""

    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FakeClock:
    """Mutable clock for deterministic tests and chaos scenarios."""

    def __init__(self, initial: datetime | None = None):
        value = initial or datetime(2026, 1, 1, tzinfo=timezone.utc)
        self._value = _as_utc(value)
        self._lock = RLock()

    def now(self) -> datetime:
        with self._lock:
            return self._value

    def advance(self, delta: timedelta | float) -> datetime:
        amount = delta if isinstance(delta, timedelta) else timedelta(seconds=delta)
        if amount.total_seconds() < 0:
            raise ValueError("FakeClock cannot move backwards")
        with self._lock:
            self._value += amount
            return self._value

    def set(self, value: datetime) -> datetime:
        target = _as_utc(value)
        with self._lock:
            if target < self._value:
                raise ValueError("FakeClock cannot move backwards")
            self._value = target
            return self._value


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Clock values must be timezone-aware")
    return value.astimezone(timezone.utc)
