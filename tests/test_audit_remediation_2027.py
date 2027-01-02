"""Регрессионные тесты исправлений глубокого аудита 2027-01-02."""

from __future__ import annotations

import dataclasses
import io
import json
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from hh_agent.application.bandit import ThompsonSamplingRouter
from hh_agent.application.calibration import SplitConformalClassifier
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.radar_tools import VacancyRedFlagDetector
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    BanditArmStats,
    ExecutionMode,
    SalaryRange,
    Vacancy,
)
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces import mcp_http
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.safety.mandate_outbox import compute_profile_ledger_sha256

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


class _OkSubmitter:
    requires_manual_submission = False

    def __init__(self) -> None:
        self.calls = 0

    def prepare_or_submit(self, vacancy, draft, judge_report, approve: bool = False):
        self.calls += 1
        return True, f"sent:{vacancy.vacancy_id}"


def _make_pipeline(policy: ApplicationPolicy, repo: SQLiteStateRepository, submitter) -> ApplicationPipeline:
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
    )


def _auto_policy(**overrides) -> ApplicationPolicy:
    return ApplicationPolicy(
        mode=ExecutionMode.AUTO,
        enable_real_apply=True,
        auto_apply_enabled=True,
        auto_min_score=0.0,
        **overrides,
    )


def test_conformal_quantile_is_infinite_when_calibration_set_is_too_small() -> None:
    cf = SplitConformalClassifier()
    meta = cf.fit([0.1, 0.2, 0.8, 0.9], [0, 0, 1, 1], alpha=0.10)
    assert math.isinf(meta["q_hat"])
    assert cf.predict_set(0.99) == {0, 1}
    assert cf.predict_set(0.01) == {0, 1}
    assert cf.should_abstain(0.5) is True

    finite = SplitConformalClassifier()
    finite_meta = finite.fit([0.1, 0.2, 0.15, 0.85, 0.9, 0.95, 0.25, 0.8],
                             [0, 0, 0, 1, 1, 1, 0, 1], alpha=0.20)
    assert math.isfinite(finite_meta["q_hat"])
    assert finite.predict_set(0.95) == {1}


def test_profile_ledger_hash_tracks_significant_slot_fields() -> None:
    profile = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    baseline = compute_profile_ledger_sha256(profile)
    slot = profile.resume_slots[0]
    changed_slot = dataclasses.replace(slot, desired_salary_rub=(slot.desired_salary_rub or 0) + 10_000)
    changed_profile = dataclasses.replace(
        profile,
        resume_slots=(changed_slot, *profile.resume_slots[1:]),
    )
    assert compute_profile_ledger_sha256(changed_profile) != baseline


def test_mrot_red_flag_compares_gross_equivalent_for_net_salary() -> None:
    detector = VacancyRedFlagDetector()

    net_above = Vacancy(
        "v_net_above",
        "e_net_above",
        "Учебная",
        "Разработчик",
        "Москва",
        "remote",
        "Dev",
        ("Python",),
        "Python",
        datetime(2027, 1, 15, 10, 0, tzinfo=UTC),
        salary=SalaryRange(28_000, 30_000, "RUR", gross=False),
    )
    net_below = dataclasses.replace(net_above, vacancy_id="v_net_below", salary=SalaryRange(20_000, 22_000, "RUR", gross=False))
    codes_above = {f.code for f in detector.analyze(net_above, as_of=date(2027, 1, 15)).findings}
    codes_below = {f.code for f in detector.analyze(net_below, as_of=date(2027, 1, 15)).findings}
    assert "BELOW_MROT_2027" not in codes_above
    assert "BELOW_MROT_2027" in codes_below


