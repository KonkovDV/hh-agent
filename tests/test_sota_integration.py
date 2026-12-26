"""Интеграционные тесты SOTA-механик, перенесённых из hh-pilot в hh-agent v0.2.0."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.scheduler import CycleRunner
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.domain.errors import (
    ConfigValidationError,
    HumanInterventionRequired,
    LLMParseError,
    UncertainSubmissionError,
)
from hh_agent.domain.models import ApplicationPolicy, ApplicationState, ExecutionMode
from hh_agent.infrastructure.hh_api_adapter import FixtureVacancySource
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider, extract_json_object
from hh_agent.infrastructure.loaders import load_candidate_profile, load_policy, load_vacancies
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.safety import BreakerState, ChallengeCooldown, CircuitBreaker, PacingController, RollingDailyLimiter


class _FailingSubmitter:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self.calls = 0

    def prepare_or_submit(self, vacancy, draft, judge_report, approve: bool = False):
        self.calls += 1
        if approve:
            raise self._exc
        return False, "mock.md"


def _make_pipeline(policy, repo, submitter, cooldown=None, breaker=None, daily=None):
    llm = LocalHeuristicLLMProvider()
    return ApplicationPipeline(
        policy=policy,
        repository=repo,
        submitter=submitter,
        tier0_filter=Tier0Filter(policy),
        tier1_scorer=Tier1HybridScorer(),
        slot_selector=ResumeSlotSelector(policy.dilution_penalty_weight),
        judge=MirrorHHJudge(llm, policy),
        cover_letter_gen=CoverLetterGenerator(llm, AntiSlopLinter(policy)),
        circuit_breaker=breaker,
        challenge_cooldown=cooldown,
        daily_limiter=daily,
    )


def test_dual_guard_and_dry_run_prevent_real_submission(tmp_path: Path) -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vac = load_vacancies("data/fixtures/sample_vacancies.json")[0]
    ref_now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)

    # 1. mode=AUTO без guard-флагов -> НИКОГДА не отправляет
    policy_guarded = ApplicationPolicy(
        mode=ExecutionMode.AUTO,
        enable_real_apply=False,
        auto_apply_enabled=False,
        auto_min_score=0.70,
    )
    with SQLiteStateRepository(tmp_path / "g.db") as repo:
        sub = _FailingSubmitter(RuntimeError("must not be called"))
        pipe = _make_pipeline(policy_guarded, repo, sub)
        res = pipe.process_vacancy(vac, profile, now=ref_now)
        assert res.state == ApplicationState.AWAITING_APPROVAL
        assert res.reason == "AUTO_GUARDS_OFF"
        assert sub.calls == 1  # вызван только с approve=False

    # 2. mode=DRY_RUN -> вообще не вызывает submitter и не ставит cooldown
    policy_dry = ApplicationPolicy(mode=ExecutionMode.DRY_RUN)
    with SQLiteStateRepository(tmp_path / "d.db") as repo:
        sub = _FailingSubmitter(RuntimeError("must not be called"))
        pipe = _make_pipeline(policy_dry, repo, sub)
        res = pipe.process_vacancy(vac, profile, now=ref_now)
        assert res.state == ApplicationState.DRAFTED
        assert res.reason == "DRY_RUN"
        assert sub.calls == 0
        assert repo.is_employer_on_cooldown(vac.employer_id, ref_now) is False


def test_uncertain_submission_reserves_slot_opens_breaker_and_stops_cycle(tmp_path: Path) -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vac = load_vacancies("data/fixtures/sample_vacancies.json")[0]
    ref_now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    policy = ApplicationPolicy(
        mode=ExecutionMode.AUTO,
        enable_real_apply=True,
        auto_apply_enabled=True,
        auto_min_score=0.70,
    )
    breaker = CircuitBreaker(clock=ref_now.timestamp)
    daily = RollingDailyLimiter(daily_max=10, clock=ref_now.timestamp)

    with SQLiteStateRepository(tmp_path / "u.db") as repo:
        sub = _FailingSubmitter(UncertainSubmissionError("read timeout after POST", vacancy_id=vac.vacancy_id))
        pipe = _make_pipeline(policy, repo, sub, breaker=breaker, daily=daily)
        res = pipe.process_vacancy(vac, profile, now=ref_now)

        assert res.state == ApplicationState.UNCERTAIN
        assert res.stop_cycle is True
        assert breaker.state is BreakerState.OPEN
        assert daily.count(ref_now.timestamp()) == 1
        assert repo.count_submitted_since(ref_now - timedelta(hours=1)) == 1
        assert repo.is_seen(vac.vacancy_id, now=ref_now + timedelta(days=10)) is True
        assert repo.is_employer_on_cooldown(vac.employer_id, ref_now) is True
        assert any(item.vacancy_id == vac.vacancy_id for item in repo.list_manual_queue())


def test_captcha_escalates_cooldown_and_stops_cycle_runner(tmp_path: Path) -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vacancies_path = Path("data/fixtures/sample_vacancies.json")
    ref_now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    policy = ApplicationPolicy(
        mode=ExecutionMode.AUTO,
        enable_real_apply=True,
        auto_apply_enabled=True,
        auto_min_score=0.70,
    )
    cooldown = ChallengeCooldown(clock=ref_now.timestamp)
    sleeps: list[float] = []

    with SQLiteStateRepository(tmp_path / "c.db") as repo:
        sub = _FailingSubmitter(HumanInterventionRequired("CAPTCHA_REQUIRED", vacancy_id="vac_001"))
        pipe = _make_pipeline(policy, repo, sub, cooldown=cooldown)
        pacer = PacingController(rng=random.Random(1), cooldown=cooldown)
        runner = CycleRunner(
            source=FixtureVacancySource(vacancies_path),
            pipeline=pipe,
            pacer=pacer,
            sleeper=sleeps.append,
        )
        summary = runner.run_cycle(profile, now=ref_now)
        assert summary.stopped_reason == "CAPTCHA_REQUIRED"
        assert summary.processed == 1
        assert len(sleeps) == 1
        assert cooldown.multiplier(ref_now.timestamp()) == 1.5
        assert len(repo.list_manual_queue()) == 1


def test_seen_ttl_manual_queue_and_kv_store(tmp_path: Path) -> None:
    t0 = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    with SQLiteStateRepository(tmp_path / "kv.db") as repo:
        repo.mark_seen("v_short", "filtered", ttl_sec=60.0, now=t0)
        assert repo.is_seen("v_short", now=t0 + timedelta(seconds=30)) is True
        assert repo.is_seen("v_short", now=t0 + timedelta(seconds=61)) is False

        repo.add_manual_queue("v_m", "EMPLOYER_TEST_REQUIRED", preview="Test", action_url="https://hh.ru/v_m", now=t0)
        items = repo.list_manual_queue()
        assert len(items) == 1 and items[0].viewed is False
        repo.mark_manual_viewed("v_m")
        assert repo.list_manual_queue()[0].viewed is True
        assert repo.remove_manual_queue("v_m") is True
        assert repo.list_manual_queue() == []

        assert repo.kv_get("last_bump") is None
        repo.kv_set("last_bump", "2026-12-26T12:00:00Z")
        assert repo.kv_get("last_bump") == "2026-12-26T12:00:00Z"


def test_extract_json_object_and_anti_slop_check_5() -> None:
    raw = 'Вот результат:\n```json\n{"score": 88, "reasons": ["ok"]}\n```\nУдачи!'
    obj = extract_json_object(raw, required_keys=("score",))
    assert obj["score"] == 88
    with pytest.raises(LLMParseError):
        extract_json_object("тут вообще нет json")

    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vac = load_vacancies("data/fixtures/sample_vacancies.json")[0]
    linter = AntiSlopLinter(ApplicationPolicy(cover_letter_min_chars=10, cover_letter_max_chars=1000))
    res = linter.lint("Здравствуйте! Позиция {vacancy_title}, имя [PII_NAME_1].", vac, profile)
    assert res.passed is False
    assert any("UNFILLED_PLACEHOLDER" in i for i in res.issues)
    assert any("PII_TOKEN_LEAK" in i for i in res.issues)


def test_toml_policy_loading_and_validation(tmp_path: Path) -> None:
    policy = load_policy("config/config.example.toml")
    assert policy.mode is ExecutionMode.APPROVAL
    assert policy.enable_real_apply is False
    assert policy.auto_apply_enabled is False
    assert policy.max_daily_applications == 25

    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("[limits]\nmax_daily_applications = 999\n", encoding="utf-8")
    with pytest.raises(ConfigValidationError):
        load_policy(bad_toml)

    unknown_toml = tmp_path / "unknown.toml"
    unknown_toml.write_text("[weird_section]\nfoo = 1\n", encoding="utf-8")
    with pytest.raises(ConfigValidationError):
        load_policy(unknown_toml)
