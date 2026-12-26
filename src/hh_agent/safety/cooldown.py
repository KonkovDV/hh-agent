"""Эскалирующий кулдаун после CAPTCHA / 429 в скользящем 12-часовом окне."""

from __future__ import annotations

import time
from collections.abc import Callable


class ChallengeCooldown:
    """0 событий -> x1.0, 1 за 12ч -> x1.5, 2+ за 12ч -> x2.0."""

    WINDOW_SEC = 12 * 3600.0

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._events: list[float] = []

    def _prune(self, ts: float) -> None:
        self._events = [t for t in self._events if ts - t < self.WINDOW_SEC]

    def register(self, now: float | None = None) -> None:
        ts = self._clock() if now is None else now
        self._events.append(ts)
        self._prune(ts)

    def multiplier(self, now: float | None = None) -> float:
        ts = self._clock() if now is None else now
        self._prune(ts)
        count = len(self._events)
        if count == 0:
            return 1.0
        if count == 1:
            return 1.5
        return 2.0
