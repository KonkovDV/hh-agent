"""Тесты SandboxEvaluator (Q@K) и MCPToolRegistry."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from hh_agent.application.sandbox_eval import SandboxConfig, SandboxEvaluator, SandboxItem
from hh_agent.domain.models import ApplicationPolicy
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json, load_vacancies, vacancy_from_dict
from hh_agent.interfaces.mcp_server import MCPToolRegistry


def test_sandbox_evaluator_tuned_beats_or_matches_baseline() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    raw = load_json("data/fixtures/sandbox_dataset.json")
    items = [
        SandboxItem(vacancy=vacancy_from_dict(r["vacancy"]), ground_truth_outcome=r["ground_truth_outcome"])
        for r in raw
    ]
    ref_now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)

    evaluator = SandboxEvaluator(llm_factory=LocalHeuristicLLMProvider)
    baseline = SandboxConfig(
        name="baseline",
        policy=ApplicationPolicy(min_salary_rub=0, min_tier1_score=0.10),
        use_tier1_gate=False,
        use_mirror_judge=False,
    )
    tuned = SandboxConfig(
        name="tuned",
        policy=ApplicationPolicy(min_salary_rub=160_000, min_tier1_score=0.35),
        use_tier1_gate=True,
        use_mirror_judge=True,
    )
    cmp = evaluator.compare(baseline, tuned, items, profile, k=5, now=ref_now)
    assert cmp.tuned.q_at_k > cmp.baseline.q_at_k
    assert cmp.tuned.ndcg_at_k > cmp.baseline.ndcg_at_k
    assert cmp.tuned.precision_at_k == 1.0
    assert cmp.tuned.token_savings_ratio >= 0.35
    assert cmp.promotion_approved is True


def test_mcp_tool_registry_executes_all_tools() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vac_raw = load_json("data/fixtures/sample_vacancies.json")[0]
    _ = load_vacancies("data/fixtures/sample_vacancies.json")

    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    names = {t["name"] for t in registry.list_tools()}
    assert names == {
        "score_vacancy",
        "select_resume_slot",
        "draft_cover_letter",
        "lint_cover_letter",
        "draft_chat_reply",
        "audit_unified_profile",
        "get_funnel_stats",
        "osint_employer",
        "rank_vacancies_rrf",
        "export_a2a_agent_card",
        "plan_daily_portfolio",
        "diagnose_funnel",
        "compute_recourse",
        "verify_with_notary",
        "export_sarif_audit",
        "audit_system_seams",
        "adapt_resume_ats",
        "build_interview_prep",
        "parse_telegram_vacancy",
        "get_kanban_board",
        "simulate_hh_8_readers",
        "analyze_career_gap",
        "get_market_pulse_and_quartiles",
        "compare_offers_and_scorecard",
    }

    scored = registry.call_tool("score_vacancy", {"vacancy": vac_raw})
    assert scored["selected_resume_id"] == "res_python_backend"
    assert scored["judge_score"] > 0.7

    slot = registry.call_tool("select_resume_slot", {"vacancy": vac_raw})
    assert slot["selected_resume_id"] == "res_python_backend"

    draft = registry.call_tool("draft_cover_letter", {"vacancy": vac_raw})
    assert draft["lint_passed"] is True

    linted = registry.call_tool(
        "lint_cover_letter",
        {"vacancy": vac_raw, "cover_letter": draft["cover_letter"]},
    )
    assert linted["passed"] is True

    reply = registry.call_tool(
        "draft_chat_reply",
        {"vacancy_id": "vac_001", "question": "Расскажите про опыт с Docker?"},
    )
    assert reply["needs_human_escalation"] is False

    audit = registry.call_tool("audit_unified_profile", {})
    assert "findings" in audit

def test_average_ndcg_accounts_for_ties_across_top_k_and_input_order() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vacancy = vacancy_from_dict(load_json("data/fixtures/sandbox_dataset.json")[0]["vacancy"])
    items = [
        SandboxItem(replace(vacancy, vacancy_id=str(i)), outcome)
        for i, outcome in enumerate(("invited", "considered", "irrelevant"))
    ]
    config = SandboxConfig("baseline", ApplicationPolicy(min_salary_rub=0), False, False)
    evaluator = SandboxEvaluator(LocalHeuristicLLMProvider)
    now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)
    first = evaluator.evaluate_config(config, items, profile, k=1, now=now)
    last = evaluator.evaluate_config(config, items[::-1], profile, k=1, now=now)
    assert first.ndcg_at_k == 1 and last.ndcg_at_k == 0
    assert first.tie_averaged_ndcg == last.tie_averaged_ndcg == round((3 + 1 + 0) / 3 / 3, 4)
    assert first.ranked_count == 3
    with pytest.raises(ValueError, match="positive"):
        evaluator.evaluate_config(config, items, profile, k=0)
    with pytest.raises(ValueError, match="Duplicate"):
        evaluator.evaluate_config(config, items + items, profile)
    with pytest.raises(ValueError, match="ground_truth"):
        evaluator.evaluate_config(config, [SandboxItem(vacancy, "pending")], profile)


def test_explain_compares_stages_on_the_same_multidomain_dataset(capsys):
    from hh_agent.interfaces.cli import main

    assert main(["eval-sandbox", "--dataset", "data/fixtures/sandbox_multidomain.json", "--explain"]) == 0
    rows = [line.split("|") for line in capsys.readouterr().out.splitlines() if line.startswith("+ ")]
    assert len(rows) == 5
    before, scored, queue = rows[-3:]
    assert int(before[1]) == int(scored[1]) > int(queue[1])
    assert float(before[3]) > float(scored[3]) > float(scored[2])
