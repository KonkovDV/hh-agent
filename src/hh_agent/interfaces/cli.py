"""Командная строка hh-agent."""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

from hh_agent import __version__
from hh_agent.application.employer_osint import (
    EmployerGroupResolver,
    EmployerOSINTEngine,
    detect_tk_rf_risk_signals,
)
from hh_agent.application.express import analyze_vacancy_express
from hh_agent.application.freshness import UnifiedProfileAuditor
from hh_agent.application.interview_prep import InterviewPrepEngine
from hh_agent.application.market_intelligence import compare_offers, compute_funnel_pulse, compute_salary_quartiles
from hh_agent.application.monetization import build_consultant_client_dossier_html, build_monetization_overview
from hh_agent.application.online_quota import verify_tier1_monotonicity
from hh_agent.application.precision_strategy import StrategySimulator
from hh_agent.application.query_sharding import QueryShardingPlanner
from hh_agent.application.radar_tools import (
    KanbanTrackerEngine,
    TelegramVacancyParser,
    VacancyRedFlagDetector,
    parse_hh_jobposting_html,
)
from hh_agent.domain.errors import ConfigValidationError, HHAgentError
from hh_agent.domain.models import ApplicationPolicy, CandidateProfile, ExecutionMode, SearchQuerySpec, parse_iso_dt
from hh_agent.infrastructure.hh_api_adapter import (
    FixtureVacancySource,
    OfficialHHApiClient,
    hh_api_access_advisory,
)
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json, load_policy, vacancy_from_dict
from hh_agent.infrastructure.logging_setup import setup_logging
from hh_agent.infrastructure.notifiers import TelegramNotifier
from hh_agent.infrastructure.runtime_config import load_dotenv_file, load_runtime_settings
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository

from .cli_cmd.cmd_eval import _load_blind_bundle as _load_blind_bundle
from .cli_cmd.cmd_ops import _build_pipeline as _build_pipeline
from .cli_cmd.common import (
    DEFAULT_DB_PATH as DEFAULT_DB_PATH,
)
from .cli_cmd.common import (
    DEFAULT_DEMO_DB_PATH as DEFAULT_DEMO_DB_PATH,
)
from .cli_cmd.common import (
    DEFAULT_POLICY_PATH as DEFAULT_POLICY_PATH,
)
from .cli_cmd.common import (
    DEFAULT_PROFILE_PATH as DEFAULT_PROFILE_PATH,
)
from .cli_cmd.common import (
    FIXTURE_TIME as FIXTURE_TIME,
)
from .cli_cmd.common import (
    LOCAL_POLICY_PATH as LOCAL_POLICY_PATH,
)
from .cli_cmd.common import (
    LOCAL_PROFILE_PATH as LOCAL_PROFILE_PATH,
)
from .cli_cmd.parser import build_parser as build_parser
from .protocol_2027 import redact_public_fields


def _print_redacted_json(payload: dict[str, Any], profile: CandidateProfile | None = None) -> None:
    print(json.dumps(redact_public_fields(payload, profile), ensure_ascii=False, indent=2))


def _redact_text(text: str, profile: CandidateProfile | None = None) -> str:
    return str(redact_public_fields({"text": text}, profile)["text"])


