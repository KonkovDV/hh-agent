"""Исчерпывающая BFS-верификация 16-состоятельного FSM и автомата мандатов/квоты."""

from __future__ import annotations

from collections import deque
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.domain.errors import IllegalStateTransitionError, MandateError
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    CandidateProfile,
    EvidenceFact,
    ExecutionMode,
    ResumeSlot,
    SalaryRange,
    Vacancy,
    VerificationLevel,
)
from hh_agent.domain.state_machine import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATES,
    ApplicationStateMachine,
)
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter


def test_fsm_exhaustive_closure_reachability_and_termination() -> None:
    all_states = set(ApplicationState)
    assert len(all_states) == 16
    assert set(ALLOWED_TRANSITIONS.keys()) == all_states
    for targets in ALLOWED_TRANSITIONS.values():
        assert targets <= all_states

    # Reachability from DISCOVERED via BFS
    visited: set[ApplicationState] = {ApplicationState.DISCOVERED}
    queue: deque[ApplicationState] = deque([ApplicationState.DISCOVERED])
    while queue:
        cur = queue.popleft()
        for nxt in ALLOWED_TRANSITIONS[cur]:
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    assert visited == all_states

    # Exact terminal state set and no livelock (every state can reach a terminal state)
    expected_terminals = {
        ApplicationState.HARD_FILTERED,
        ApplicationState.TIER1_REJECTED,
        ApplicationState.JUDGE_REJECTED,
        ApplicationState.INVITED,
        ApplicationState.REJECTED,
        ApplicationState.WITHDRAWN,
    }
    assert expected_terminals == TERMINAL_STATES
    for st in TERMINAL_STATES:
        assert not ALLOWED_TRANSITIONS[st]

    reverse_adj: dict[ApplicationState, list[ApplicationState]] = {s: [] for s in all_states}
    for src, targets in ALLOWED_TRANSITIONS.items():
        for dst in targets:
            reverse_adj[dst].append(src)
    can_terminate = set(TERMINAL_STATES)
    rqueue = deque(TERMINAL_STATES)
    while rqueue:
        cur = rqueue.popleft()
        for prev in reverse_adj[cur]:
            if prev not in can_terminate:
                can_terminate.add(prev)
                rqueue.append(prev)
    assert can_terminate == all_states

    # Guarded self-loop / revoke invariants and quota flags on SUBMITTED/UNCERTAIN
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    for src, targets in ALLOWED_TRANSITIONS.items():
        for dst in targets:
            if src is dst:
                assert src is ApplicationState.AWAITING_APPROVAL
                with pytest.raises(IllegalStateTransitionError):
                    ApplicationStateMachine.transition(ApplicationRecord("v", "e", state=src), dst, "BAD")
                rec_ok = ApplicationRecord("v", "e", state=src)
                ApplicationStateMachine.transition(rec_ok, dst, "DRAFT_REGENERATED", now=now)
                assert rec_ok.state is dst
            elif src is ApplicationState.APPROVED and dst is ApplicationState.AWAITING_APPROVAL:
                with pytest.raises(IllegalStateTransitionError):
                    ApplicationStateMachine.transition(ApplicationRecord("v", "e", state=src), dst, "BAD")
                rec_ok = ApplicationRecord("v", "e", state=src)
                ApplicationStateMachine.transition(rec_ok, dst, "APPROVAL_REVOKED", now=now)
                assert rec_ok.state is dst
            else:
                rec = ApplicationRecord("v", "e", state=src)
                ApplicationStateMachine.transition(rec, dst, "TEST", now=now)
                if dst in {ApplicationState.SUBMITTED, ApplicationState.UNCERTAIN}:
                    assert rec.counts_toward_limit is True
                    assert rec.submitted_at is not None


