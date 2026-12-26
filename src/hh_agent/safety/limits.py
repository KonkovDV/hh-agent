"""Рабочее окно, скользящий 24-часовой лимит и лимит пачки за цикл."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class WorkWindow:
    start_hour: int = 9
    end_hour: int = 21

    def contains(self, dt: datetime) -> bool:
        return self.start_hour <= dt.hour < self.end_hour


class RollingDailyLimiter:
    """Скользящие 24 часа (а не календарные сутки)."""

    WINDOW_SEC = 86400.0

    def __init__(
        self,
        daily_max: int,
        initial: Iterable[float] = (),
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.daily_max = max(0, daily_max)
        self._clock = clock
        self._stamps: deque[float] = deque(sorted(initial))

    def _prune(self, ts: float) -> None:
        while self._stamps and ts - self._stamps[0] >= self.WINDOW_SEC:
            self._stamps.popleft()

    def record(self, now: float | None = None) -> None:
        ts = self._clock() if now is None else now
        self._prune(ts)
        self._stamps.append(ts)

    def count(self, now: float | None = None) -> int:
        ts = self._clock() if now is None else now
        self._prune(ts)
        return len(self._stamps)

    def remaining(self, now: float | None = None) -> int:
        return max(0, self.daily_max - self.count(now))

    def can_apply(self, now: float | None = None) -> bool:
        return self.remaining(now) > 0


class BatchLimiter:
    """Ограничение числа отправок за один цикл планировщика."""

    def __init__(self, size: int) -> None:
        self.size = max(0, size)
        self.used = 0

    def can_apply(self) -> bool:
        return self.used < self.size

    def record(self) -> None:
        self.used += 1

    def reset(self) -> None:
        self.used = 0
