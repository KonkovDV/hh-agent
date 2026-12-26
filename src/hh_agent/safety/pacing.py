"""Детерминированный PacingController (возвращает паузы, сон инъектируется снаружи)."""

from __future__ import annotations

import random
from dataclasses import dataclass

from .cooldown import ChallengeCooldown


@dataclass(frozen=True)
class PacingProfile:
    base_delay: tuple[float, float] = (3.5, 6.5)
    long_pause_chance: float = 0.059
    long_pause: tuple[float, float] = (14.0, 36.0)
    micro_rest_every: tuple[int, int] = (25, 40)
    micro_rest: tuple[float, float] = (40.0, 100.0)
    rest_after_applies: tuple[int, int] = (10, 12)
    rest_seconds: tuple[float, float] = (180.0, 300.0)


class PacingController:
    """Вычисляет неровные щадящие паузы с учётом ChallengeCooldown.

    Намеренно не вызывает time.sleep(): спит вызывающий CycleRunner через sleeper,
    что обеспечивает 100% детерминированное тестирование с seed-генератором.
    """

    def __init__(
        self,
        profile: PacingProfile | None = None,
        rng: random.Random | None = None,
        cooldown: ChallengeCooldown | None = None,
    ) -> None:
        self.profile = profile or PacingProfile()
        self._rng = rng or random.Random()
        self._cooldown = cooldown
        self._vacancies_since_micro = 0
        self._micro_threshold = self._draw_int(self.profile.micro_rest_every)
        self._applies_since_rest = 0
        self._rest_threshold = self._draw_int(self.profile.rest_after_applies)

    def _draw_int(self, span: tuple[int, int]) -> int:
        return self._rng.randint(span[0], span[1])

    def _uniform(self, span: tuple[float, float]) -> float:
        return self._rng.uniform(span[0], span[1])

    def _multiplier(self) -> float:
        return self._cooldown.multiplier() if self._cooldown is not None else 1.0

    def vacancy_delay(self) -> float:
        self._vacancies_since_micro += 1
        if self._vacancies_since_micro >= self._micro_threshold:
            self._vacancies_since_micro = 0
            self._micro_threshold = self._draw_int(self.profile.micro_rest_every)
            base = self._uniform(self.profile.micro_rest)
        elif self._rng.random() < self.profile.long_pause_chance:
            base = self._uniform(self.profile.long_pause)
        else:
            base = self._uniform(self.profile.base_delay)
        return base * self._multiplier()

    def record_apply(self) -> None:
        self._applies_since_rest += 1

    def rest_after_apply(self) -> float:
        if self._applies_since_rest >= self._rest_threshold:
            self._applies_since_rest = 0
            self._rest_threshold = self._draw_int(self.profile.rest_after_applies)
            return self._uniform(self.profile.rest_seconds) * self._multiplier()
        return 0.0

    def on_challenge(self) -> None:
        self._applies_since_rest = 0