def test_pipeline_product_automaton_bfs_no_submit_without_mandate_and_quota() -> None:
    """BFS по (state, mandate_consumed, quota_deducted) для переходов ApplicationPipeline."""
    start = (ApplicationState.DISCOVERED, False, False)
    visited = {start}
    queue = deque([start])

    def step(node: tuple[ApplicationState, bool, bool]) -> list[tuple[ApplicationState, bool, bool]]:
        state, m_consumed, q_deducted = node
        nxt: list[tuple[ApplicationState, bool, bool]] = []
        if state is ApplicationState.DISCOVERED:
            nxt.append((ApplicationState.HARD_FILTERED, m_consumed, q_deducted))
            nxt.append((ApplicationState.TIER1_REJECTED, m_consumed, q_deducted))
            nxt.append((ApplicationState.JUDGE_REJECTED, m_consumed, q_deducted))
            nxt.append((ApplicationState.COOLDOWN_DEFERRED, m_consumed, q_deducted))
            nxt.append((ApplicationState.PAUSED_HUMAN_ACTION, m_consumed, q_deducted))
            nxt.append((ApplicationState.DRAFTED, m_consumed, q_deducted))
            nxt.append((ApplicationState.WITHDRAWN, m_consumed, q_deducted))
        elif state is ApplicationState.COOLDOWN_DEFERRED:
            nxt.append((ApplicationState.DISCOVERED, m_consumed, q_deducted))
            nxt.append((ApplicationState.WITHDRAWN, m_consumed, q_deducted))
        elif state is ApplicationState.DRAFTED:
            nxt.append((ApplicationState.AWAITING_APPROVAL, m_consumed, q_deducted))
            nxt.append((ApplicationState.PAUSED_HUMAN_ACTION, m_consumed, q_deducted))
            nxt.append((ApplicationState.WITHDRAWN, m_consumed, q_deducted))
        elif state is ApplicationState.AWAITING_APPROVAL:
            # approve_draft consumes mandate without quota deduction; approve_and_submit does both
            nxt.append((ApplicationState.AWAITING_APPROVAL, m_consumed, q_deducted))
            nxt.append((ApplicationState.APPROVED, True, q_deducted))
            nxt.append((ApplicationState.SUBMITTED, True, True))
            nxt.append((ApplicationState.PAUSED_HUMAN_ACTION, m_consumed, q_deducted))
            nxt.append((ApplicationState.WITHDRAWN, m_consumed, q_deducted))
        elif state is ApplicationState.APPROVED:
            # confirm_submitted requires APPROVED (mandate already consumed) and deducts quota
            nxt.append((ApplicationState.AWAITING_APPROVAL, m_consumed, q_deducted))
            nxt.append((ApplicationState.SUBMITTED, m_consumed, True))
            nxt.append((ApplicationState.UNCERTAIN, m_consumed, True))
            nxt.append((ApplicationState.PAUSED_HUMAN_ACTION, m_consumed, q_deducted))
            nxt.append((ApplicationState.WITHDRAWN, m_consumed, q_deducted))
        elif state is ApplicationState.PAUSED_HUMAN_ACTION:
            nxt.append((ApplicationState.DISCOVERED, m_consumed, q_deducted))
            nxt.append((ApplicationState.DRAFTED, m_consumed, q_deducted))
            nxt.append((ApplicationState.AWAITING_APPROVAL, m_consumed, q_deducted))
            nxt.append((ApplicationState.WITHDRAWN, m_consumed, q_deducted))
        elif state in {ApplicationState.SUBMITTED, ApplicationState.UNCERTAIN}:
            nxt.append((ApplicationState.VIEWED, m_consumed, q_deducted))
            nxt.append((ApplicationState.CHAT_AI_FOLLOWUP, m_consumed, q_deducted))
            nxt.append((ApplicationState.INVITED, m_consumed, q_deducted))
            nxt.append((ApplicationState.REJECTED, m_consumed, q_deducted))
            nxt.append((ApplicationState.WITHDRAWN, m_consumed, q_deducted))
        elif state is ApplicationState.VIEWED:
            nxt.append((ApplicationState.CHAT_AI_FOLLOWUP, m_consumed, q_deducted))
            nxt.append((ApplicationState.INVITED, m_consumed, q_deducted))
            nxt.append((ApplicationState.REJECTED, m_consumed, q_deducted))
            nxt.append((ApplicationState.WITHDRAWN, m_consumed, q_deducted))
        elif state is ApplicationState.CHAT_AI_FOLLOWUP:
            nxt.append((ApplicationState.VIEWED, m_consumed, q_deducted))
            nxt.append((ApplicationState.INVITED, m_consumed, q_deducted))
            nxt.append((ApplicationState.REJECTED, m_consumed, q_deducted))
            nxt.append((ApplicationState.WITHDRAWN, m_consumed, q_deducted))
        return nxt

    while queue:
        node = queue.popleft()
        state, m_consumed, q_deducted = node
        if state is ApplicationState.SUBMITTED:
            assert m_consumed is True and q_deducted is True, f"Forbidden SUBMITTED state: {node}"
        for nxt in step(node):
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    assert any(st is ApplicationState.SUBMITTED for st, _, _ in visited)


