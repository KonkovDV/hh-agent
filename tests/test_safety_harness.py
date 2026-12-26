"""Тесты SOTA Runtime Safety Harness: CircuitBreaker, Cooldown, Limits, Pacing, instance_lock."""

from __future__ import annotations

import random
from datetime import datetime
from pathlib import Path

import pytest

from hh_agent.domain.errors import AlreadyRunningError
from hh_agent.safety import (
    BatchLimiter,
    BreakerState,
    ChallengeCooldown,
    CircuitBreaker,
    PacingController,
    PacingProfile,
    RollingDailyLimiter,
    WorkWindow,
    instance_lock,
)


def test_circuit_breaker_lifecycle_and_uncertain_opens_immediately() -> None:
    t = 1000.0
    cb = CircuitBreaker(failure_threshold=3, reset_after_sec=60.0, clock=lambda: t)
    assert cb.state is BreakerState.CLOSED
    assert cb.allows() is True

    cb.record_failure()
    cb.record_failure()
    assert cb.state is BreakerState.CLOSED
    cb.record_failure()
    assert cb.state is BreakerState.OPEN
    assert cb.allows() is False

    # Через reset_after_sec переходит в HALF_OPEN
    t += 61.0
    assert cb.allows() is True
    assert cb.state is BreakerState.HALF_OPEN

    # Ошибка в HALF_OPEN снова открывает breaker
    cb.record_failure()
    assert cb.state is BreakerState.OPEN

    t += 61.0
    assert cb.allows() is True
    cb.record_success()
    assert cb.state is BreakerState.CLOSED

    # Неопределённый исход POST открывает breaker сразу (без ожидания threshold)
    cb.record_uncertain()
    assert cb.state is BreakerState.OPEN


def test_challenge_cooldown_escalation_and_window_expiry() -> None:
    t = 0.0
    cd = ChallengeCooldown(clock=lambda: t)
    assert cd.multiplier() == 1.0
    cd.register()
    assert cd.multiplier() == 1.5
    cd.register()
    assert cd.multiplier() == 2.0
    cd.register()
    assert cd.multiplier() == 2.0

    t += 12 * 3600.0 + 1.0
    assert cd.multiplier() == 1.0


def test_rolling_daily_limiter_batch_and_work_window() -> None:
    t = 100_000.0
    daily = RollingDailyLimiter(daily_max=2, clock=lambda: t)
    daily.record()
    t += 3600.0
    daily.record()
    assert daily.count() == 2
    assert daily.can_apply() is False

    # Через 23 часа от второй записи, но >24ч от первой — освобождается ровно 1 слот
    t += 23 * 3600.0 + 1.0
    assert daily.count() == 1
    assert daily.can_apply() is True

    batch = BatchLimiter(size=2)
    batch.record()
    batch.record()
    assert batch.can_apply() is False
    batch.reset()
    assert batch.can_apply() is True

    ww = WorkWindow(9, 21)
    assert ww.contains(datetime(2026, 12, 26, 9, 0)) is True
    assert ww.contains(datetime(2026, 12, 26, 20, 59)) is True
    assert ww.contains(datetime(2026, 12, 26, 21, 0)) is False
    assert ww.contains(datetime(2026, 12, 26, 8, 59)) is False


def test_pacing_controller_deterministic_with_seed_and_cooldown() -> None:
    t = 0.0
    cd = ChallengeCooldown(clock=lambda: t)
    profile = PacingProfile(
        base_delay=(3.0, 5.0),
        long_pause_chance=0.0,
        long_pause=(10.0, 12.0),
        micro_rest_every=(3, 3),
        micro_rest=(20.0, 20.0),
        rest_after_applies=(2, 2),
        rest_seconds=(100.0, 100.0),
    )
    pacer = PacingController(profile=profile, rng=random.Random(42), cooldown=cd)

    d1 = pacer.vacancy_delay()
    d2 = pacer.vacancy_delay()
    d3 = pacer.vacancy_delay()  # micro rest на 3-й вакансии
    assert 3.0 <= d1 <= 5.0
    assert 3.0 <= d2 <= 5.0
    assert d3 == 20.0

    # Отдых после 2 откликов
    pacer.record_apply()
    assert pacer.rest_after_apply() == 0.0
    pacer.record_apply()
    assert pacer.rest_after_apply() == 100.0

    # Эскалация после капчи умножает паузы на 1.5 и сбрасывает счётчик откликов
    cd.register()
    pacer.on_challenge()
    assert pacer.vacancy_delay() >= 4.5
    pacer.record_apply()
    assert pacer.rest_after_apply() == 0.0


def test_cross_platform_instance_lock(tmp_path: Path) -> None:
    lock_file = tmp_path / "agent.lock"
    with instance_lock(lock_file), pytest.raises(AlreadyRunningError), instance_lock(lock_file):
        pass
    # После освобождения lock снова доступен
    with instance_lock(lock_file):
        assert lock_file.exists()