def test_auto_path_enforces_hourly_quota_before_submission(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    vac = load_vacancies(ROOT / "data/fixtures/sample_vacancies.json")[0]
    policy = _auto_policy(max_hourly_applications=1)
    with SQLiteStateRepository(tmp_path / "hourly.db") as repo:
        repo.upsert_vacancy(dataclasses.replace(vac, vacancy_id="vac_recent_submitted", employer_id="emp_recent"))
        repo.save_application(
            ApplicationRecord(
                vacancy_id="vac_recent_submitted",
                employer_id="emp_recent",
                state=ApplicationState.SUBMITTED,
                submitted_at=NOW - timedelta(minutes=10),
                counts_toward_limit=True,
            )
        )
        submitter = _OkSubmitter()
        pipe = _make_pipeline(policy, repo, submitter)
        result = pipe.process_vacancy(vac, profile, now=NOW)
        assert result.state is ApplicationState.PAUSED_HUMAN_ACTION
        assert result.reason == "HOURLY_LIMIT_REACHED"
        assert result.stop_cycle is True
        assert submitter.calls == 0


def test_auto_success_persists_event_seen_cooldown_and_outbox_atomically(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    vac = load_vacancies(ROOT / "data/fixtures/sample_vacancies.json")[0]
    policy = _auto_policy()
    with SQLiteStateRepository(tmp_path / "auto_ok.db") as repo:
        submitter = _OkSubmitter()
        pipe = _make_pipeline(policy, repo, submitter)
        result = pipe.process_vacancy(vac, profile, now=NOW)
        assert result.state is ApplicationState.SUBMITTED
        assert submitter.calls == 1
        assert repo.is_seen(vac.vacancy_id, now=NOW) is True
        assert repo.is_employer_on_cooldown(vac.employer_id, NOW) is True
        assert any(ev.idempotency_key == f"submit:{vac.vacancy_id}" for ev in repo.outbox_list())

    # Падение транзакции после внешнего POST не должно оставить частичные seen/cooldown.
    with SQLiteStateRepository(tmp_path / "auto_fail.db") as repo:
        submitter = _OkSubmitter()
        pipe = _make_pipeline(policy, repo, submitter)
        original = repo.commit_transition_atomic

        def fail_on_submitted(record, event, **kwargs):
            if event.to_state is ApplicationState.SUBMITTED:
                raise RuntimeError("simulated persistence failure")
            return original(record, event, **kwargs)

        repo.commit_transition_atomic = fail_on_submitted  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="simulated persistence failure"):
            pipe.process_vacancy(vac, profile, now=NOW)
        stored = repo.get_application(vac.vacancy_id)
        assert stored is not None and stored.state is ApplicationState.APPROVED
        assert repo.is_seen(vac.vacancy_id, now=NOW) is False
        assert repo.is_employer_on_cooldown(vac.employer_id, NOW) is False
        assert repo.outbox_list() == []


def test_mcp_verify_with_notary_recomputes_lint_and_requires_profile_for_drafts() -> None:
    profile = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    raw_vac = {
        "vacancy_id": "v_notary_lint",
        "employer_id": "emp_1",
        "employer_name": "Acme",
        "title": "Python Backend",
        "area": "Москва",
        "work_format": "remote",
        "description": "Python, PostgreSQL",
        "key_skills": ["Python", "PostgreSQL"],
    }
    draft = {
        "vacancy_id": "v_notary_lint",
        "resume_id": profile.resume_slots[0].resume_id,
        "cover_letter": " ".join(["С огромным интересом ознакомился с вашей вакансией."] * 6),
        "lint_result": {"passed": True},
        "cited_fact_ids": ["missing_fact"],
    }
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    result = registry.call_tool("verify_with_notary", {"vacancies": [raw_vac], "drafts": [draft]})
    assert result["passed"] is False
    codes = {v["code"] for v in result["violations"]}
    assert "EMPTY_OR_SHORT_COVER_LETTER" in codes
    assert "UNKNOWN_CITED_FACT" in codes

    no_profile = MCPToolRegistry(policy=ApplicationPolicy())
    with pytest.raises(ValueError, match="CandidateProfile"):
        no_profile.call_tool("verify_with_notary", {"vacancies": [raw_vac], "drafts": [draft]})


def test_mcp_http_session_idle_ttl_expires_and_cap_returns_429() -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }
    body = json.dumps(init).encode("utf-8")
    sessions: dict[str, float] = {}
    status, _, headers = mcp_http.handle_mcp_http_post(
        registry,
        raw_content_length=str(len(body)),
        rfile=io.BytesIO(body),
        session_id=None,
        sessions=sessions,
        now=1000.0,
    )
    assert status == 200
    sid = headers["Mcp-Session-Id"]
    assert sessions[sid] == 1000.0

    tools_req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    tools_body = json.dumps(tools_req).encode("utf-8")
    expired_status, _, _ = mcp_http.handle_mcp_http_post(
        registry,
        raw_content_length=str(len(tools_body)),
        rfile=io.BytesIO(tools_body),
        session_id=sid,
        sessions=sessions,
        now=1000.0 + mcp_http._DEFAULT_SESSION_IDLE_TIMEOUT_S + 1.0,
    )
    assert expired_status == 404
    assert sid not in sessions

    full_sessions = {f"sid_{i}": 5000.0 for i in range(mcp_http._MAX_SESSIONS)}
    cap_status, cap_payload, _ = mcp_http.handle_mcp_http_post(
        registry,
        raw_content_length=str(len(body)),
        rfile=io.BytesIO(body),
        session_id=None,
        sessions=full_sessions,
        now=5000.0,
    )
    assert cap_status == 429
    assert cap_payload is not None and "Too many active MCP sessions" in cap_payload["error"]["message"]


def test_conformal_unfitted_classifier_abstains_without_raising() -> None:
    cf = SplitConformalClassifier()
    assert cf.is_fitted is False
    assert cf.predict_set(0.5) == {0, 1}
    assert cf.should_abstain(0.5) is True


def test_bandit_zero_delta_outcome_does_not_increment_pulls() -> None:
    arm = BanditArmStats("arm", "resume", "style", 1.0, 1.0, 0.5, 0)
    updated = ThompsonSamplingRouter.update_arm(arm, ApplicationState.DISCOVERED)
    assert updated.pulls == 0
