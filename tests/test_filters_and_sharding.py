"""Тесты Tier 0 фильтрации и QueryShardingPlanner (лимит 2 000 записей)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hh_agent.application.filters import Tier0Filter
from hh_agent.application.query_sharding import QueryShardingPlanner
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationState,
    SalaryRange,
    SearchQuerySpec,
    Vacancy,
)
from hh_agent.infrastructure.loaders import load_candidate_profile


def _make_vacancy(**overrides) -> Vacancy:
    base = {
        "vacancy_id": "v_test",
        "employer_id": "emp_ok",
        "employer_name": "Good Corp",
        "title": "Python Backend",
        "area": "Москва",
        "work_format": "remote",
        "professional_role": "Программист, разработчик",
        "key_skills": ("Python",),
        "description": "Python FastAPI",
        "published_at": datetime(2026, 12, 25, tzinfo=UTC),
        "salary": SalaryRange(from_amount=200_000, to_amount=260_000, currency="RUR", gross=False),
        "has_test": False,
        "response_url": None,
        "archived": False,
    }
    base.update(overrides)
    return Vacancy(**base)


def test_tier0_gates_and_manual_routing() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    policy = ApplicationPolicy(
        min_salary_rub=160_000,
        blacklisted_employers=("emp_bad",),
        allowed_work_formats=("remote", "office"),
    )
    f = Tier0Filter(policy)

    assert f.evaluate(_make_vacancy(archived=True), profile).target_state == ApplicationState.HARD_FILTERED
    assert f.evaluate(_make_vacancy(employer_id="emp_bad"), profile).target_state == ApplicationState.HARD_FILTERED
    assert f.evaluate(_make_vacancy(), profile, employer_on_cooldown=True).target_state == ApplicationState.COOLDOWN_DEFERRED
    assert f.evaluate(
        _make_vacancy(salary=SalaryRange(from_amount=100_000, to_amount=180_000, gross=True)),
        profile,
    ).target_state == ApplicationState.HARD_FILTERED  # 180k gross * 0.87 = 156.6k < 160k
    assert f.evaluate(
        _make_vacancy(work_format="office", area="Казань"),
        profile,
    ).target_state == ApplicationState.HARD_FILTERED
    assert f.evaluate(_make_vacancy(has_test=True), profile).target_state == ApplicationState.PAUSED_HUMAN_ACTION
    assert f.evaluate(
        _make_vacancy(response_url="https://ext.example/apply"),
        profile,
    ).target_state == ApplicationState.PAUSED_HUMAN_ACTION
    assert f.evaluate(_make_vacancy(), profile).passed is True


def test_query_sharding_stops_when_under_limit() -> None:
    planner = QueryShardingPlanner(max_depth=2000)
    q = SearchQuerySpec(text="python")
    shards = planner.plan_shards(q, total_found=1500)
    assert len(shards) == 1
    assert shards[0] == q


def test_query_sharding_splits_time_window_and_salary_fallback() -> None:
    now = datetime(2026, 12, 26, tzinfo=UTC)
    planner = QueryShardingPlanner(max_depth=2000, min_window_minutes=60)
    q = SearchQuerySpec(text="python", date_from=now - timedelta(hours=8), date_to=now)

    def fake_count(spec: SearchQuerySpec) -> int:
        assert spec.date_from is not None and spec.date_to is not None
        hours = (spec.date_to - spec.date_from).total_seconds() / 3600.0
        return int(hours * 1000)

    shards = planner.plan_shards(q, total_found=8000, count_fn=fake_count)
    assert len(shards) == 4
    assert all(s.date_from is not None and s.date_to is not None for s in shards)

    # Узкое окно < 60 мин -> fallback на зарплатные бакеты + бакет без зарплаты
    narrow = SearchQuerySpec(text="python", date_from=now - timedelta(minutes=30), date_to=now)
    salary_shards = planner.plan_shards(narrow, total_found=5000)
    assert len(salary_shards) == 6
    assert salary_shards[-1].only_with_salary is False


def test_tier0_salary_uses_available_bound_and_fx_estimate() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    policy = ApplicationPolicy(min_salary_rub=160_000, allowed_work_formats=("remote", "office"))
    f = Tier0Filter(policy)

    # Только нижняя граница ниже порога: верхней нет -> консервативно фильтруем по имеющейся.
    one_sided = _make_vacancy(salary=SalaryRange(from_amount=100_000, to_amount=None, currency="RUR", gross=True))
    assert f.evaluate(one_sided, profile).target_state == ApplicationState.HARD_FILTERED

    # Валютная вилка: оценка по FX-таблице не должна обходить минимальный порог.
    fx_low = _make_vacancy(salary=SalaryRange(from_amount=1_000, to_amount=None, currency="USD", gross=True))
    assert f.evaluate(fx_low, profile).target_state == ApplicationState.HARD_FILTERED

    # Неподдерживаемая валюта -> fail-closed на ручную проверку.
    unknown = _make_vacancy(salary=SalaryRange(from_amount=5_000, to_amount=6_000, currency="CHF", gross=True))
    assert f.evaluate(unknown, profile).target_state == ApplicationState.PAUSED_HUMAN_ACTION
