"""Тесты Precision-First стратегии: StrategySimulator, PrecisionPortfolioPlanner, FunnelDiagnosticsEngine и MCP."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from hh_agent.application.precision_strategy import (
    FunnelDiagnosticsEngine,
    PrecisionPortfolioPlanner,
    SearchRegime,
    StrategySimulator,
)
from hh_agent.domain.models import ApplicationPolicy
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json, load_vacancies
from hh_agent.interfaces.mcp_server import MCPToolRegistry


def test_strategy_simulator_proves_precision_first_on_core_market() -> None:
    sim = StrategySimulator()
    results = sim.compare_strategies(horizon_days=60, daily_relevant_supply=18, base_top_p=0.14)
    by_name = {r.strategy_name: r for r in results}

    assert results[0].strategy_name == "precision_first_18"
    prec = by_name["precision_first_18"]
    blind = by_name["blind_spray_200"]

    # Разрешение парадокса: blind может собрать больше сырых приглашений, но проигрывает по офферам, выживанию и полезности
    assert blind.expected_invites_raw > prec.expected_invites_raw
    assert prec.net_career_utility > blind.net_career_utility
    assert prec.survival_probability > blind.survival_probability
    assert prec.expected_quality_offers > blind.expected_quality_offers
    assert prec.burned_employers < blind.burned_employers


def test_strategy_simulator_adapts_to_niche_supply() -> None:
    sim = StrategySimulator()
    results = sim.compare_strategies(horizon_days=60, daily_relevant_supply=3, base_top_p=0.14)
    by_name = {r.strategy_name: r for r in results}

    assert results[0].strategy_name == "pure_sniper_3"
    sniper = by_name["pure_sniper_3"]
    blind = by_name["blind_spray_200"]
    prec = by_name["precision_first_18"]

    assert sniper.net_career_utility > blind.net_career_utility
    assert sniper.net_career_utility > prec.net_career_utility
    assert sniper.burned_employers < prec.burned_employers
    assert sniper.burned_employers < 1.0


def test_daily_portfolio_planner_enforces_ev_cutoff_ghost_filter_and_backpressure() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vacs = load_vacancies("data/fixtures/sample_vacancies_osint.json")
    ref_now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)
    planner = PrecisionPortfolioPlanner()

    # 1. core_precision отбрасывает GHOST_RISK и IRRELEVANT_STACK
    core = planner.build_daily_plan(vacs, profile, regime=SearchRegime.CORE_PRECISION, now=ref_now)
    core_ids = {item.vacancy_id for item in core.selected}
    assert "osint_fintech_fresh" in core_ids
    assert "osint_csp_bio" in core_ids
    assert core.skipped_reasons["osint_ghost_reserve"] == "GHOST_RISK"
    assert core.skipped_reasons["osint_php_noise"] == "IRRELEVANT_STACK"

    subset = planner.build_daily_plan(
        [replace(v, archived=v.vacancy_id == "osint_fintech_fresh") for v in vacs], profile,
        now=ref_now, excluded={"osint_csp_bio": "SUBMITTED"},
    )
    assert subset.skipped_reasons["osint_fintech_fresh"] == "ARCHIVED"
    assert subset.skipped_reasons["osint_csp_bio"] == "SUBMITTED"
    assert not {"osint_fintech_fresh", "osint_csp_bio"} & {v.vacancy_id for v in subset.selected}

    # 2. niche_sniper режет osint_csp_data (EV < 0.35)
    niche = planner.build_daily_plan(vacs, profile, regime=SearchRegime.NICHE_SNIPER, now=ref_now)
    assert niche.skipped_reasons["osint_csp_data"].startswith("MARGINAL_EV_CUTOFF_")

    # 3. passive_upgrade жёстко режет вакансии с EV < 0.55
    passive = planner.build_daily_plan(vacs, profile, regime=SearchRegime.PASSIVE_UPGRADE, now=ref_now)
    assert all(item.marginal_ev >= 0.55 for item in passive.selected)

    # 4. Backpressure по календарю интервью: пропускает только Tier S (<= 2)
    sat_int = planner.build_daily_plan(
        vacs,
        profile,
        regime=SearchRegime.CORE_PRECISION,
        active_interviews_week=7,
        now=ref_now,
    )
    assert sat_int.stopped_reason == "INTERVIEW_BANDWIDTH_SATURATED"
    assert sat_int.effective_daily_cap == 2
    assert len(sat_int.selected) <= 2
    assert all(item.tier.value == "TIER_S_SNIPER" for item in sat_int.selected)
    assert sat_int.skipped_reasons["osint_fintech_fresh"] == "INTERVIEW_BANDWIDTH_SATURATED"

    # 5. Backpressure по очереди HITL-ревью: полный стоп
    sat_rev = planner.build_daily_plan(
        vacs,
        profile,
        regime=SearchRegime.CORE_PRECISION,
        active_pending_reviews=12,
        now=ref_now,
    )
    assert sat_rev.stopped_reason == "REVIEW_QUEUE_BACKPRESSURE"
    assert sat_rev.effective_daily_cap == 0
    assert sat_rev.selected == []


def test_funnel_diagnostics_detects_leaks_and_pauses_on_collapse() -> None:
    diag = FunnelDiagnosticsEngine()

    small = diag.diagnose({"SUBMITTED": 5})
    assert [r.code for r in small] == ["INSUFFICIENT_SAMPLE_KEEP_COLLECTING"]

    low_view = diag.diagnose({"SUBMITTED": 20, "VIEWED": 2, "INVITED": 0})
    assert any(r.code == "LOW_VIEW_RATE" for r in low_view)

    collapse = diag.diagnose({"VIEWED": 15, "INVITED": 0})
    collapse_rec = next(r for r in collapse if r.code == "LOW_VIEW_TO_INVITE_PAUSE_AND_AUDIT")
    assert collapse_rec.severity == "critical"
    assert collapse_rec.pause_sending is True

    slow_chat = diag.diagnose({"CHAT_AI_FOLLOWUP": 4, "INVITED": 0}, avg_chat_sla_min=45.0)
    assert any(r.code == "SLOW_AI_CHAT_SLA" for r in slow_chat)

    bottleneck = diag.diagnose({"PAUSED_HUMAN_ACTION": 6, "AWAITING_APPROVAL": 2})
    assert any(r.code == "MANUAL_QUEUE_BOTTLENECK" for r in bottleneck)


def test_new_mcp_tools_plan_and_diagnose() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    raw_vacs = load_json("data/fixtures/sample_vacancies_osint.json")
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)

    plan = registry.call_tool(
        "plan_daily_portfolio",
        {"vacancies": raw_vacs, "regime": "core_precision"},
    )
    assert plan["regime"] == "core_precision"
    assert plan["skipped_reasons"]["osint_ghost_reserve"] == "GHOST_RISK"
    assert len(plan["selected"]) >= 2

    diag = registry.call_tool(
        "diagnose_funnel",
        {"by_state": {"VIEWED": 12, "INVITED": 0}, "avg_chat_sla_min": 15.0},
    )
    assert diag["pause_sending"] is True
    assert any(r["code"] == "LOW_VIEW_TO_INVITE_PAUSE_AND_AUDIT" for r in diag["recommendations"])