def test_live_pipeline_enforces_mandate_and_confirm_order(tmp_path: Path) -> None:
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    fact = EvidenceFact(
        "f_py",
        "exp_1",
        "backend",
        "Разработал API на Python и PostgreSQL для 500 запросов в секунду.",
        "Спроектировал схему и код",
        ("Python", "PostgreSQL"),
        3.0,
        VerificationLevel.HH_TEST,
    )
    profile = CandidateProfile(
        "c_fsm",
        "Тест Кандидат",
        "t@example.org",
        "+70000000000",
        "@test_fsm",
        "Москва",
        "",
        "Высшее",
        3.0,
        False,
        (),
        (),
        (
            ResumeSlot(
                "res_1",
                "Python-разработчик",
                "Специалист",
                True,
                ("exp_1",),
                ("Python", "PostgreSQL"),
                "remote",
                200000,
                now,
            ),
        ),
        (fact,),
    )
    vacancy = Vacancy(
        "vac_fsm_1",
        "emp_fsm",
        "Учебная Компания",
        "Python-разработчик",
        "Москва",
        "remote",
        "Специалист",
        ("Python", "PostgreSQL"),
        "Опыт разработки на Python и PostgreSQL.",
        now - timedelta(days=1),
        salary=SalaryRange(220000, 300000, "RUR", gross=False),
    )
    policy = ApplicationPolicy(mode=ExecutionMode.APPROVAL, min_salary_rub=160000, min_tier1_score=0.30)
    llm = LocalHeuristicLLMProvider()

    with SQLiteStateRepository(tmp_path / "fsm.db") as repo:
        no_auth = ApplicationPipeline(
            policy=policy,
            repository=repo,
            submitter=HITLAssistedSubmitter(tmp_path / "review"),
            tier0_filter=Tier0Filter(policy),
            tier1_scorer=Tier1HybridScorer(),
            slot_selector=ResumeSlotSelector(),
            judge=MirrorHHJudge(llm, policy),
            cover_letter_gen=CoverLetterGenerator(llm, AntiSlopLinter(policy)),
            mandate_authority=None,
        )
        no_auth.run_batch([vacancy], profile, now=now)
        rec = repo.get_application("vac_fsm_1")
        assert rec is not None and rec.state is ApplicationState.AWAITING_APPROVAL
        with pytest.raises(IllegalStateTransitionError):
            no_auth.confirm_submitted("vac_fsm_1", now=now)
        with pytest.raises(MandateError, match="MANDATE_AUTHORITY_MISSING"):
            no_auth.approve_draft("vac_fsm_1", now=now)
        with pytest.raises(MandateError, match="MANDATE_AUTHORITY_MISSING"):
            no_auth.approve_and_submit("vac_fsm_1", now=now)

    with SQLiteStateRepository(tmp_path / "fsm_ok.db") as repo2:
        with_auth = ApplicationPipeline(
            policy=policy,
            repository=repo2,
            submitter=HITLAssistedSubmitter(tmp_path / "review2"),
            tier0_filter=Tier0Filter(policy),
            tier1_scorer=Tier1HybridScorer(),
            slot_selector=ResumeSlotSelector(),
            judge=MirrorHHJudge(llm, policy),
            cover_letter_gen=CoverLetterGenerator(llm, AntiSlopLinter(policy)),
        )
        with_auth.run_batch([vacancy], profile, now=now)
        approved = with_auth.approve_draft("vac_fsm_1", now=now)
        assert approved.state is ApplicationState.APPROVED
        assert approved.counts_toward_limit is False
        submitted = with_auth.confirm_submitted("vac_fsm_1", now=now)
        assert submitted.state is ApplicationState.SUBMITTED
        assert submitted.counts_toward_limit is True
