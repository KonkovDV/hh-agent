"""Трёхсостоятельный CircuitBreaker с мгновенным открытием на неопределённый исход POST."""

from __future__ import annotations

import time
from collections.abc import Callable
from enum import Enum


class BreakerState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Останавливает серию при сбоях и немедленно — при UncertainSubmissionError."""

    def __init__(
        self,
        failure_threshold: int = 3,
        reset_after_sec: float = 1800.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._threshold = max(1, failure_threshold)
        self._reset_after = max(0.0, reset_after_sec)
        self._clock = clock
        self._state = BreakerState.CLOSED
        self._failures = 0
        self._opened_at = 0.0

    @property
    def state(self) -> BreakerState:
        return self._state

    def allows(self, now: float | None = None) -> bool:
        ts = self._clock() if now is None else now
        if self._state is BreakerState.OPEN:
            if ts - self._opened_at >= self._reset_after:
                self._state = BreakerState.HALF_OPEN
                return True
            return False
        return True

    def _open(self, ts: float) -> None:
        self._state = BreakerState.OPEN
        self._opened_at = ts

    def record_success(self) -> None:
        self._state = BreakerState.CLOSED
        self._failures = 0

    def record_failure(self, now: float | None = None) -> None:
        ts = self._clock() if now is None else now
        self._failures += 1
        if self._state is BreakerState.HALF_OPEN or self._failures >= self._threshold:
            self._open(ts)

    def record_uncertain(self, now: float | None = None) -> None:
        ts = self._clock() if now is None else now
        self._open(ts)