def _cmd_doctor(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    settings = load_runtime_settings(args.policy)
    try:
        profile = load_candidate_profile(args.profile)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ConfigValidationError(f"Проверьте формат профиля {args.profile}") from exc
    if not profile.resume_slots:
        raise ConfigValidationError(f"В профиле {args.profile} нет резюме")
    print("=== hh-agent doctor: конфигурация валидна ===")
    print(f"  policy: {args.policy}")
    print(f"  mode: {policy.mode.value}")
    print(f"  guard enable_real_apply: {policy.enable_real_apply}")
    print(f"  guard auto_apply_enabled: {policy.auto_apply_enabled}")
    print(f"  auto_min_score: {policy.auto_min_score:.2f}")
    print(f"  скользящий 24ч лимит: {policy.max_daily_applications}")
    print(f"  пачка за цикл: {policy.batch_size}")
    print(f"  рабочее окно: {policy.work_window_start_hour:02d}:00–{policy.work_window_end_hour:02d}:00")
    print(_redact_text(f"  employer_cooldown_days: {policy.employer_cooldown_days}"))
    print(f"  seen TTL (applied/filtered): {policy.seen_applied_ttl_days}д / {policy.seen_filtered_ttl_days}д")
    print(f"  профиль ({args.profile}) — резюме {len(profile.resume_slots)}, фактов {len(profile.evidence_facts)}")
    print(f"  LLM configured (env/key): {settings.llm_explicitly_configured} (model={settings.llm_model})")
    print(f"  Telegram configured: {bool(settings.tg_bot_token and settings.tg_admin_chat_id)}")
    print(f"  HH OAuth token present: {bool(settings.hh_access_token)}")
    api_advisory = hh_api_access_advisory(has_oauth_token=bool(settings.hh_access_token))
    print(
        f"  hh.ru API policy ({api_advisory['policy_effective_date']}): {api_advisory['status']} — "
        f"{api_advisory['message']}"
    )
    if policy.mode is ExecutionMode.AUTO and not (policy.enable_real_apply and policy.auto_apply_enabled):
        print("  ВНИМАНИЕ: mode=auto без обоих guard-флагов работает как approval.")

    findings = UnifiedProfileAuditor().audit(profile)
    print(f"  profile audit: {len(findings)} замечаний ({[f.code for f in findings]})")
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            chain_ok, count_or_id, _ = repo.verify_audit_chain()
            cons_ok, mismatches = repo.verify_state_event_consistency()
        print(f"  sqlite ({args.db}): audit_chain_ok={chain_ok} ({count_or_id}), consistency_ok={cons_ok} ({mismatches})")
        if not chain_ok or not cons_ok:
            return 1
    if args.live:
        print("\n=== Live diagnostics ===")
        client = OfficialHHApiClient(settings.hh_access_token, hh_user_agent=settings.hh_user_agent)
        hh_status = client.health_check()
        print(f"  api.hh.ru: {'OK' if hh_status['ok'] else 'WARN'} ({hh_status})")
        if settings.tg_bot_token and settings.tg_admin_chat_id:
            try:
                tg_me = TelegramNotifier(
                    settings.tg_bot_token,
                    settings.tg_admin_chat_id,
                    admin_user_id=settings.tg_admin_user_id or None,
                ).get_me()
                print(f"  telegram getMe: OK (bot=@{(tg_me.get('result') or {}).get('username', '?')})")
            except RuntimeError as exc:
                print(f"  telegram getMe: WARN ({exc})")
        else:
            print("  telegram getMe: SKIP (TG_BOT_TOKEN / TG_ADMIN_CHAT_ID не заданы)")
    return 0

def _cmd_osint(args: argparse.Namespace) -> int:
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    target = next(
        (v for v in vacancies if v.employer_id == args.employer_id and (not args.vacancy_id or v.vacancy_id == args.vacancy_id)),
        None,
    )
    if target is None:
        print(_redact_text(f"Вакансия для работодателя {args.employer_id} не найдена"), file=sys.stderr)
        return 1
    dossier = EmployerOSINTEngine().analyze(target, vacancies, inn=args.inn, now=ref_now)
    _print_redacted_json(
        {
            "employer_id": dossier.employer_id,
            "employer_name": dossier.employer_name,
            "target_vacancy_id": dossier.target_vacancy_id,
            "open_vacancies_count": dossier.open_vacancies_count,
            "sibling_titles": list(dossier.sibling_titles),
            "inferred_infra_stack": list(dossier.inferred_infra_stack),
            "hidden_constraints": list(dossier.hidden_constraints),
            "salary_transparency_ratio": dossier.salary_transparency_ratio,
            "ghost_status": dossier.ghost_status.value,
            "ghost_reasons": list(dossier.ghost_reasons),
            "inn_valid": dossier.inn_valid,
            "employer_health_score": dossier.employer_health_score,
            "recommended_tier": dossier.recommended_tier.value,
            "expected_value_score": dossier.expected_value_score,
            "sniper_brief": dossier.sniper_brief,
        }
    )
    return 0

def _cmd_simulate_strategy(args: argparse.Namespace) -> int:
    sim = StrategySimulator()
    results = sim.compare_strategies(
        horizon_days=args.days,
        daily_relevant_supply=args.supply,
        base_top_p=args.base_top_p,
    )
    print(
        f"=== Симуляция стратегий (horizon={args.days} дн., M_rel={args.supply}/день, p_max={args.base_top_p:.2f}) ==="
    )
    print(
        f"{'Стратегия':<20} | {'N/д':<4} | {'Откл':<5} | {'InvRaw':<6} | {'InvAtt':<6} | "
        f"{'Rate':<5} | {'Offers':<6} | {'Surv':<6} | {'Burn':<5} | {'Hours':<5} | {'U(pi,N)':<7}"
    )
    for r in results:
        print(
            _redact_text(
                f"{r.strategy_name:<20} | {r.daily_volume:<4} | {r.total_applications:<5} | "
                f"{r.expected_invites_raw:<6.1f} | {r.expected_invites_attended:<6.1f} | "
                f"{r.avg_invite_rate * 100:<4.1f}% | {r.expected_quality_offers:<6.3f} | "
                f"{r.survival_probability * 100:<5.1f}% | {r.burned_employers:<5.1f} | "
                f"{r.human_hours_total:<5.1f} | {r.net_career_utility:<7.2f}"
            )
        )
    return 0

def _cmd_audit_seams(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    mono = verify_tier1_monotonicity(profile, vacancies, now=ref_now)
    profile_findings = UnifiedProfileAuditor().audit(profile, now=ref_now)
    resolver = EmployerGroupResolver()
    holdings = {
        v.vacancy_id: resolver.resolve_holding(v.employer_id, v.employer_name)
        for v in vacancies
    }
    tk_signals = {
        v.vacancy_id: sigs
        for v in vacancies
        if (sigs := detect_tk_rf_risk_signals(f"{v.title}\n{v.description}"))
    }
    shard_report = QueryShardingPlanner().plan_shards_audited(
        SearchQuerySpec(text="Python"),
        total_found=args.sharding_total,
    )
    db_check: dict[str, object] = {"checked": False}
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            chain_ok, chain_cnt, _, merkle_hex, tree_size = repo.verify_audit_and_merkle()
            cons_ok, mismatches = repo.verify_state_event_consistency()
            _ = merkle_hex, tree_size
        db_check = {
            "checked": True,
            "audit_chain_ok": chain_ok,
            "events": chain_cnt if chain_ok else None,
            "state_event_consistency_ok": cons_ok,
            "mismatches": mismatches,
            "merkle_root_sha256": merkle_hex,
            "merkle_tree_size": tree_size,
        }
    _print_redacted_json(
        {
            "version": __version__,
            "monotonicity_certified": mono.certified,
            "monotonicity_checked_pairs": mono.checked_pairs,
            "monotonicity_counterexamples": mono.counterexamples,
            "profile_finding_codes": [f.code for f in profile_findings],
            "holdings_resolved": holdings,
            "tk_rf_advisory_signals": tk_signals,
            "sharding_audit": {
                "shards": len(shard_report.shards),
                "estimated_total": shard_report.estimated_total,
                "worst_case_truncated": shard_report.worst_case_truncated,
                "coverage_lower_bound": shard_report.coverage_lower_bound,
                "warnings": shard_report.warnings,
            },
            "db_integrity": db_check,
        },
        profile,
    )
    return 0 if (mono.certified and db_check.get("state_event_consistency_ok", True)) else 2

def _cmd_prep_interview(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    target = next((v for v in vacancies if v.vacancy_id == args.vacancy_id), None)
    if target is None:
        print(f"Вакансия {args.vacancy_id} не найдена", file=sys.stderr)
        return 1
    dossier = EmployerOSINTEngine().analyze(target, vacancies, now=ref_now)
    red_flags = VacancyRedFlagDetector().analyze(target)
    pack = InterviewPrepEngine(LocalHeuristicLLMProvider()).build_prep_pack(
        target,
        profile,
        osint_dossier=dossier,
        red_flag_report=red_flags,
        interview_role=args.interview_role,
    )
    payload = dataclasses.asdict(pack)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _print_redacted_json(
        {
            "vacancy_id": pack.vacancy_id,
            "interview": dataclasses.asdict(pack.brief),
            "topics": len(pack.topic_map),
            "star_stories": len(pack.star_stories),
            "mock_questions": len(pack.mock_questions),
            "five_minute_traps": pack.five_minute_traps,
            "salary_brief": dataclasses.asdict(pack.salary_brief),
            "questions_for_employer": pack.questions_for_employer,
            "out": str(Path(args.out).resolve()) if args.out else None,
        },
        profile,
    )
    return 0

def _cmd_parse_tg(args: argparse.Namespace) -> int:
    raw_text = Path(args.file).read_text(encoding="utf-8") if args.file else args.text
    parsed = TelegramVacancyParser().parse_raw_post(raw_text, channel=args.channel)
    rf = VacancyRedFlagDetector().analyze(parsed.vacancy)
    sal = parsed.vacancy.salary
    _print_redacted_json(
        {
            "vacancy_id": parsed.vacancy.vacancy_id,
            "employer_name": parsed.vacancy.employer_name,
            "title": parsed.vacancy.title,
            "area": parsed.vacancy.area,
            "work_format": parsed.vacancy.work_format,
            "salary": dataclasses.asdict(sal) if sal else None,
            "key_skills": list(parsed.vacancy.key_skills),
            "direct_contacts": list(parsed.direct_contacts),
            "parsing_warnings": list(parsed.parsing_warnings),
            "red_flags": {
                "risk_score": rf.risk_score,
                "risk_level": rf.risk_level,
                "findings": [dataclasses.asdict(f) for f in rf.findings],
            },
        }
    )
    return 0

def _cmd_kanban(args: argparse.Namespace) -> int:
    ref_now = parse_iso_dt(args.now) if args.now else None
    with SQLiteStateRepository(args.db) as repo:
        records = repo.list_applications()
    engine = KanbanTrackerEngine()
    board = engine.build_board(records, now=ref_now)
    if args.out_html:
        out = Path(args.out_html)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(_redact_text(engine.render_kanban_html(board)), encoding="utf-8")
    print(json.dumps(
        {
            "db": args.db,
            "total_cards": board.total_cards,
            "counts_by_column": {k: len(v) for k, v in board.columns.items()},
            "reminders": [dataclasses.asdict(r) for r in board.reminders],
            "out_html": str(Path(args.out_html).resolve()) if args.out_html else None,
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0

def _cmd_sync_live(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    profile = load_candidate_profile(args.profile)
    settings = load_runtime_settings(args.policy)
    advisory = hh_api_access_advisory(has_oauth_token=bool(settings.hh_access_token))
    print(f"DEPRECATION WARNING (sync-live): {advisory['message']}", file=sys.stderr)
    client = OfficialHHApiClient(
        access_token=settings.hh_access_token,
        hh_user_agent=settings.hh_user_agent,
    )
    vacs = client.fetch_vacancies_hydrated(
        SearchQuerySpec(text=args.query, area=args.area, per_page=min(50, args.per_page)),
        detail_limit=args.hydrate,
    )
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(
            policy,
            repo,
            args.review_dir,
            policy_path=args.policy,
            llm_mode=args.llm_mode,
        )
        results = pipeline.run_batch(vacs, profile)
        stats = repo.get_funnel_stats()
    _print_redacted_json(
        {
            "query": args.query,
            "area": args.area,
            "fetched": len(vacs),
            "processed": len(results),
            "items": [
                {
                    "vacancy_id": r.vacancy_id,
                    "employer_name": r.employer_name,
                    "title": r.title,
                    "state": r.state.value,
                    "tier1_score": r.tier1_score,
                    "judge_score": r.judge_score,
                    "reason": r.reason,
                }
                for r in results
            ],
            "deprecation_notice": advisory,
            "funnel": stats,
        },
        profile,
    )
    return 0

def _cmd_market_pulse(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies() if args.vacancies else []
    records = []
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            if not vacancies:
                vacancies = repo.list_vacancies(limit=100)
            records = repo.list_applications()
    target = next((s.desired_salary_rub for s in profile.resume_slots if s.desired_salary_rub), None)
    payload = {
        "salary_quartiles": compute_salary_quartiles(vacancies, candidate_target_rub=target),
        "funnel_pulse": compute_funnel_pulse(records, days=args.days),
    }
    _print_redacted_json(payload, profile)
    return 0

def _cmd_compare_offers(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    result = compare_offers(
        vacancies,
        profile,
        relocation_ready=args.relocation_ready,
        now=ref_now,
    )
    _print_redacted_json(result, profile)
    return 0

def _cmd_express(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy) if Path(args.policy).is_file() else ApplicationPolicy()
    profile = load_candidate_profile(args.profile)
    ref_now = parse_iso_dt(args.now) if args.now else None
    if args.vacancy_file:
        raw_text = Path(args.vacancy_file).read_text(encoding="utf-8")
        target = TelegramVacancyParser().parse_raw_post(
            raw_text, channel="cli_express", published_at=ref_now
        ).vacancy
    else:
        vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
        found = next((v for v in vacancies if v.vacancy_id == args.vacancy_id), None)
        if found is None:
            print(f"Вакансия {args.vacancy_id} не найдена", file=sys.stderr)
            return 1
        target = found
    slot = profile.get_slot(args.resume_id) if args.resume_id else None
    result = analyze_vacancy_express(
        target,
        profile,
        policy=policy,
        slot=slot,
        now=ref_now,
        compact=bool(getattr(args, "compact", False)),
    )
    _print_redacted_json(result, profile)
    return 0

def _cmd_check_vacancy_html(args: argparse.Namespace) -> int:
    raw_html = Path(args.file).read_text(encoding="utf-8")
    ref_now = parse_iso_dt(args.now) if args.now else None
    parsed = parse_hh_jobposting_html(raw_html, now=ref_now)
    vac = parsed["vacancy"]
    payload = {
        "status": parsed["status"],
        "is_open": parsed["is_open"],
        "valid_through": parsed["valid_through"],
        "template_archive_trap_ignored": parsed["template_archive_trap_ignored"],
        "vacancy_id": vac.vacancy_id,
        "title": vac.title,
        "employer_name": vac.employer_name,
        "area": vac.area,
        "work_format": vac.work_format,
        "archived": vac.archived,
        "salary": dataclasses.asdict(vac.salary) if vac.salary is not None else None,
        "key_skills": list(vac.key_skills),
    }
    _print_redacted_json(payload)
    return 0 if parsed["is_open"] else 4

def _cmd_monetization_plan(args: argparse.Namespace) -> int:
    payload = build_monetization_overview(
        monthly_active_oss_users=args.oss_users,
        consultant_seats=args.consultant_seats,
        clients_per_month=args.clients_per_month,
        consultant_hourly_rate_rub=args.hourly_rate_rub,
    )
    _print_redacted_json(payload)
    return 0

def _cmd_consultant_dossier(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancy = None
    if args.vacancy_file:
        vacancy = vacancy_from_dict(load_json(args.vacancy_file))
    elif args.vacancy_id and args.db:
        with SQLiteStateRepository(args.db) as repo:
            vacancy = repo.get_vacancy(args.vacancy_id)
    if vacancy is None:
        raise ConfigValidationError("Укажите --vacancy-file или существующий --vacancy-id в --db")
    html_text, meta = build_consultant_client_dossier_html(
        vacancy,
        profile,
        brand_name=args.brand,
        consultant_note=args.note,
        include_cover_letter_draft=not bool(args.no_letter),
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(_redact_text(html_text, profile), encoding="utf-8")
    meta["out"] = str(out_path)
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0

def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    load_dotenv_file()
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging("DEBUG" if args.verbose else "INFO")
    try:
        return int(args.func(args))
    except (HHAgentError, OSError, ValueError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
