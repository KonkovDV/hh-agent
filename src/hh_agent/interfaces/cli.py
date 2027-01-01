"""Командная строка hh-agent."""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import secrets
import sys
import time
from datetime import timedelta
from pathlib import Path

from hh_agent import __version__
from hh_agent.application.a2a_protocol import (
    build_agent_morning_brief,
    build_cloud_agent_profile,
    evaluate_a2a_inquiry,
    inquiry_from_dict,
)
from hh_agent.application.ats_templates import (
    build_application_submission_bundle,
    export_adapted_resume_docx,
    export_adapted_resume_json_resume,
    export_adapted_resume_latex,
    preview_llm_payload,
    verify_ats_roundtrip,
)
from hh_agent.application.bandit import DEFAULT_LETTER_STYLES, ThompsonSamplingRouter
from hh_agent.application.blind_eval import (
    BlindBundle,
    BlindEvalPair,
    ReviewerLabel,
    agreement_report_to_dict,
    blind_eval_report_to_dict,
    compute_bundle_sha256,
    evaluate_blind_bundle,
    export_blind_packet,
    reconcile_reviewer_sheets,
    reconciled_labels_from_dict,
    reconciled_labels_to_dict,
    reviewer_sheet_from_dict,
)
from hh_agent.application.career_os import (
    CareerLifecycleMode,
    evaluate_personal_career_os,
    vacancy_to_a2a_inquiry,
)
from hh_agent.application.chat_copilot import EmployerChatCoPilot
from hh_agent.application.claim_verifier import ClaimVerifier, OutputLeakGuard
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.draft_review import approval_revision, build_screening_gap_report, review_draft
from hh_agent.application.employer_osint import (
    EmployerGroupResolver,
    EmployerOSINTEngine,
    detect_tk_rf_risk_signals,
)
from hh_agent.application.express import analyze_vacancy_express
from hh_agent.application.fact_coach import audit_fact_ledger_star_car
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.followup import FollowupCadence
from hh_agent.application.freshness import ResumeFreshnessScheduler, UnifiedProfileAuditor
from hh_agent.application.ghost_jobs import detect_repost
from hh_agent.application.hh_engine_twin import HH8ReaderDigitalTwin
from hh_agent.application.interview_prep import InterviewPrepEngine
from hh_agent.application.market_intelligence import (
    compare_offers,
    compute_funnel_pulse,
    compute_salary_quartiles,
)
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.monetization import (
    build_consultant_client_dossier_html,
    build_monetization_overview,
    verify_commercial_entitlement,
)
from hh_agent.application.offer_stage import ContractCompanion, SalaryGapAnalyzer, generate_negotiation_draft
from hh_agent.application.online_quota import ActionableRecourseEngine, verify_tier1_monotonicity
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.precision_strategy import (
    FunnelDiagnosticsEngine,
    PrecisionPortfolioPlanner,
    SearchRegime,
    StrategySimulator,
)
from hh_agent.application.profile_comparison import compare_profiles
from hh_agent.application.profile_merge import merge_candidate_profiles
from hh_agent.application.query_sharding import QueryShardingPlanner
from hh_agent.application.radar_tools import (
    KanbanTrackerEngine,
    TelegramVacancyParser,
    VacancyRedFlagDetector,
    parse_hh_jobposting_html,
)
from hh_agent.application.reply_watch import ReplyClassifier
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter, compute_keyword_gap_diff
from hh_agent.application.rrf_ranker import ReciprocalRankFusionRanker
from hh_agent.application.sandbox_eval import (
    HOLDOUT_DATASET_JCS_SHA256,
    HOLDOUT_DATASET_SHA256,
    HOLDOUT_PREREGISTERED_CONFIG,
    HOLDOUT_PREREGISTERED_PARAMS,
    SandboxConfig,
    SandboxEvaluator,
    SandboxItem,
    SandboxMetrics,
    compute_holdout_jcs_sha256,
    compute_paired_power_sample_size,
    compute_tost_equivalence,
    verify_holdout_bytes,
)
from hh_agent.application.scheduler import CycleRunner
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.application.search_lab import compare_search
from hh_agent.application.skill_graph import analyze_career_gap
from hh_agent.application.story_bank import StoryBank
from hh_agent.domain.errors import ConfigValidationError, HHAgentError
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    BanditArmStats,
    CandidateProfile,
    ChatQuestion,
    ExecutionMode,
    SearchQuerySpec,
    parse_iso_dt,
    utc_now,
)
from hh_agent.infrastructure.agent_connect import connect_all_agents
from hh_agent.infrastructure.autopilot import AutopilotController
from hh_agent.infrastructure.backup import export_workspace_backup, restore_workspace_backup, verify_workspace_backup
from hh_agent.infrastructure.career_page_import import import_career_feed
from hh_agent.infrastructure.credentials_import import import_credentials_to_profile
from hh_agent.infrastructure.hh_api_adapter import (
    FixtureVacancySource,
    OfficialHHApiClient,
    hh_api_access_advisory,
)
from hh_agent.infrastructure.hh_oauth import HHOAuthClient, HHOAuthConfig
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import (
    candidate_profile_from_dict,
    load_candidate_profile,
    load_json,
    load_policy,
    vacancy_from_dict,
)
from hh_agent.infrastructure.logging_setup import setup_logging
from hh_agent.infrastructure.notifiers import (
    ConsoleNotifier,
    TelegramInteractiveBot,
    TelegramNotifier,
)
from hh_agent.infrastructure.runtime_config import (
    bootstrap_workspace,
    build_llm_provider,
    file_revision,
    import_resume_text_to_profile,
    import_resume_to_profile,
    list_profile_snapshots,
    load_dotenv_file,
    load_runtime_settings,
    rollback_profile_snapshot,
    save_profile_json,
)
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter
from hh_agent.safety import (
    BatchLimiter,
    ChallengeCooldown,
    CircuitBreaker,
    MandateAuthority,
    NotaryViolation,
    PacingController,
    PacingProfile,
    RollingDailyLimiter,
    WorkWindow,
    instance_lock,
    verify_application_package,
)

from .attestation_export import build_human_oversight_log, build_in_toto_statement, render_sarif_json
from .mcp_server import TOOL_PROFILES, MCPToolRegistry
from .protocol_2027 import build_a2a_agent_card, build_vc_claim_bundle, redact_public_fields

DEFAULT_POLICY_PATH = "config/config.example.toml"
DEFAULT_DB_PATH = "outputs/hh_agent.db"
DEFAULT_DEMO_DB_PATH = "outputs/demo.db"
DEFAULT_PROFILE_PATH = "data/fixtures/candidate_profile.example.json"
LOCAL_PROFILE_PATH = "data/private/candidate_profile.json"
LOCAL_POLICY_PATH = "config/config.local.toml"
FIXTURE_TIME = "2026-12-26T18:00:00+03:00"


def _build_pipeline(
    policy: ApplicationPolicy,
    repo: SQLiteStateRepository,
    review_dir: str | Path,
    *,
    policy_path: str | Path | None = None,
    llm_mode: str = "heuristic",
    notifier: ConsoleNotifier | TelegramNotifier | None = None,
    mandate_authority: MandateAuthority | None = None,
) -> tuple[ApplicationPipeline, PacingController, BatchLimiter]:
    settings = load_runtime_settings(policy_path)
    llm = build_llm_provider(policy, settings, cache_repo=repo, provider_mode=llm_mode)
    linter = AntiSlopLinter(policy)
    cooldown = ChallengeCooldown()
    pacer = PacingController(
        PacingProfile(
            base_delay=policy.pacing_base_delay,
            long_pause_chance=policy.pacing_long_pause_chance,
            long_pause=policy.pacing_long_pause,
            micro_rest_every=policy.pacing_micro_rest_every,
            micro_rest=policy.pacing_micro_rest,
            rest_after_applies=policy.pacing_rest_after_applies,
            rest_seconds=policy.pacing_rest_seconds,
        ),
        cooldown=cooldown,
    )
    batch = BatchLimiter(policy.batch_size)
    initial_stamps = repo.counted_timestamps_since(utc_now() - timedelta(days=1))
    if mandate_authority is None:
        raw_key = os.environ.get("HH_AGENT_MANDATE_KEY", "").encode("utf-8")
        key = raw_key if len(raw_key) >= 32 else secrets.token_bytes(32)
        eff_mandate: MandateAuthority = MandateAuthority(key)
    else:
        eff_mandate = mandate_authority
    pipeline = ApplicationPipeline(
        policy=policy,
        repository=repo,
        submitter=HITLAssistedSubmitter(review_dir),
        tier0_filter=Tier0Filter(policy),
        tier1_scorer=Tier1HybridScorer(),
        slot_selector=ResumeSlotSelector(policy.dilution_penalty_weight),
        judge=MirrorHHJudge(llm, policy),
        cover_letter_gen=CoverLetterGenerator(llm, linter),
        circuit_breaker=CircuitBreaker(
            failure_threshold=policy.breaker_failure_threshold,
            reset_after_sec=policy.breaker_reset_after_sec,
        ),
        challenge_cooldown=cooldown,
        daily_limiter=RollingDailyLimiter(policy.max_daily_applications, initial=initial_stamps),
        batch_limiter=batch,
        work_window=WorkWindow(policy.work_window_start_hour, policy.work_window_end_hour),
        pacer=pacer,
        notifier=notifier or ConsoleNotifier(),
        bandit_router=ThompsonSamplingRouter(),
        mandate_authority=eff_mandate,
        enable_notary_gate=True,
    )
    return pipeline, pacer, batch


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
    print(f"  employer_cooldown_days: {policy.employer_cooldown_days}")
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


def _cmd_demo(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    if args.mode:
        policy = dataclasses.replace(policy, mode=ExecutionMode(args.mode))
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None

    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(policy, repo, args.review_dir)
        results = pipeline.run_batch(vacancies, profile, now=ref_now)
        stats = repo.get_funnel_stats()

    print(f"=== Результаты прогона hh-agent demo (mode={policy.mode.value}) ===")
    for r in results:
        t1 = f"{r.tier1_score:.2f}" if r.tier1_score is not None else "-"
        js = f"{r.judge_score:.2f}" if r.judge_score is not None else "-"
        res = r.resume_id or "-"
        print(
            f"[{r.vacancy_id}] {r.state.value:<20} | resume={res:<18} | "
            f"T1={t1:<4} | Judge={js:<4} | {r.reason}"
        )
    print("\n=== Воронка SQLite ===")
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print(f"\nКарточки HITL-ревью сохранены в: {Path(args.review_dir).resolve()}")
    return 0


def _cmd_queue(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        if args.mark_viewed:
            repo.mark_manual_viewed(args.mark_viewed)
            print(f"Помечено просмотренным: {args.mark_viewed}")
        items = repo.list_manual_queue()
    if not items:
        print("Ручная очередь пуста.")
        return 0
    print(f"=== Ручная очередь ({len(items)}) ===")
    for item in items:
        mark = " (просмотрено)" if item.viewed else ""
        url = f" | {item.action_url}" if item.action_url else ""
        print(f"- [{item.vacancy_id}] {item.reason}: {item.preview}{url}{mark}")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    if args.live and args.now:
        raise ConfigValidationError("--now доступен только для локальных данных")
    policy_path = args.policy or (LOCAL_POLICY_PATH if args.live else DEFAULT_POLICY_PATH)
    profile_path = args.profile or (LOCAL_PROFILE_PATH if args.live else DEFAULT_PROFILE_PATH)
    policy = load_policy(policy_path)
    if args.mode:
        policy = dataclasses.replace(policy, mode=ExecutionMode(args.mode))
    profile = load_candidate_profile(profile_path)
    settings = load_runtime_settings(policy_path)
    ref_now = None if args.live else parse_iso_dt(args.now or FIXTURE_TIME)
    notifier: ConsoleNotifier | TelegramNotifier = ConsoleNotifier()
    if args.telegram and settings.tg_bot_token and settings.tg_admin_chat_id:
        notifier = TelegramNotifier(
            settings.tg_bot_token,
            settings.tg_admin_chat_id,
            admin_user_id=settings.tg_admin_user_id or None,
        )

    queries: list[SearchQuerySpec] | None = None
    if args.live:
        source: FixtureVacancySource | OfficialHHApiClient = OfficialHHApiClient(
            access_token=settings.hh_access_token,
            hh_user_agent=settings.hh_user_agent,
        )
        queries = [
            SearchQuerySpec(
                text=args.query,
                area=args.area,
                per_page=min(50, args.per_page),
            )
        ]
    else:
        source = FixtureVacancySource(args.vacancies)

    with instance_lock(args.lock_file), SQLiteStateRepository(args.db) as repo:
        pipeline, pacer, batch = _build_pipeline(
            policy,
            repo,
            args.review_dir,
            policy_path=policy_path,
            llm_mode=args.llm_mode or ("auto" if args.live else "heuristic"),
            notifier=notifier,
        )
        if args.live and queries is not None:
            client = source
            assert isinstance(client, OfficialHHApiClient)
            vacs = client.fetch_vacancies_hydrated(queries[0], detail_limit=args.hydrate)
            results = pipeline.run_batch(vacs, profile, now=ref_now)
            counts: dict[str, int] = {}
            for item in results:
                counts[item.state.value] = counts.get(item.state.value, 0) + 1
            print(f"Live-цикл: processed={len(results)}, counts={counts}")
            return 0
        runner = CycleRunner(
            source=source,
            pipeline=pipeline,
            pacer=pacer,
            batch_limiter=batch,
            sleeper=(lambda s: None) if args.fixture else time.sleep,
        )
        summaries = runner.run_forever(
            profile,
            interval_sec=args.interval_sec,
            max_cycles=args.max_cycles,
            now=ref_now,
        )
    for idx, summary in enumerate(summaries, start=1):
        print(f"Цикл {idx}: processed={summary.processed}, counts={summary.counts}, stopped={summary.stopped_reason}")
    return 0


def _cmd_check_profile(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    ref_now = parse_iso_dt(args.now) if args.now else None
    scheduler = ResumeFreshnessScheduler()
    auditor = UnifiedProfileAuditor(scheduler)
    findings = auditor.audit(profile, now=ref_now)

    print(f"=== Аудит Единого профиля: {profile.full_name} ({profile.candidate_id}) ===")
    print(f"Госуслуги: {'подтверждено' if profile.gosuslugi_verified else 'нет'}")
    print("\nСвежесть и расписание поднятий (4 ч / окно 42 дня):")
    for slot in profile.resume_slots:
        age = scheduler.age_days(slot, now=ref_now)
        nxt = scheduler.next_bump_time(slot, now=ref_now).isoformat()
        vis = "всем работодателям" if slot.visible_to_all else "ограничена"
        print(f"- {slot.resume_id} ({slot.title}): возраст={age:.1f} дн., видимость={vis}, след. поднятие={nxt}")

    print(f"\nНайдено замечаний: {len(findings)}")
    for f in findings:
        print(f"- [{f.severity.upper()}] {f.code} ({f.target_id}): {f.message}\n  Совет: {f.recommendation}")
    return 0


def _cmd_eval_sandbox(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    dataset_path = Path(args.dataset)
    if args.holdout and args.dataset == "data/fixtures/sandbox_dataset.json":
        dataset_path = Path("data/fixtures/holdout_multidomain.json")
    raw_bytes = dataset_path.read_bytes()
    is_default_holdout = bool(
        args.holdout
        and (
            args.dataset == "data/fixtures/sandbox_dataset.json"
            or dataset_path.as_posix().endswith("data/fixtures/holdout_multidomain.json")
        )
    )
    if args.holdout:
        dataset_sha256 = verify_holdout_bytes(
            raw_bytes,
            expected_sha256=HOLDOUT_DATASET_SHA256 if is_default_holdout else None,
        )
        dataset_jcs_sha256 = compute_holdout_jcs_sha256(raw_bytes)
        if is_default_holdout and dataset_jcs_sha256 != HOLDOUT_DATASET_JCS_SHA256:
            raise ValueError(
                f"HOLDOUT_JCS_SHA256_MISMATCH: expected={HOLDOUT_DATASET_JCS_SHA256}, actual={dataset_jcs_sha256}"
            )
    else:
        dataset_sha256 = hashlib.sha256(raw_bytes.replace(b"\r\n", b"\n")).hexdigest()
        dataset_jcs_sha256 = ""
    raw_dataset = json.loads(raw_bytes.decode("utf-8"))
    items = [
        SandboxItem(
            vacancy=vacancy_from_dict(row["vacancy"]),
            ground_truth_outcome=row["ground_truth_outcome"],
            domain=str(row.get("domain", "")),
            mixed_domain_flag=bool(row.get("mixed_domain_flag", False)),
        )
        for row in raw_dataset
    ]
    ref_now = parse_iso_dt(args.now) if args.now else None
    explicit_min = getattr(args, "min_criteria_for_reorder", None)
    use_selective = bool(getattr(args, "selective", False))

    baseline_cfg = SandboxConfig(
        name="baseline_tier1_only",
        policy=ApplicationPolicy(min_salary_rub=0, min_tier1_score=0.10),
        use_tier1_gate=False,
        use_mirror_judge=False,
    )
    tuned_cfg = SandboxConfig(
        name="selective_cascade" if use_selective else "tuned_cascade_judge",
        policy=ApplicationPolicy(min_salary_rub=160000, min_tier1_score=0.35),
        use_tier1_gate=True,
        use_mirror_judge=True,
        tier1_blend_weight=HOLDOUT_PREREGISTERED_CONFIG.tier1_blend_weight if use_selective else 0.0,
        min_criteria_for_reorder=(
            int(explicit_min)
            if explicit_min is not None
            else (HOLDOUT_PREREGISTERED_CONFIG.min_criteria_for_reorder if use_selective else 0)
        ),
        selective_reorder=use_selective,
        t_dom=HOLDOUT_PREREGISTERED_CONFIG.t_dom,
        dominant_share_threshold=HOLDOUT_PREREGISTERED_CONFIG.dominant_share_threshold,
        min_active_domains_for_mixed=HOLDOUT_PREREGISTERED_CONFIG.min_active_domains_for_mixed,
    )

    evaluator = SandboxEvaluator(llm_factory=LocalHeuristicLLMProvider)
    if args.holdout:
        reference_time = ref_now or utc_now()
        filtered_cfg = SandboxConfig(
            name="filtered_tier1",
            policy=ApplicationPolicy(min_salary_rub=160000, min_tier1_score=0.35),
            use_tier1_gate=True,
            use_mirror_judge=False,
            reorder_by_requirements=False,
        )
        unguarded_cfg = SandboxConfig(
            name="tuned_cascade_judge",
            policy=ApplicationPolicy(min_salary_rub=160000, min_tier1_score=0.35),
            use_tier1_gate=True,
            use_mirror_judge=True,
            reorder_by_requirements=True,
            min_criteria_for_reorder=0,
        )
        selective_cfg = HOLDOUT_PREREGISTERED_CONFIG
        domain_counts: dict[str, int] = {}
        for item in items:
            key = item.domain.strip().lower() or "unspecified"
            domain_counts[key] = domain_counts.get(key, 0) + 1
        results = {
            cfg.name: evaluator.evaluate_config(cfg, items, profile, k=args.k, now=reference_time)
            for cfg in (baseline_cfg, filtered_cfg, unguarded_cfg, selective_cfg)
        }

        def holdout_row(m: SandboxMetrics) -> dict[str, object]:
            return {
                "ranked": m.ranked_count,
                "ndcg_at_k": m.ndcg_at_k,
                "tie_averaged_ndcg": m.tie_averaged_ndcg,
                "precision_at_k": m.precision_at_k,
                "recall_at_k": m.recall_at_k,
                "llm_calls": m.llm_calls,
                "abstained_count": m.abstained_count,
                "abstention_ratio": m.abstention_ratio,
                "batch_mixed_domain": m.batch_mixed_domain,
            }

        sel = results[selective_cfg.name]
        filt = results[filtered_cfg.name]
        ung = results[unguarded_cfg.name]
        gain_diffs = [s - f for s, f in zip(sel.per_item_gains, filt.per_item_gains, strict=True)]
        tost = compute_tost_equivalence(gain_diffs, margin=0.02, alpha=0.05)
        filt_mean = sum(filt.per_item_gains) / max(1, len(filt.per_item_gains))
        filt_var = sum((g - filt_mean) ** 2 for g in filt.per_item_gains) / max(1, len(filt.per_item_gains) - 1)
        filt_sd = max(1e-6, filt_var**0.5)
        power_res = compute_paired_power_sample_size(filt_sd, 0.10, alpha=0.05, power=0.80)
        delta_filt = round(sel.tie_averaged_ndcg - filt.tie_averaged_ndcg, 4)
        delta_ung = round(sel.tie_averaged_ndcg - ung.tie_averaged_ndcg, 4)
        non_inf = sel.tie_averaged_ndcg >= filt.tie_averaged_ndcg
        beats_ung = sel.tie_averaged_ndcg > ung.tie_averaged_ndcg
        if non_inf and beats_ung:
            verdict = "PASS_NON_INFERIOR_AND_BEATS_UNGUARDED"
        elif non_inf:
            verdict = "PASS_NON_INFERIOR_TIE_WITH_UNGUARDED"
        else:
            verdict = "FAIL_BELOW_FILTERED_TIER1"

        print(
            json.dumps(
                {
                    "mode": "holdout_single_run",
                    "dataset": dataset_path.as_posix(),
                    "dataset_sha256": dataset_sha256,
                    "dataset_jcs_sha256": dataset_jcs_sha256,
                    "sha256_pinned_verified": is_default_holdout,
                    "n": len(items),
                    "k": args.k,
                    "as_of": reference_time.isoformat(),
                    "domain_counts": dict(sorted(domain_counts.items())),
                    "preregistered_params": dict(HOLDOUT_PREREGISTERED_PARAMS),
                    "metrics": {name: holdout_row(m) for name, m in results.items()},
                    "tost_equivalence": dataclasses.asdict(tost),
                    "power_analysis": dataclasses.asdict(power_res),
                    "hypothesis_check": {
                        "non_inferior_to_filtered_tier1": non_inf,
                        "beats_unguarded_tuned": beats_ung,
                        "delta_vs_filtered_tier1": delta_filt,
                        "delta_vs_tuned": delta_ung,
                        "verdict": verdict,
                    },
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.sweep_criteria:
        # The final row keeps all filters and ranks solely by Tier 1.
        reference_time = ref_now or utc_now()
        baseline = evaluator.evaluate_config(baseline_cfg, items, profile, k=args.k, now=reference_time)
        rows = evaluator.sweep_criteria(tuned_cfg, items, profile, k=args.k, now=reference_time)

        def metrics(m: SandboxMetrics) -> dict[str, float]:
            return {"ranked": m.ranked_count, "ndcg": m.ndcg_at_k, "tie_averaged_ndcg": m.tie_averaged_ndcg,
                    "precision": m.precision_at_k, "recall": m.recall_at_k}

        print(json.dumps({
            "k": args.k, "items": len(items), "as_of": reference_time.isoformat(),
            "baseline": metrics(baseline), "filtered_tier1": metrics(rows[-1].metrics),
            "assessments": rows[0].metrics.llm_calls,
            "thresholds": [{"min_criteria": r.min_criteria, "eligible": r.eligible, **metrics(r.metrics)} for r in rows],
        }, ensure_ascii=False, indent=2))
        return 0
    cmp = evaluator.compare(baseline_cfg, tuned_cfg, items, profile, k=args.k, now=ref_now)

    print(f"=== Оффлайн-песочница hh-agent (K={args.k}, вакансий={len(items)}) ===")
    print(
        f"{'Конфигурация':<24} | {'nDCG@K':<6} | {'Q@K':<6} | {'P@K':<6} | {'R@K':<6} | {'Разборов':<8} | {'Без разбора':<12}"
    )
    for m in (cmp.baseline, cmp.tuned):
        print(
            f"{m.config_name:<24} | {m.ndcg_at_k:<6.3f} | {m.q_at_k:<6.3f} | {m.precision_at_k:<6.3f} | "
            f"{m.recall_at_k:<6.3f} | {m.llm_calls:<8} | {m.token_savings_ratio * 100:<7.1f}%"
        )
    print(
        f"\nДельта (tuned - baseline): dnDCG={cmp.delta_ndcg_at_k:+.3f}, dQ={cmp.delta_q_at_k:+.3f}, "
        f"dP={cmp.delta_precision_at_k:+.3f}, dR={cmp.delta_recall_at_k:+.3f}, "
        f"изменение доли без разбора={cmp.delta_token_savings * 100:+.1f} п.п."
    )
    print(
        f"Разность вкладов вакансий, 95% Bootstrap CI={cmp.gain_ci95}, "
        f"paired sign-flip p={cmp.sign_flip_p_value:.4f}, promotion_approved={cmp.promotion_approved}"
    )
    if use_selective:
        print(
            f"Селективный каскад: отказов от пересортировки={cmp.tuned.abstained_count}/{cmp.tuned.ranked_count} "
            f"({cmp.tuned.abstention_ratio * 100:.1f}%), batch_mixed_domain={cmp.tuned.batch_mixed_domain}"
        )
    if args.explain:
        print("\nЭтап                       | В выдаче | nDCG@K | Среднее при равных баллах")

        def measure(config: SandboxConfig) -> SandboxMetrics:
            return evaluator.evaluate_config(config, items, profile, k=args.k, now=ref_now)

        stages = [
            ("Базовый", cmp.baseline),
            ("+ порог зарплаты", measure(dataclasses.replace(tuned_cfg, use_tier1_gate=False, use_mirror_judge=False))),
            ("+ порог сходства", measure(dataclasses.replace(tuned_cfg, use_mirror_judge=False))),
            ("+ обязательные условия", measure(dataclasses.replace(tuned_cfg, reorder_by_requirements=False))),
            ("+ оценка требований", cmp.tuned),
            ("+ порог очереди", measure(dataclasses.replace(tuned_cfg, apply_queue_threshold=True))),
            ("Гибрид T1+судья (0.5/0.5)", measure(dataclasses.replace(tuned_cfg, tier1_blend_weight=0.5))),
            (
                "Порог >=5 крит. + гибрид",
                measure(dataclasses.replace(tuned_cfg, tier1_blend_weight=0.5, min_criteria_for_reorder=5)),
            ),
        ]
        for name, result in stages:
            print(f"{name:<26} | {result.ranked_count:>8} | {result.ndcg_at_k:>6.3f} | {result.tie_averaged_ndcg:.3f}")
    return 0


def _cmd_chat_draft(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    question = ChatQuestion(vacancy_id=args.vacancy_id, text=args.question)
    verifier = ClaimVerifier()
    guard = OutputLeakGuard()
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            copilot = EmployerChatCoPilot(
                LocalHeuristicLLMProvider(),
                clarification_repo=repo,
                claim_verifier=verifier,
                leak_guard=guard,
            )
            reply = copilot.draft_reply(question, profile)
    else:
        copilot = EmployerChatCoPilot(
            LocalHeuristicLLMProvider(),
            claim_verifier=verifier,
            leak_guard=guard,
        )
        reply = copilot.draft_reply(question, profile)
    print(json.dumps(
        {
            "needs_human_escalation": reply.needs_human_escalation,
            "escalation_reason": reply.escalation_reason,
            "sla_minutes": reply.sla_minutes,
            "cited_fact_ids": reply.cited_fact_ids,
            "reply_text": reply.reply_text,
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0


def _cmd_history(args: argparse.Namespace) -> int:
    if not Path(args.db).is_file():
        print("Не найдена база. Проверьте путь --db.", file=sys.stderr)
        return 1
    with SQLiteStateRepository(args.db) as repo:
        if repo.get_application(args.vacancy_id) is None:
            print("Карточка не найдена.", file=sys.stderr)
            return 1
        print(json.dumps(repo.vacancy_history(args.vacancy_id), ensure_ascii=False, indent=2))
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        print(json.dumps(repo.get_funnel_stats(), ensure_ascii=False, indent=2))
    return 0


def _cmd_review_draft(args: argparse.Namespace) -> int:
    if not Path(args.db).is_file():
        raise ValueError("База откликов не найдена.")
    profile = load_candidate_profile(args.profile) if args.profile else None
    with SQLiteStateRepository(args.db) as repo:
        record = repo.get_application(args.vacancy_id)
        if record is None:
            raise ValueError("Отклик не найден.")
        review = review_draft(record, profile)
        print(json.dumps({
            "vacancy_id": record.vacancy_id,
            "resume_id": record.resume_id,
            "state": record.state.value,
            "cover_letter": record.cover_letter,
            "approval_revision": approval_revision(record) if record.state is ApplicationState.APPROVED else None,
            **review,
        }, ensure_ascii=False, indent=2))
    return 0 if review["status"] == "ready" else 1


def _cmd_approve(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(policy, repo, args.review_dir)
        profile = load_candidate_profile(args.profile) if args.profile else None
        record = pipeline.approve_draft(args.vacancy_id, profile=profile, expected_revision=args.revision)
        print(f"Черновик {record.vacancy_id} одобрен ({record.state.value}). После отправки на hh.ru выполните confirm-sent.")
    return 0


def _cmd_revoke(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(load_policy(args.policy), repo, args.review_dir)
        record = pipeline.revoke_approval(args.vacancy_id, expected_revision=args.approval_revision)
        print(f"Одобрение отозвано. Черновик {record.vacancy_id} снова на проверке.")
    return 0


def _cmd_confirm_sent(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(policy, repo, args.review_dir)
        record = pipeline.confirm_submitted(args.vacancy_id, expected_revision=args.approval_revision)
        print(
            f"Отправка {record.vacancy_id} подтверждена: {record.state.value} "
            f"(submitted_at={record.submitted_at.isoformat() if record.submitted_at else None})"
        )
    return 0


def _cmd_recheck(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(load_policy(args.policy), repo, args.review_dir, llm_mode="heuristic")
        item = pipeline.recheck(args.vacancy_id, profile, requirement=args.requirement)
        print(f"{item.vacancy_id} · {item.state.value} · {item.reason}")
    return 0


def _cmd_redraft(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    profile = load_candidate_profile(args.profile)
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(policy, repo, args.review_dir)
        targets = (
            [
                r.vacancy_id
                for r in repo.list_applications()
                if r.state is ApplicationState.AWAITING_APPROVAL
            ]
            if args.all
            else [args.vacancy_id]
        )
        if not targets:
            print("Нет откликов в состоянии AWAITING_APPROVAL.")
            return 0
        for vid in targets:
            vac = repo.get_vacancy(vid)
            if vac is None:
                print(f"Вакансия не найдена в БД: {vid}", file=sys.stderr)
                return 1
            rec = pipeline.redraft_awaiting(vac, profile, reselect_slot=args.reselect_slot)
            print(f"Черновик обновлён: {rec.vacancy_id} ({rec.state.value}, chars={len(rec.cover_letter or '')})")
    return 0


def _cmd_mcp_tools(args: argparse.Namespace) -> int:
    registry = MCPToolRegistry(tool_profile=args.tool_profile)
    print(json.dumps(registry.list_tools(), ensure_ascii=False, indent=2))
    return 0


def _cmd_verify_audit(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        ok, count_or_id, reason = repo.verify_audit_chain()
    if ok:
        print(f"AUDIT CHAIN OK: проверено событий = {count_or_id}")
        return 0
    print(f"AUDIT CHAIN TAMPERED: id={count_or_id}, reason={reason}", file=sys.stderr)
    return 2


def _cmd_purge(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        result = repo.purge_expired_data(retention_days=args.retention_days)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_export_csv(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        count = repo.export_funnel_csv(args.out)
    print(f"Экспортировано строк (CSV-safe): {count} -> {Path(args.out).resolve()}")
    return 0


def _cmd_mcp_serve(args: argparse.Namespace) -> int:
    from .mcp_server import build_registry_from_env

    registry = build_registry_from_env(
        tool_profile=args.tool_profile,
        policy_path=args.policy,
        profile_path=args.profile,
        db_path=args.db,
    )
    if args.transport == "stdio":
        registry.serve_stdio_binary()
        return 0

    from .mcp_http import serve_mcp_http

    token = os.environ.get(args.auth_token_env) or None
    serve_mcp_http(
        registry,
        host=args.host,
        port=args.port,
        auth_token=token,
        allowed_origins=tuple(args.allowed_origin),
        allowed_hosts=tuple(args.allowed_host),
    )
    return 0


def _cmd_mcp_config(args: argparse.Namespace) -> int:
    policy_abs = str(Path(args.policy).resolve())
    profile_abs = str(Path(args.profile).resolve())
    db_abs = str(Path(args.db).resolve())
    http_url = f"http://{args.host}:{args.port}/mcp"

    if args.client == "codex":
        rendered = (
            "[mcp_servers.hh-agent]\n"
            'command = "hh-agent-mcp"\n'
            'args = ["--transport", "stdio"]\n'
            f'env = {{ HH_AGENT_POLICY = "{policy_abs}", HH_AGENT_PROFILE = "{profile_abs}", HH_AGENT_DB = "{db_abs}" }}\n'
        ).replace("\\", "/")
    elif args.client == "codex-live":
        env_abs = str(Path(args.env_file).resolve()).replace("\\", "/") if args.env_file else ""
        bridge_args = ["mcp-bridge", "--url", http_url]
        if env_abs:
            bridge_args.extend(["--env-file", env_abs])
        args_toml = ", ".join(json.dumps(a) for a in bridge_args)
        rendered = (
            "[mcp_servers.hh-agent]\n"
            'command = "hh-agent"\n'
            f"args = [{args_toml}]\n"
            'env = { PYTHONUTF8 = "1" }\n'
        )
    elif args.client == "http":
        payload: dict[str, object] = {
            "mcpServers": {
                "hh-agent": {
                    "type": "http",
                    "url": http_url,
                    "headers": {
                        "Authorization": f"Bearer ${{{args.auth_token_env}}}",
                    },
                }
            }
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    elif args.client == "vscode":
        payload = {
            "servers": {
                "hh-agent": {
                    "type": "stdio",
                    "command": "hh-agent-mcp",
                    "args": ["--transport", "stdio"],
                    "env": {
                        "HH_AGENT_POLICY": policy_abs,
                        "HH_AGENT_PROFILE": profile_abs,
                        "HH_AGENT_DB": db_abs,
                    },
                }
            }
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    elif args.client == "antigravity-live":
        env_abs = str((Path(args.env_file)).resolve()) if args.env_file else ""
        bridge_env: dict[str, str] = {
            "HH_AGENT_MCP_URL": http_url,
            "PYTHONUTF8": "1",
        }
        if env_abs:
            bridge_env["HH_AGENT_ENV_FILE"] = env_abs
        payload = {
            "mcpServers": {
                "hh-agent": {
                    "command": "hh-agent",
                    "args": ["mcp-bridge"],
                    "env": bridge_env,
                }
            }
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    elif args.client == "antigravity":
        payload = {
            "mcpServers": {
                "hh-agent": {
                    "command": "hh-agent-mcp",
                    "args": ["--transport", "stdio"],
                    "env": {
                        "HH_AGENT_POLICY": policy_abs,
                        "HH_AGENT_PROFILE": profile_abs,
                        "HH_AGENT_DB": db_abs,
                    },
                }
            }
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    else:
        # claude-desktop / cursor
        payload = {
            "mcpServers": {
                "hh-agent": {
                    "command": "hh-agent-mcp",
                    "args": ["--transport", "stdio"],
                    "env": {
                        "HH_AGENT_POLICY": policy_abs,
                        "HH_AGENT_PROFILE": profile_abs,
                        "HH_AGENT_DB": db_abs,
                    },
                }
            }
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
    sys.stdout.write(rendered)
    return 0


def _cmd_mcp_bridge(args: argparse.Namespace) -> int:
    from .mcp_bridge import serve_stdio_bridge

    env_path = Path(args.env_file) if args.env_file else None
    return serve_stdio_bridge(
        mcp_url=args.url,
        env_file=env_path,
        token_env=args.auth_token_env,
        prefer_env=bool(getattr(args, "prefer_env", False)),
    )


def _cmd_osint(args: argparse.Namespace) -> int:
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    target = next(
        (v for v in vacancies if v.employer_id == args.employer_id and (not args.vacancy_id or v.vacancy_id == args.vacancy_id)),
        None,
    )
    if target is None:
        print(f"Вакансия для работодателя {args.employer_id} не найдена", file=sys.stderr)
        return 1
    dossier = EmployerOSINTEngine().analyze(target, vacancies, inn=args.inn, now=ref_now)
    print(json.dumps(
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
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0


def _cmd_rank_rrf(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    ranked = ReciprocalRankFusionRanker().rank(vacancies, profile, now=ref_now)
    print("=== Приоритизация BM25 + 4-сигнальный RRF (k=60) ===")
    print(f"{'#':<3} | {'ID':<12} | {'RRF':<8} | {'BM25':<6} | {'T1':<5} | {'Ранги (B/S/F/C)':<18} | Заголовок")
    for idx, r in enumerate(ranked, start=1):
        rk = f"{r.ranks['bm25']}/{r.ranks['skill_role']}/{r.ranks['first_wave']}/{r.ranks['comp_health']}"
        print(f"{idx:<3} | {r.vacancy_id:<12} | {r.rrf_score:<8.5f} | {r.bm25_score:<6.2f} | {r.tier1_score:<5.2f} | {rk:<18} | {r.title}")
    return 0


def _cmd_agent_card(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy) if args.policy and Path(args.policy).exists() else ApplicationPolicy()
    profile = load_candidate_profile(args.profile)
    seed = None
    if args.signing_seed_file:
        with Path(args.signing_seed_file).open("rb") as stream:
            seed = stream.read(33)
        if len(seed) != 32:
            raise ValueError("Expected exactly 32 binary bytes for the Agent Card signing seed")
    payload = {
        "agentCard": build_a2a_agent_card(profile, policy, signing_seed=seed),
        "verifiableCredentials": redact_public_fields(build_vc_claim_bundle(profile), profile),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_bandit_status(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    with SQLiteStateRepository(args.db) as repo:
        arms = repo.bandit_get_arms()
        if not arms:
            for slot in profile.resume_slots:
                for style in DEFAULT_LETTER_STYLES:
                    arm_id = ThompsonSamplingRouter.make_arm_id(slot.resume_id, style)
                    arm = BanditArmStats(arm_id, slot.resume_id, style, 1.0, 1.0, 0.5, 0)
                    repo.bandit_upsert_arm(arm)
            arms = repo.bandit_get_arms()
    print(f"=== Thompson Sampling Arms ({len(arms)}) ===")
    for arm in arms:
        print(f"- {arm.arm_id:<42} | Beta({arm.alpha:.2f}, {arm.beta:.2f}) | mean={arm.posterior_mean:.3f} | pulls={arm.pulls}")
    return 0


def _cmd_search_lab(args: argparse.Namespace) -> int:
    result = compare_search(
        FixtureVacancySource(args.vacancies).fetch_vacancies(),
        load_candidate_profile(args.profile),
        load_policy(args.policy),
        k=args.k, budget=args.budget, now=parse_iso_dt(args.now),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_plan_day(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    regime = SearchRegime(args.regime)
    plan = PrecisionPortfolioPlanner().build_daily_plan(
        vacancies,
        profile,
        regime=regime,
        active_interviews_week=args.active_interviews,
        active_pending_reviews=args.pending_reviews,
        now=ref_now,
    )
    print(f"=== План портфеля на день (regime={plan.regime.value}, cap={plan.effective_daily_cap}) ===")
    print(f"Остановлен: {plan.stopped_reason or 'нет (пул обработан)'}")
    print(f"Распределение по тирам: {json.dumps(plan.allocated_by_tier, ensure_ascii=False)}")
    print(
        f"Ожидаемые приглашения/день: {plan.expected_daily_invites:.3f} | "
        f"Оценка времени ревью: {plan.estimated_human_minutes:.1f} мин"
    )
    for idx, item in enumerate(plan.selected, start=1):
        print(
            f"{idx:<2}. [{item.vacancy_id}] {item.tier.value:<16} | EV={item.marginal_ev:<6.4f} | "
            f"T1={item.tier1_score:<5.2f} | P(inv)={item.expected_invite_prob:<6.4f} | {item.title}"
        )
    if plan.skipped_reasons:
        print("\nПропущенные вакансии:")
        for vid, reason in plan.skipped_reasons.items():
            print(f"  - {vid}: {reason}")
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
            f"{r.strategy_name:<20} | {r.daily_volume:<4} | {r.total_applications:<5} | "
            f"{r.expected_invites_raw:<6.1f} | {r.expected_invites_attended:<6.1f} | "
            f"{r.avg_invite_rate * 100:<4.1f}% | {r.expected_quality_offers:<6.3f} | "
            f"{r.survival_probability * 100:<5.1f}% | {r.burned_employers:<5.1f} | "
            f"{r.human_hours_total:<5.1f} | {r.net_career_utility:<7.2f}"
        )
    return 0


def _cmd_diagnose_funnel(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        stats = repo.get_funnel_stats()
    by_state = stats.get("by_state", {})
    recs = FunnelDiagnosticsEngine().diagnose(by_state, avg_chat_sla_min=args.chat_sla_min)
    print(f"=== Диагностика воронки ({args.db}) ===")
    print(f"Состояния: {json.dumps(by_state, ensure_ascii=False)}")
    if not recs:
        print("Отклонений не выявлено: воронка в пределах нормы.")
        return 0
    for rec in recs:
        stop_flag = " [PAUSE_SENDING]" if rec.pause_sending else ""
        print(
            f"- [{rec.severity.upper()}]{stop_flag} {rec.code} "
            f"({rec.metric_name}={rec.metric_value}): {rec.message}\n  Действие: {rec.action}"
        )
    return 0


def _cmd_audit_merkle(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        root_hex, count = repo.get_audit_merkle_root()
        out: dict[str, object] = {
            "db": args.db,
            "tree_size": count,
            "merkle_root_sha256": root_hex,
        }
        if args.event_id is not None:
            out["inclusion_proof"] = repo.get_event_inclusion_proof(args.event_id)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _cmd_recourse(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    target = next((v for v in vacancies if v.vacancy_id == args.vacancy_id), None)
    if target is None:
        print(f"Вакансия {args.vacancy_id} не найдена", file=sys.stderr)
        return 1
    res = ActionableRecourseEngine().find_recourse(
        target,
        profile,
        target_score=args.target_score,
        now=ref_now,
    )
    print(json.dumps(
        {
            "vacancy_id": res.vacancy_id,
            "initial_score": res.initial_score,
            "target_score": res.target_score,
            "feasible": res.feasible,
            "min_cost": res.min_cost,
            "projected_score": res.projected_score,
            "actions": res.actions,
            "immutable_blockers": res.immutable_blockers,
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0


def _cmd_notary_check(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    report = verify_application_package(vacancies, policy, now=ref_now)
    print(json.dumps(
        {
            "outcome": report.outcome.value,
            "passed": report.passed,
            "checked_items": report.checked_items,
            "advisory_ignored_for_verdict": report.advisory_ignored_for_verdict,
            "violations": [
                {
                    "code": v.code,
                    "severity": v.severity,
                    "target_id": v.target_id,
                    "message": v.message,
                    "suggested_relaxation": v.suggested_relaxation,
                    "advisory": v.advisory,
                }
                for v in report.violations
            ],
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0 if report.passed else 2


def _cmd_export_sarif(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    findings = UnifiedProfileAuditor().audit(profile)
    diagnostics = []
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            by_state = repo.get_funnel_stats().get("by_state", {})
        diagnostics = FunnelDiagnosticsEngine().diagnose(by_state)
    sarif_text = render_sarif_json(profile_findings=findings, diagnostics=diagnostics, tool_version=__version__)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(sarif_text, encoding="utf-8")
    print(f"SARIF 2.1.0 экспортирован: {out_path.resolve()} (findings={len(findings)}, diagnostics={len(diagnostics)})")
    return 0


def _cmd_attest_bundle(args: argparse.Namespace) -> int:
    bundle_dir = Path(args.dir)
    if not bundle_dir.is_dir():
        print(f"Каталог не найден: {bundle_dir}", file=sys.stderr)
        return 1
    files = sorted(p.name for p in bundle_dir.iterdir() if p.is_file())
    if not files:
        print(f"В каталоге {bundle_dir} нет файлов для аттестации", file=sys.stderr)
        return 1
    merkle_hex = None
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            merkle_hex, _ = repo.get_audit_merkle_root()
    stmt = build_in_toto_statement(
        bundle_dir=bundle_dir,
        subject_files=files,
        run_id=args.run_id,
        code_version=__version__,
        merkle_root_hex=merkle_hex,
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(stmt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"in-toto Statement v1 сохранён: {out_path.resolve()} (subjects={len(files)})")
    return 0


def _cmd_clarify(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        cid = repo.add_clarification(args.question, args.answer)
    print(json.dumps({"clarification_id": cid, "question_pattern": args.question, "active": True}, ensure_ascii=False))
    return 0


def _cmd_verify_consistency(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        chain_ok, chain_cnt_or_id, chain_reason = repo.verify_audit_chain()
        cons_ok, mismatches = repo.verify_state_event_consistency()
        merkle_hex, tree_size = repo.get_audit_merkle_root()
    overall_ok = chain_ok and cons_ok
    print(json.dumps(
        {
            "db": args.db,
            "ok": overall_ok,
            "audit_chain_ok": chain_ok,
            "audit_chain_detail": chain_cnt_or_id if chain_ok else f"id={chain_cnt_or_id}:{chain_reason}",
            "state_event_consistency_ok": cons_ok,
            "mismatches": mismatches,
            "merkle_root_sha256": merkle_hex,
            "merkle_tree_size": tree_size,
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0 if overall_ok else 2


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
            chain_ok, chain_cnt, _ = repo.verify_audit_chain()
            cons_ok, mismatches = repo.verify_state_event_consistency()
            merkle_hex, tree_size = repo.get_audit_merkle_root()
        db_check = {
            "checked": True,
            "audit_chain_ok": chain_ok,
            "events": chain_cnt if chain_ok else None,
            "state_event_consistency_ok": cons_ok,
            "mismatches": mismatches,
            "merkle_root_sha256": merkle_hex,
            "merkle_tree_size": tree_size,
        }
    print(json.dumps(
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
        ensure_ascii=False,
        indent=2,
    ))
    return 0 if (mono.certified and db_check.get("state_event_consistency_ok", True)) else 2


def _cmd_adapt_resume(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    target = next((v for v in vacancies if v.vacancy_id == args.vacancy_id), None)
    if target is None:
        print(f"Вакансия {args.vacancy_id} не найдена", file=sys.stderr)
        return 1
    scope_list = args.contact_scope.split(",") if args.contact_scope is not None else None
    pkg = ZeroFabricationResumeAdapter().adapt(target, profile, now=ref_now, contact_channels=scope_list)
    gap_diff = compute_keyword_gap_diff(target, profile, now=ref_now)
    if args.out_html:
        out = Path(args.out_html)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(pkg.single_column_html, encoding="utf-8")
    if args.out_tex:
        out_tex = Path(args.out_tex)
        out_tex.parent.mkdir(parents=True, exist_ok=True)
        out_tex.write_text(
            export_adapted_resume_latex(pkg, profile, contact_channels=scope_list),
            encoding="utf-8",
        )
    if args.out_json_resume:
        out_jr = Path(args.out_json_resume)
        out_jr.parent.mkdir(parents=True, exist_ok=True)
        out_jr.write_text(
            json.dumps(
                export_adapted_resume_json_resume(pkg, profile, contact_channels=scope_list),
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    if args.out_docx:
        out_docx = Path(args.out_docx)
        out_docx.parent.mkdir(parents=True, exist_ok=True)
        out_docx.write_bytes(export_adapted_resume_docx(pkg, profile, contact_channels=scope_list))
    print(json.dumps(
        {
            "vacancy_id": pkg.vacancy_id,
            "base_resume_id": pkg.base_resume_id,
            "evidence": [
                {key: b[key] for key in ("fact_id", "matched_skills", "verification_status")}
                for b in pkg.tailored_bullets
            ],
            "target_title": pkg.target_title,
            "truth_grounded": pkg.truth_grounded,
            "ungrounded_rejected": list(pkg.ungrounded_rejected),
            "prioritized_skills": list(pkg.prioritized_skills),
            "keyword_gap_diff": gap_diff,
            "ats_score": {
                "total_score_10": pkg.ats_score.total_score_10,
                "keyword_coverage_10": pkg.ats_score.keyword_coverage_10,
                "metrics_xyz_10": pkg.ats_score.metrics_xyz_10,
                "action_verbs_10": pkg.ats_score.action_verbs_10,
                "ats_structure_10": pkg.ats_score.ats_structure_10,
                "human_naturalness_10": pkg.ats_score.human_naturalness_10,
                "matched_keywords": list(pkg.ats_score.matched_keywords),
                "missing_keywords": list(pkg.ats_score.missing_keywords),
                "warnings": list(pkg.ats_score.warnings),
            },
            "out_html": str(Path(args.out_html).resolve()) if args.out_html else None,
            "out_tex": str(Path(args.out_tex).resolve()) if args.out_tex else None,
            "out_json_resume": str(Path(args.out_json_resume).resolve()) if args.out_json_resume else None,
            "out_docx": str(Path(args.out_docx).resolve()) if args.out_docx else None,
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0


def _cmd_profile_snapshots(args: argparse.Namespace) -> int:
    print(json.dumps({"snapshots": list_profile_snapshots(args.profile)}, ensure_ascii=False, indent=2))
    return 0


def _cmd_rollback_profile(args: argparse.Namespace) -> int:
    result = rollback_profile_snapshot(args.profile, args.snapshot_id)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_backup(args: argparse.Namespace) -> int:
    if args.profile is not None and not Path(args.profile).is_file():
        raise FileNotFoundError("Указанный профиль для резервной копии не найден")
    result = export_workspace_backup(args.db, args.out, profile_path=args.profile or LOCAL_PROFILE_PATH)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_verify_backup(args: argparse.Namespace) -> int:
    print(json.dumps(verify_workspace_backup(args.file), indent=2))
    return 0


def _cmd_restore(args: argparse.Namespace) -> int:
    result = restore_workspace_backup(args.file, args.db, profile_path=args.profile)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_export_bundle(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    scope_list = args.contact_scope.split(",") if args.contact_scope is not None else None
    with SQLiteStateRepository(args.db) as repo:
        vac = repo.get_vacancy(args.vacancy_id)
        rec = repo.get_application(args.vacancy_id)
    if vac is None or rec is None:
        print(f"Карточка отклика {args.vacancy_id} не найдена в {args.db}", file=sys.stderr)
        return 1
    zip_bytes, manifest = build_application_submission_bundle(
        rec, vac, profile, contact_channels=scope_list,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(zip_bytes)
    print(json.dumps({"out_zip": str(out.resolve()), "manifest": manifest}, ensure_ascii=False, indent=2))
    return 0


def _cmd_readiness(args: argparse.Namespace) -> int:
    """Единая Go/No-Go проверка готовности локального контура к запуску (Zero-PII JSON)."""
    policy = load_policy(args.policy)
    settings = load_runtime_settings(args.policy)
    profile = load_candidate_profile(args.profile)
    findings = UnifiedProfileAuditor().audit(profile)
    blockers: list[str] = []
    if not profile.resume_slots:
        blockers.append("PROFILE_HAS_NO_SLOTS")
    if not policy.pause_on_test or not policy.pause_on_external_url:
        blockers.append("SAFETY_PAUSES_DISABLED")
    if policy.enable_real_apply and policy.auto_apply_enabled:
        blockers.append("DUAL_GUARD_AUTO_APPLY_ARMED")

    db_status: dict[str, object] = {"exists": False}
    if args.db and Path(args.db).is_file():
        with SQLiteStateRepository(args.db) as repo:
            chain_ok, chain_cnt, _ = repo.verify_audit_chain()
            cons_ok, mismatches = repo.verify_state_event_consistency()
            merkle_hex, tree_size = repo.get_audit_merkle_root()
        db_status = {
            "exists": True,
            "audit_chain_ok": chain_ok,
            "audit_events": chain_cnt if chain_ok else None,
            "state_event_consistency_ok": cons_ok,
            "mismatches": mismatches,
            "merkle_root_sha256": merkle_hex,
            "merkle_tree_size": tree_size,
        }
        if not chain_ok:
            blockers.append("AUDIT_CHAIN_CORRUPTED")
        if not cons_ok:
            blockers.append("STATE_EVENT_SPLIT_BRAIN")

    # Быстрая самопроверка инварианта нотариуса OFF == ON (даже при severity="error", advisory=True)
    probe = NotaryViolation(
        code="READINESS_ADVISORY",
        severity="error",
        target_id="self_check",
        message="advisory probe",
        suggested_relaxation="",
        advisory=True,
    )
    verdict_off = verify_application_package([], policy, advisory_notes=())
    verdict_on = verify_application_package([], policy, advisory_notes=(probe,))
    notary_ok = verdict_off.outcome == verdict_on.outcome and verdict_off.passed == verdict_on.passed
    if not notary_ok:
        blockers.append("NOTARY_OFF_EQUALS_ON_VIOLATED")

    payload = {
        "version": __version__,
        "ready": not blockers,
        "blockers": blockers,
        "policy": {
            "mode": policy.mode.value,
            "enable_real_apply": policy.enable_real_apply,
            "auto_apply_enabled": policy.auto_apply_enabled,
            "pause_on_test": policy.pause_on_test,
            "pause_on_external_url": policy.pause_on_external_url,
            "ru_cloud_only": policy.ru_cloud_only,
        },
        "profile": {
            "slots_count": len(profile.resume_slots),
            "facts_count": len(profile.evidence_facts),
            "snapshots_count": len(list_profile_snapshots(args.profile)),
            "audit_findings": len(findings),
            "audit_codes": [f.code for f in findings],
        },
        "llm_configured": settings.llm_explicitly_configured,
        "llm_model": settings.llm_model,
        "notary_off_equals_on": notary_ok,
        "db": db_status,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if not blockers else 1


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
    print(json.dumps(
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
        ensure_ascii=False,
        indent=2,
    ))
    return 0


def _cmd_parse_tg(args: argparse.Namespace) -> int:
    raw_text = Path(args.file).read_text(encoding="utf-8") if args.file else args.text
    parsed = TelegramVacancyParser().parse_raw_post(raw_text, channel=args.channel)
    rf = VacancyRedFlagDetector().analyze(parsed.vacancy)
    sal = parsed.vacancy.salary
    print(json.dumps(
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
        },
        ensure_ascii=False,
        indent=2,
    ))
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
        out.write_text(engine.render_kanban_html(board), encoding="utf-8")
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


def _cmd_hh_twin(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    target = next((v for v in vacancies if v.vacancy_id == args.vacancy_id), None)
    if target is None:
        print(f"Вакансия {args.vacancy_id} не найдена", file=sys.stderr)
        return 1
    slot = profile.get_slot(args.resume_id) if args.resume_id else None
    report = HH8ReaderDigitalTwin().evaluate(target, profile, slot=slot, now=ref_now)
    payload = dataclasses.asdict(report)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    result = bootstrap_workspace(Path.cwd(), force=args.force)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_import_resume(args: argparse.Namespace) -> int:
    source = Path(args.file)
    out = Path(args.out)
    if args.compare_with:
        first = import_resume_to_profile(args.compare_with, candidate_id=args.candidate_id)
        proposed = import_resume_to_profile(source, candidate_id=args.candidate_id)
        print(json.dumps(compare_profiles(first, proposed), ensure_ascii=False, indent=2))
        return 0
    if source.resolve() == out.resolve() or (out.exists() and source.samefile(out)):
        raise ValueError("Укажите отдельный файл для профиля. Исходное резюме должно сохраниться.")
    before = file_revision(out)
    original = file_revision(source)
    profile = import_resume_to_profile(source, candidate_id=args.candidate_id)
    if file_revision(source) != original:
        raise ValueError("Резюме изменилось во время чтения. Повторите сравнение.")
    inputs = json.dumps(
        [before, original, args.candidate_id, str(source.resolve()), source.suffix.lower(), str(out.resolve())],
        ensure_ascii=False,
    )
    revision = hashlib.sha256(inputs.encode("utf-8")).hexdigest()[:24]
    if args.preview:
        try:
            current = load_candidate_profile(out) if before is not None else None
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise ValueError("В --out уже есть файл другого формата. Укажите новый путь для профиля.") from exc
        if file_revision(out) != before:
            raise ValueError("Профиль изменился. Повторите сравнение.")
        preview = {"comparison": compare_profiles(current, profile), "revision": revision}
        print(json.dumps(preview, ensure_ascii=False, indent=2))
        return 0
    if (before is not None or args.confirm is not None) and args.confirm != revision:
        raise ValueError("Для замены профиля выполните --preview, затем укажите --confirm со значением revision.")
    save_profile_json(profile, out, expected_revision=before)
    print(
        json.dumps(
            {
                "saved_to": str(out.resolve()),
                "candidate_id": profile.candidate_id,
                "title": profile.resume_slots[0].title,
                "skills_count": len(profile.resume_slots[0].key_skills),
                "facts_count": len(profile.evidence_facts),
                "truth_grounded_source": True,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_merge_resumes(args: argparse.Namespace) -> int:
    out = Path(args.out)
    sources = [Path(p) for p in args.files]
    if not args.include_current and len(sources) < 2:
        raise ValueError("Передайте минимум два файла в --files либо добавьте --include-current.")
    for src in sources:
        if src.resolve() == out.resolve() or (out.exists() and src.samefile(out)):
            raise ValueError("Целевой файл --out не должен совпадать ни с одним из исходных резюме.")

    before = file_revision(out)
    current = load_candidate_profile(out) if before is not None else None
    source_revs = [file_revision(src) for src in sources]
    if any(r is None for r in source_revs):
        raise ValueError("Один из файлов резюме не найден.")

    imported = [import_resume_to_profile(src, candidate_id=args.candidate_id) for src in sources]
    if [file_revision(src) for src in sources] != source_revs or file_revision(out) != before:
        raise ValueError("Входные файлы изменились во время чтения. Повторите сравнение.")

    to_merge = ([current, *imported] if (args.include_current and current is not None) else imported)
    merge_res = merge_candidate_profiles(to_merge, candidate_id=args.candidate_id)
    inputs = json.dumps(
        [
            before,
            source_revs,
            bool(args.include_current),
            args.candidate_id,
            [str(s.resolve()) for s in sources],
            str(out.resolve()),
        ],
        ensure_ascii=False,
    )
    revision = hashlib.sha256(inputs.encode("utf-8")).hexdigest()[:24]
    if args.preview:
        payload = {
            "merge_summary": merge_res.summary_dict(),
            "comparison": compare_profiles(current, merge_res.merged_profile),
            "revision": revision,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if (before is not None or args.confirm is not None) and args.confirm != revision:
        raise ValueError("Для сохранения объединённого профиля выполните --preview, затем --confirm REVISION.")
    save_profile_json(merge_res.merged_profile, out, expected_revision=before)
    print(
        json.dumps(
            {
                "saved_to": str(out.resolve()),
                "merge_summary": merge_res.summary_dict(),
                "truth_grounded_source": True,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_coach_facts(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    target = None
    if args.vacancy_id:
        from hh_agent.infrastructure.loaders import load_vacancies

        vacs = load_vacancies(args.vacancies)
        target = next((v for v in vacs if v.vacancy_id == args.vacancy_id), None)
        if target is None:
            raise ValueError(f"Вакансия не найдена: {args.vacancy_id}")
    report = audit_fact_ledger_star_car(profile, target)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _cmd_verify_ats(args: argparse.Namespace) -> int:
    from hh_agent.infrastructure.loaders import load_vacancies

    profile = load_candidate_profile(args.profile)
    vacs = load_vacancies(args.vacancies)
    target = next((v for v in vacs if v.vacancy_id == args.vacancy_id), None)
    if target is None:
        raise ValueError(f"Вакансия не найдена: {args.vacancy_id}")
    ref_now = parse_iso_dt(args.now) if args.now else None
    channels = [c.strip() for c in args.contact_scope.split(",") if c.strip()] if args.contact_scope is not None else None
    pkg = ZeroFabricationResumeAdapter().adapt(
        target,
        profile,
        contact_channels=channels,
        now=ref_now,
    )
    audit = verify_ats_roundtrip(pkg, profile, contact_channels=channels)
    print(json.dumps(audit, ensure_ascii=False, indent=2))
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
    print(
        json.dumps(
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
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    from .web_dashboard import serve_web_dashboard

    policy = load_policy(args.policy)
    profile_path = Path(args.profile or LOCAL_PROFILE_PATH)
    fallback = args.fallback_profile or (DEFAULT_PROFILE_PATH if not args.profile else None)
    profile = load_candidate_profile(fallback if fallback and not profile_path.exists() else profile_path)
    if profile_path.resolve() == Path(DEFAULT_PROFILE_PATH).resolve():
        profile_path = Path(LOCAL_PROFILE_PATH)
    token = os.environ.get(args.auth_token_env) or None
    serve_web_dashboard(
        policy=policy,
        profile=profile,
        db_path=args.db,
        review_dir=args.review_dir,
        policy_path=args.policy,
        profile_path=profile_path,
        host=args.host,
        port=args.port,
        enable_mcp=args.with_mcp,
        tool_profile=args.tool_profile,
        auth_token=token,
        allowed_origins=tuple(args.allowed_origin),
        allowed_hosts=tuple(args.allowed_host),
        llm_mode=args.llm_mode,
        open_browser=args.open_browser,
        inbox_dir=args.inbox_dir,
        daily_backup_dir=args.daily_backup_dir,
    )
    return 0


def _cmd_bot_telegram(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    profile = load_candidate_profile(args.profile)
    settings = load_runtime_settings(args.policy)
    notifier = TelegramNotifier(
        settings.tg_bot_token,
        settings.tg_admin_chat_id,
        admin_user_id=settings.tg_admin_user_id or None,
    )
    client = OfficialHHApiClient(settings.hh_access_token, hh_user_agent=settings.hh_user_agent)
    bot = TelegramInteractiveBot(notifier, hh_client=client)
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(
            policy,
            repo,
            args.review_dir,
            policy_path=args.policy,
            llm_mode=args.llm_mode,
            notifier=notifier,
        )
        bot.run_polling(
            pipeline=pipeline,
            repo=repo,
            profile=profile,
            poll_interval_sec=args.poll_interval,
        )
    return 0


def _cmd_career_gap(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            vacancies = repo.list_vacancies(limit=100)
    else:
        vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    report = analyze_career_gap(profile, vacancies, use_demand_weights=bool(getattr(args, "demand_weights", False)))
    print(json.dumps(dataclasses.asdict(report), ensure_ascii=False, indent=2))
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
    print(json.dumps(payload, ensure_ascii=False, indent=2))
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
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_prompt_preview(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile) if args.profile and Path(args.profile).is_file() else None
    text = args.text if args.text is not None else Path(args.file).read_text(encoding="utf-8")
    print(json.dumps(preview_llm_payload(text, profile), ensure_ascii=False, indent=2))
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
    print(json.dumps(result, ensure_ascii=False, indent=2))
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
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if parsed["is_open"] else 4


def _cmd_connect_agents(args: argparse.Namespace) -> int:
    result = connect_all_agents(
        mcp_url=args.url,
        env_file=args.env_file,
        workspace_root=Path.cwd(),
        antigravity_config_path=args.antigravity_config,
        codex_config_path=args.codex_config,
        client=args.client,
        dry_run=args.dry_run,
        verify_live=not args.no_probe,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    probe = result["live_probe"]
    return 1 if probe is not None and not probe["reachable"] else 0


def _cmd_hh_oauth_status(args: argparse.Namespace) -> int:
    settings = load_runtime_settings(args.policy if Path(args.policy).is_file() else None)
    client = HHOAuthClient(
        HHOAuthConfig(
            client_id=settings.hh_client_id,
            client_secret=settings.hh_client_secret,
            redirect_uri=settings.hh_oauth_redirect_uri,
            token_path=Path(settings.hh_token_path),
            user_agent=settings.hh_user_agent,
        )
    )
    print(json.dumps(client.status(env_token=settings.hh_access_token), ensure_ascii=False, indent=2))
    return 0


def _cmd_hh_oauth_url(args: argparse.Namespace) -> int:
    settings = load_runtime_settings(args.policy if Path(args.policy).is_file() else None)
    client = HHOAuthClient(
        HHOAuthConfig(
            client_id=settings.hh_client_id,
            client_secret=settings.hh_client_secret,
            redirect_uri=settings.hh_oauth_redirect_uri,
            token_path=Path(settings.hh_token_path),
            user_agent=settings.hh_user_agent,
        )
    )
    state = client.issue_state()
    print(
        json.dumps(
            {
                "authorize_url": client.build_authorize_url(state),
                "redirect_uri": client.config.redirect_uri,
                "state": state,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_autopilot(args: argparse.Namespace) -> int:
    import threading

    policy = load_policy(args.policy)
    profile = load_candidate_profile(args.profile)
    settings = load_runtime_settings(args.policy)
    oauth = HHOAuthClient(
        HHOAuthConfig(
            client_id=settings.hh_client_id,
            client_secret=settings.hh_client_secret,
            redirect_uri=settings.hh_oauth_redirect_uri,
            token_path=Path(settings.hh_token_path),
            user_agent=settings.hh_user_agent,
        )
    )
    hh_client = OfficialHHApiClient(
        access_token=settings.hh_access_token,
        hh_user_agent=settings.hh_user_agent,
        token_refresher=lambda: oauth.get_valid_access_token(env_token=settings.hh_access_token)[0],
    )
    raw_key = os.environ.get("HH_AGENT_MANDATE_KEY", "").encode("utf-8")
    mandate = MandateAuthority(raw_key if len(raw_key) >= 32 else secrets.token_bytes(32))
    ctl = AutopilotController(
        db_path=args.db,
        review_dir=args.review_dir,
        get_policy=lambda: policy,
        get_profile=lambda: profile,
        get_settings=lambda: settings,
        get_hh_client=lambda: hh_client,
        mandate_authority=mandate,
        shared_lock=threading.RLock(),
        oauth_client=oauth,
        llm_mode=args.llm_mode,
    )
    queries = list(args.query) if args.query else ["Python Backend"]
    if args.once or args.max_cycles == 1:
        st = ctl.run_once(queries=queries, area=args.area, per_page=args.per_page, hydrate=args.hydrate)
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0
    cycles = max(1, int(args.max_cycles)) if args.max_cycles else None
    done = 0
    last_status: dict[str, object] = {}
    while True:
        last_status = ctl.run_once(queries=queries, area=args.area, per_page=args.per_page, hydrate=args.hydrate)
        done += 1
        if last_status.get("paused_reason"):
            break
        if cycles is not None and done >= cycles:
            break
        time.sleep(max(5, int(args.interval_min)) * 60.0)
    print(json.dumps(last_status, ensure_ascii=False, indent=2))
    return 0


def _cmd_a2a_handshake(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    policy = load_policy(args.policy) if args.policy and Path(args.policy).exists() else ApplicationPolicy()
    ref_now = parse_iso_dt(args.now) if getattr(args, "now", None) else utc_now()

    if args.inquiry_file:
        raw_inq = load_json(args.inquiry_file)
        if not isinstance(raw_inq, dict):
            raise ValueError("Файл A2A-запроса должен содержать JSON-объект")
        if "challenge_nonce" not in raw_inq:
            raw_inq = {**raw_inq, "challenge_nonce": args.challenge_nonce}
        inq = inquiry_from_dict(raw_inq)
        pres = evaluate_a2a_inquiry(inq, profile, policy=policy, now=ref_now)
        print(json.dumps(pres.to_dict(), ensure_ascii=False, indent=2))
        return 0

    vacs = [vacancy_from_dict(v) for v in load_json(args.vacancies)]
    if args.vacancy_id and not args.morning_brief:
        matched = [v for v in vacs if v.vacancy_id == args.vacancy_id]
        if not matched:
            raise ValueError(f"Вакансия {args.vacancy_id!r} не найдена в {args.vacancies}")
        inq = vacancy_to_a2a_inquiry(matched[0], challenge_nonce=args.challenge_nonce)
        pres = evaluate_a2a_inquiry(inq, profile, policy=policy, now=ref_now)
        print(json.dumps(pres.to_dict(), ensure_ascii=False, indent=2))
        return 0

    presentations = [
        evaluate_a2a_inquiry(
            vacancy_to_a2a_inquiry(v, challenge_nonce=f"{args.challenge_nonce}_{idx}"),
            profile,
            policy=policy,
            now=ref_now,
        )
        for idx, v in enumerate(vacs)
    ]
    brief = build_agent_morning_brief(presentations)
    print(json.dumps(brief, ensure_ascii=False, indent=2))
    return 0


def _cmd_cloud_agent_config(args: argparse.Namespace) -> int:
    platforms = (
        ("claude-duet", "openai-dots", "meta-muse", "xai-grok-bot", "vps-mcp")
        if args.platform == "all"
        else (args.platform,)
    )
    payload: dict[str, object]
    if len(platforms) == 1:
        payload = build_cloud_agent_profile(
            platforms[0],
            mcp_url=args.mcp_url,
            inbox_dir=args.inbox_dir,
        )
    else:
        payload = {
            "platforms": {
                p: build_cloud_agent_profile(p, mcp_url=args.mcp_url, inbox_dir=args.inbox_dir)
                for p in platforms
            }
        }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_career_os(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    policy = load_policy(args.policy) if args.policy and Path(args.policy).exists() else ApplicationPolicy()
    vacs = [vacancy_from_dict(v) for v in load_json(args.vacancies)]
    ref_now = parse_iso_dt(args.now) if getattr(args, "now", None) else utc_now()
    mode = CareerLifecycleMode(args.mode)
    report = evaluate_personal_career_os(
        profile,
        vacs,
        mode=mode,
        policy=policy,
        current_net_salary_rub=args.current_net_rub,
        now=ref_now,
    )
    print(json.dumps(redact_public_fields(report, profile), ensure_ascii=False, indent=2))
    return 0


def _load_blind_bundle(path: str | Path) -> BlindBundle:
    raw = load_json(path)
    if not isinstance(raw, dict):
        raise ValueError("INVALID_BLIND_BUNDLE")
    profiles_raw = raw.get("profiles")
    pairs_raw = raw.get("pairs")
    if not isinstance(profiles_raw, dict) or not isinstance(pairs_raw, list):
        raise ValueError("INVALID_BLIND_BUNDLE")
    profiles: dict[str, CandidateProfile] = {}
    # Missing timestamps must not depend on when a reviewer runs the CLI.
    fallback_time = parse_iso_dt(FIXTURE_TIME)
    assert fallback_time is not None
    for pid, entry in profiles_raw.items():
        if isinstance(entry, str):
            imported = import_resume_text_to_profile(entry)
            profiles[str(pid)] = dataclasses.replace(
                imported, resume_slots=tuple(dataclasses.replace(s, updated_at=fallback_time) for s in imported.resume_slots),
            )
        elif isinstance(entry, dict):
            slots = [{**s, "updated_at": s.get("updated_at") or FIXTURE_TIME} for s in entry.get("resume_slots", [])]
            profiles[str(pid)] = candidate_profile_from_dict({**entry, "resume_slots": slots})
        else:
            raise ValueError(f"INVALID_PROFILE_ENTRY:{pid}")
    pairs: list[BlindEvalPair] = []
    for row in pairs_raw:
        if not isinstance(row, dict):
            raise ValueError("INVALID_BLIND_PAIR")
        pid = str(row["profile_id"])
        if pid not in profiles:
            raise ValueError(f"UNKNOWN_PROFILE_ID:{pid}")
        job = row.get("vacancy")
        if not isinstance(job, dict):
            raise ValueError("INVALID_BLIND_VACANCY")
        for flag in ("archived", "has_test", "response_letter_required", "employer_trusted", "employer_accredited_it"):
            if job.get(flag) is not None and type(job[flag]) is not bool:
                raise ValueError("INVALID_BLIND_VACANCY_FLAG")
        salary = job.get("salary")
        if salary is not None and (not isinstance(salary, dict) or type(salary.get("gross", False)) is not bool):
            raise ValueError("INVALID_BLIND_SALARY")
        vacancy = vacancy_from_dict({**job, "published_at": job.get("published_at") or FIXTURE_TIME})
        pairs.append(
            BlindEvalPair(
                pair_id=str(row["pair_id"]),
                profession=str(row["profession"]),
                profile_id=pid,
                profile=profiles[pid],
                vacancy=dataclasses.replace(vacancy, reviewed_requirement=str(job.get("reviewed_requirement") or "")),
                canonical_profile_id=str(row.get("canonical_profile_id", "")),
                group_id=str(row.get("group_id", "")),
                relocation_mode=str(row.get("relocation_mode", "")),
                salary_floor_mode=str(row.get("salary_floor_mode", "")),
                work_format_slice=str(row.get("work_format_slice", "")),
            )
        )
    return BlindBundle(
        bundle_id=str(raw.get("bundle_id", "")),
        data_origin=str(raw.get("data_origin", "")),
        pairs=tuple(pairs),
    )


def _write_json_out(path: str | Path, payload: dict[str, object]) -> None:
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _cmd_blind_eval_export(args: argparse.Namespace) -> int:
    bundle = _load_blind_bundle(args.bundle)
    packet = export_blind_packet(bundle, reviewer_id=args.reviewer, seed=args.seed)
    _write_json_out(args.out, packet)
    print(
        json.dumps(
            {
                "bundle_id": packet["bundle_id"],
                "dataset_sha256": packet["dataset_sha256"],
                "reviewer_id": packet["reviewer_id"],
                "pairs": len(packet["labels"]),
                "out": str(args.out),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_blind_eval_reconcile(args: argparse.Namespace) -> int:
    bundle = _load_blind_bundle(args.bundle)
    sheet_a = reviewer_sheet_from_dict(load_json(args.sheet_a), bundle=bundle)
    sheet_b = reviewer_sheet_from_dict(load_json(args.sheet_b), bundle=bundle)
    adjudications: dict[str, ReviewerLabel] | None = None
    if args.adjudications:
        adj_raw = load_json(args.adjudications)
        if not isinstance(adj_raw, dict) or any(
            not isinstance(row, dict) or not {"relevance", "mandatory_violation", "has_unknown_gap"} <= row.keys()
            for row in adj_raw.values()
        ):
            raise ValueError("INVALID_ADJUDICATIONS_FILE")
        adjudications = {
            str(pid): ReviewerLabel(
                pair_id=str(row.get("pair_id", pid)),
                relevance=row["relevance"],
                mandatory_violation=row["mandatory_violation"],
                has_unknown_gap=row["has_unknown_gap"],
                note=str(row.get("note", "")),
            )
            for pid, row in adj_raw.items()
        }
    agreement, reconciled = reconcile_reviewer_sheets(bundle, sheet_a, sheet_b, adjudications=adjudications)
    payload: dict[str, object] = {
        "bundle_id": bundle.bundle_id,
        "dataset_sha256": sheet_a.dataset_sha256,
        "agreement": agreement_report_to_dict(agreement),
        "reconciled": reconciled_labels_to_dict(reconciled),
    }
    _write_json_out(args.out, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_blind_eval_evaluate(args: argparse.Namespace) -> int:
    bundle = _load_blind_bundle(args.bundle)
    labels_raw = load_json(args.labels)
    if not isinstance(labels_raw, dict):
        raise ValueError("INVALID_LABELS_FILE")
    if labels_raw.get("bundle_id") != bundle.bundle_id or labels_raw.get("dataset_sha256") != compute_bundle_sha256(bundle):
        raise ValueError("DATASET_SHA256_MISMATCH")
    if not isinstance(labels_raw.get("reconciled"), dict):
        raise ValueError("INVALID_LABELS_FILE")
    reconciled = reconciled_labels_from_dict(labels_raw)
    policy = load_policy(args.policy) if args.policy else ApplicationPolicy()
    ref_now = parse_iso_dt(args.now) if args.now else utc_now()
    report = evaluate_blind_bundle(
        bundle=bundle,
        reconciled=reconciled,
        llm_factory=LocalHeuristicLLMProvider,
        policy=policy,
        k=args.k,
        now=ref_now,
        min_profiles_per_profession=args.min_profiles,
        app_version=__version__,
    )
    payload = blind_eval_report_to_dict(report)
    if args.out:
        _write_json_out(args.out, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_story_bank(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    bank = StoryBank()
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            records = repo.list_applications()
        bank.extract_from_applications(records, profile, require_verified=not args.allow_self_declared)
    elif profile.evidence_facts and args.story_action == "list":
        for fact in profile.evidence_facts:
            if not args.allow_self_declared and fact.verification_status.value == "self_declared":
                continue
            bank.add_story(profile, (fact.fact_id,), require_verified=not args.allow_self_declared)

    if args.story_action == "list":
        print(json.dumps({"stories": [s.to_dict() for s in bank.stories], "draft_only": True}, ensure_ascii=False, indent=2))
        return 0
    if args.story_action == "add":
        fids = [x.strip() for x in (args.fact_ids or "").split(",") if x.strip()]
        story = bank.add_story(
            profile,
            fids,
            reflection=str(args.reflection or ""),
            require_verified=not args.allow_self_declared,
        )
        print(json.dumps({"story": story.to_dict(), "draft_only": True}, ensure_ascii=False, indent=2))
        return 0
    question = str(args.question or "").strip()
    if not question:
        raise ValueError("Укажите вопрос для адаптации истории")
    if args.fact_ids:
        fids = [x.strip() for x in args.fact_ids.split(",") if x.strip()]
        story = bank.add_story(profile, fids, require_verified=not args.allow_self_declared)
    else:
        if not bank.stories and profile.evidence_facts:
            bank.add_story(profile, (profile.evidence_facts[0].fact_id,), require_verified=not args.allow_self_declared)
        picked = bank.select_stories_for_question(question, n=1)
        if not picked:
            raise ValueError("NO_ELIGIBLE_STORIES")
        story = picked[0]
    print(json.dumps(bank.adapt_story(story, question, profile), ensure_ascii=False, indent=2))
    return 0


def _cmd_followup(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    ref_now = parse_iso_dt(args.now) if args.now else utc_now()
    with SQLiteStateRepository(args.db) as repo:
        rec = repo.get_application(args.vacancy_id)
    if rec is None:
        raise KeyError(f"Отклик не найден: {args.vacancy_id}")
    cadence = FollowupCadence()
    actions = cadence.compute_followup_schedule(rec, now=ref_now, stage_override=args.stage_override)
    if args.followup_action == "schedule":
        print(
            json.dumps(
                {
                    "vacancy_id": rec.vacancy_id,
                    "state": rec.state.value,
                    "actions": [a.to_dict() for a in actions],
                    "draft_only": True,
                    "auto_send": False,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if not actions:
        raise ValueError("NO_FOLLOWUP_ACTION_AVAILABLE")
    bank = StoryBank()
    bank.extract_from_applications((rec,), profile, require_verified=False)
    print(json.dumps(cadence.generate_followup_draft(rec, actions[0], profile, story_bank=bank), ensure_ascii=False, indent=2))
    return 0


def _cmd_reply(args: argparse.Namespace) -> int:
    clf = ReplyClassifier()
    classification = clf.classify_reply(args.text, days_since_last_contact=args.days_silent)
    suggestion = None
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            rec = repo.get_application(args.vacancy_id)
        if rec is not None:
            suggestion = clf.suggest_tracker_update(rec, classification).to_dict()
    if suggestion is None:
        ephemeral = ApplicationRecord(vacancy_id=args.vacancy_id, employer_id="emp_cli", state=ApplicationState.SUBMITTED)
        suggestion = clf.suggest_tracker_update(ephemeral, classification).to_dict()
    print(
        json.dumps(
            {
                "classification": classification.to_dict(),
                "suggestion": suggestion,
                "auto_applied": False,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_ghost_jobs(args: argparse.Namespace) -> int:
    ref_now = parse_iso_dt(args.now) if args.now else utc_now()
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            vacs = repo.list_vacancies(limit=500)
    else:
        vacs = [vacancy_from_dict(v) for v in load_json(args.vacancies)]
    reports = [
        detect_repost(vac, vacs, now=ref_now).to_dict()
        for vac in vacs
    ]
    flagged = [r for r in reports if r["advisory_flags"]]
    print(
        json.dumps(
            {
                "scanned": len(reports),
                "flagged": len(flagged),
                "advisory_only": True,
                "reports": reports,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_offer(args: argparse.Namespace) -> int:
    if args.offer_action == "read":
        text = Path(args.file).read_text(encoding="utf-8")
        companion = ContractCompanion()
        clauses = companion.read_contract(text)
        pack = companion.generate_lawyer_questions(clauses)
        print(json.dumps({"clauses": [c.to_dict() for c in clauses], **pack}, ensure_ascii=False, indent=2))
        return 0
    report = SalaryGapAnalyzer().analyze(
        desired=args.desired,
        advertised=args.advertised,
        offered=args.offered,
        currency=args.currency,
        gross=bool(args.gross),
        same_market=not bool(args.different_market),
        competing_offer=args.competing,
    )
    clauses = []
    if args.contract_file:
        clauses = ContractCompanion().read_contract(Path(args.contract_file).read_text(encoding="utf-8"))
    draft = generate_negotiation_draft(report, clauses)
    print(json.dumps({"gap": report.to_dict(), "negotiation_draft": draft}, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hh-agent", description="Подбор вакансий, подготовка резюме и учёт откликов")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Проверить конфигурацию (JSON/TOML), окружение и guard-флаги")
    p_doc.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_doc.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_doc.add_argument("--db", default=DEFAULT_DB_PATH)
    p_doc.add_argument("--live", action="store_true", help="Дополнительно проверить api.hh.ru и Telegram getMe")
    p_doc.set_defaults(func=_cmd_doctor)

    p_demo = sub.add_parser("demo", help="Запустить полный цикл на фикстурах")
    p_demo.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_demo.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_demo.add_argument("--vacancies", default="data/fixtures/sample_vacancies.json")
    p_demo.add_argument("--mode", choices=[m.value for m in ExecutionMode])
    p_demo.add_argument("--db", default=DEFAULT_DEMO_DB_PATH)
    p_demo.add_argument("--review-dir", default="outputs/review_queue")
    p_demo.add_argument("--now", default=FIXTURE_TIME)
    p_demo.set_defaults(func=_cmd_demo)

    p_queue = sub.add_parser("queue", help="Показать ручную очередь (has_test, response_url, CAPTCHA)")
    p_queue.add_argument("--db", default="outputs/demo.db")
    p_queue.add_argument("--mark-viewed", help="Пометить вакансию просмотренной")
    p_queue.set_defaults(func=_cmd_queue)

    recheck = sub.add_parser("recheck", help="Уточнить профиль или выбрать требование для повторного разбора")
    recheck.add_argument("--vacancy-id", required=True)
    recheck.add_argument("--profile", required=True)
    recheck.add_argument("--db", required=True)
    recheck.add_argument("--policy", default="config/config.example.toml")
    recheck.add_argument("--review-dir", default="outputs/review_queue")
    recheck.add_argument("--requirement", default="")
    recheck.set_defaults(func=_cmd_recheck)

    p_run = sub.add_parser("run", help="Запустить цикл CycleRunner под instance_lock")
    p_run.add_argument("--policy")
    p_run.add_argument("--profile")
    p_run.add_argument("--vacancies", default="data/fixtures/sample_vacancies.json")
    p_run.add_argument("--mode", choices=[m.value for m in ExecutionMode])
    source = p_run.add_mutually_exclusive_group()
    source.add_argument("--fixture", action="store_true", help="Прочитать вакансии из файла без пауз")
    source.add_argument("--live", action="store_true", help="Запросить вакансии через api.hh.ru при наличии доступа")
    p_run.add_argument("--query", default="Python FastAPI")
    p_run.add_argument("--area", default="1")
    p_run.add_argument("--per-page", type=int, default=12)
    p_run.add_argument("--hydrate", type=int, default=5)
    p_run.add_argument("--llm-mode", choices=("auto", "heuristic", "openai_compat"))
    p_run.add_argument("--telegram", action="store_true", help="Отправлять уведомления через TelegramNotifier")
    p_run.add_argument("--db", default="outputs/run.db")
    p_run.add_argument("--review-dir", default="outputs/review_queue")
    p_run.add_argument("--lock-file", default="outputs/.hh-agent.lock")
    p_run.add_argument("--interval-sec", type=float, default=300.0)
    p_run.add_argument("--max-cycles", type=int, default=1)
    p_run.add_argument("--now")
    p_run.set_defaults(func=_cmd_run)

    p_check = sub.add_parser("check-profile", help="Аудит Единого профиля hh.ru")
    p_check.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_check.add_argument("--now")
    p_check.set_defaults(func=_cmd_check_profile)

    p_eval = sub.add_parser("eval-sandbox", help="Сравнение конфигураций в оффлайн-песочнице")
    p_eval.add_argument("--dataset", default="data/fixtures/sandbox_dataset.json")
    p_eval.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_eval.add_argument("--k", type=int, default=5)
    p_eval.add_argument("--min-criteria-for-reorder", type=int, default=None)
    p_eval.add_argument("--selective", action="store_true",
                        help="Включить детерминированный селективный каскад (t_dom=0.25, min_criteria=5, гибрид 0.5/0.5)")
    output_mode = p_eval.add_mutually_exclusive_group()
    output_mode.add_argument("--explain", action="store_true", help="Сравнить этапы отбора и влияние равных баллов")
    output_mode.add_argument("--sweep-criteria", action="store_true",
                             help="JSON с результатами для всех точек смены порога на одних и тех же оценках")
    output_mode.add_argument("--holdout", action="store_true",
                             help="Однократный JSON-прогон пре-регистрированного селективного каскада на независимом holdout")
    p_eval.add_argument("--now", default=FIXTURE_TIME)
    p_eval.set_defaults(func=_cmd_eval_sandbox)

    p_chat = sub.add_parser("chat-draft", help="Черновик ответа для ИИ-чата работодателя hh.ru")
    p_chat.add_argument("--question", required=True)
    p_chat.add_argument("--vacancy-id", default="vac_chat")
    p_chat.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_chat.add_argument("--db", help="SQLite БД для базы разъяснений (Svod loop)")
    p_chat.set_defaults(func=_cmd_chat_draft)

    history = sub.add_parser("history", help="Последние изменения вакансии и оценки профиля")
    history.add_argument("--db", required=True)
    history.add_argument("--vacancy-id", required=True)
    history.set_defaults(func=_cmd_history)

    p_stats = sub.add_parser("stats", help="Статистика воронки из SQLite БД")
    p_stats.add_argument("--db", default="outputs/demo.db")
    p_stats.set_defaults(func=_cmd_stats)

    p_review = sub.add_parser("review-draft", help="Показать письмо, источники, пробелы и версию черновика")
    p_review.add_argument("--vacancy-id", required=True)
    p_review.add_argument("--db", default=DEFAULT_DB_PATH)
    p_review.add_argument("--profile", help="Сверить использованные факты с указанным профилем")
    p_review.set_defaults(func=_cmd_review_draft)

    p_approve = sub.add_parser("approve", help="Одобрить черновик без отметки об отправке")
    p_approve.add_argument("--vacancy-id", required=True)
    p_approve.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_approve.add_argument("--db", default=DEFAULT_DB_PATH)
    p_approve.add_argument("--review-dir", default="outputs/review_queue")
    p_approve.add_argument("--approve-only", action="store_true", help=argparse.SUPPRESS)
    p_approve.add_argument("--profile", help="Сверить использованные факты с указанным профилем")
    p_approve.add_argument("--revision", help="Версия из review-draft для защиты от одобрения изменённого письма")
    p_approve.set_defaults(func=_cmd_approve)

    revoke = sub.add_parser("revoke-approval", help="Отозвать одобрение до ручной отправки")
    revoke.add_argument("--db", default=DEFAULT_DB_PATH)
    revoke.add_argument("--vacancy-id", required=True)
    revoke.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    revoke.add_argument("--review-dir", default="outputs/review_queue")
    revoke.add_argument("--approval-revision", required=True, help="Поле approval_revision из review-draft")
    revoke.set_defaults(func=_cmd_revoke)

    p_conf = sub.add_parser("confirm-sent", help="Шаг 2 двухфазного HITL: подтвердить ручную отправку (APPROVED -> SUBMITTED)")
    p_conf.add_argument("--vacancy-id", required=True)
    p_conf.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_conf.add_argument("--db", default=DEFAULT_DB_PATH)
    p_conf.add_argument("--review-dir", default="outputs/review_queue")
    p_conf.add_argument("--approval-revision", help="Версия одобрения из review-draft")
    p_conf.set_defaults(func=_cmd_confirm_sent)

    p_rd = sub.add_parser("redraft", help="Перегенерировать черновик и карточку ревью для AWAITING_APPROVAL")
    rd_grp = p_rd.add_mutually_exclusive_group(required=True)
    rd_grp.add_argument("--vacancy-id")
    rd_grp.add_argument("--all", action="store_true")
    p_rd.add_argument("--policy", default="config/config.example.toml")
    p_rd.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_rd.add_argument("--reselect-slot", action="store_true", help="Заново выбрать резюме после смены профиля")
    p_rd.add_argument("--db", default="outputs/hh_agent.db")
    p_rd.add_argument("--review-dir", default="outputs/review_queue")
    p_rd.set_defaults(func=_cmd_redraft)

    p_mcp = sub.add_parser("mcp-tools", help="Показать JSON-манифест MCP-инструментов")
    p_mcp.add_argument("--tool-profile", choices=TOOL_PROFILES, default="full")
    p_mcp.set_defaults(func=_cmd_mcp_tools)

    p_va = sub.add_parser("verify-audit", help="Проверить SHA-256 хэш-цепочку state_events")
    p_va.add_argument("--db", default="outputs/demo.db")
    p_va.set_defaults(func=_cmd_verify_audit)

    p_purge = sub.add_parser("purge", help="Очистить устаревшие raw_json/cover_letter (152-ФЗ ст. 5 ч. 7)")
    p_purge.add_argument("--db", default="outputs/demo.db")
    p_purge.add_argument("--retention-days", type=int, default=14)
    p_purge.set_defaults(func=_cmd_purge)

    p_csv = sub.add_parser("export-csv", help="Экспортировать воронку в безопасный CSV (OWASP CSV injection guard)")
    p_csv.add_argument("--db", default="outputs/demo.db")
    p_csv.add_argument("--out", default="outputs/funnel.csv")
    p_csv.set_defaults(func=_cmd_export_csv)

    p_ms = sub.add_parser("mcp-serve", help="Запустить JSON-RPC 2.0 MCP-сервер (stdio или Streamable HTTP)")
    p_ms.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    p_ms.add_argument("--host", default="127.0.0.1")
    p_ms.add_argument("--port", type=int, default=8765)
    p_ms.add_argument("--auth-token-env", default="HH_AGENT_MCP_TOKEN")
    p_ms.add_argument("--allowed-origin", action="append", default=[])
    p_ms.add_argument("--allowed-host", action="append", default=[])
    p_ms.add_argument("--policy")
    p_ms.add_argument("--profile")
    p_ms.add_argument("--db")
    p_ms.add_argument("--tool-profile", choices=tuple(TOOL_PROFILES), default="full")
    p_ms.set_defaults(func=_cmd_mcp_serve)

    p_mc = sub.add_parser("mcp-config", help="Сгенерировать готовый конфиг подключения MCP-клиента")
    p_mc.add_argument(
        "--client",
        choices=("claude-desktop", "cursor", "vscode", "antigravity", "antigravity-live", "codex", "codex-live", "http"),
        required=True,
    )
    p_mc.add_argument("--policy", default="config/config.example.toml")
    p_mc.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_mc.add_argument("--db", default="outputs/demo.db")
    p_mc.add_argument("--host", default="127.0.0.1")
    p_mc.add_argument("--port", type=int, default=8765)
    p_mc.add_argument("--auth-token-env", default="HH_AGENT_MCP_TOKEN")
    p_mc.add_argument("--env-file", default=".env")
    p_mc.add_argument("--out")
    p_mc.set_defaults(func=_cmd_mcp_config)

    p_mb = sub.add_parser("mcp-bridge", help="Stdio <-> Streamable HTTP мост к живому hh-agent /mcp (без секретов в конфиге)")
    p_mb.add_argument("--url", default=os.environ.get("HH_AGENT_MCP_URL", "http://127.0.0.1:8787/mcp"))
    p_mb.add_argument("--env-file", default=os.environ.get("HH_AGENT_ENV_FILE", ".env"))
    p_mb.add_argument("--auth-token-env", default="HH_AGENT_MCP_TOKEN")
    p_mb.add_argument("--prefer-env", action="store_true", help="Приоритет переменной окружения над .env для ротации токена")
    p_mb.set_defaults(func=_cmd_mcp_bridge)

    p_osint = sub.add_parser("osint", help="OSINT-досье работодателя по соседним вакансиям и ИНН ФНС")
    p_osint.add_argument("--employer-id", required=True)
    p_osint.add_argument("--vacancy-id")
    p_osint.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_osint.add_argument("--inn")
    p_osint.add_argument("--now", default=FIXTURE_TIME)
    p_osint.set_defaults(func=_cmd_osint)

    p_rrf = sub.add_parser("rank-rrf", help="Приоритизация вакансий через BM25 + 4-сигнальный RRF")
    p_rrf.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_rrf.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_rrf.add_argument("--now", default=FIXTURE_TIME)
    p_rrf.set_defaults(func=_cmd_rank_rrf)

    p_card = sub.add_parser("agent-card", help="Экспорт zero-PII 2027 A2A Agent Card + W3C VC 2.0")
    p_card.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_card.add_argument("--policy", default="config/config.example.toml")
    p_card.add_argument("--signing-seed-file", help="Локальный файл с 32 байтами seed Ed25519 только для карточки")
    p_card.set_defaults(func=_cmd_agent_card)

    p_bandit = sub.add_parser("bandit-status", help="Показать или инициализировать руки Thompson Sampling")
    p_bandit.add_argument("--db", default="outputs/demo.db")
    p_bandit.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_bandit.set_defaults(func=_cmd_bandit_status)

    lab = sub.add_parser("search-lab", help="Сравнить узкий и расширенный поиск на локальных данных")
    lab.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    lab.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    lab.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    lab.add_argument("--now", default=FIXTURE_TIME)
    lab.add_argument("--k", type=int, default=5)
    lab.add_argument("--budget", type=int, default=20)
    lab.set_defaults(func=_cmd_search_lab)

    p_plan = sub.add_parser("plan-day", help="Сформировать суточный precision-first портфель откликов")
    p_plan.add_argument("--regime", choices=[r.value for r in SearchRegime], default=SearchRegime.CORE_PRECISION.value)
    p_plan.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_plan.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_plan.add_argument("--active-interviews", type=int, default=0)
    p_plan.add_argument("--pending-reviews", type=int, default=0)
    p_plan.add_argument("--now", default=FIXTURE_TIME)
    p_plan.set_defaults(func=_cmd_plan_day)

    p_sim = sub.add_parser("simulate-strategy", help="Сравнить стратегии (blind 200 vs precision 18 vs sniper 3)")
    p_sim.add_argument("--days", type=int, default=60)
    p_sim.add_argument("--supply", type=int, default=18)
    p_sim.add_argument("--base-top-p", type=float, default=0.14)
    p_sim.set_defaults(func=_cmd_simulate_strategy)

    p_diag = sub.add_parser("diagnose-funnel", help="Диагностика утечек воронки по 8 читателям hh.ru")
    p_diag.add_argument("--db", default="outputs/demo.db")
    p_diag.add_argument("--chat-sla-min", type=float, default=None)
    p_diag.set_defaults(func=_cmd_diagnose_funnel)

    p_merkle = sub.add_parser("audit-merkle", help="Корень дерева Меркла RFC 6962 и proof включения")
    p_merkle.add_argument("--db", default="outputs/demo.db")
    p_merkle.add_argument("--event-id", type=int)
    p_merkle.set_defaults(func=_cmd_audit_merkle)

    p_rec = sub.add_parser("recourse", help="Поиск оптимального пути к целевому Tier1-скору (mutable-only)")
    p_rec.add_argument("--vacancy-id", required=True)
    p_rec.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_rec.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_rec.add_argument("--target-score", type=float, default=0.75)
    p_rec.add_argument("--now", default=FIXTURE_TIME)
    p_rec.set_defaults(func=_cmd_recourse)

    p_not = sub.add_parser("notary-check", help="Независимая fail-closed проверка пакета (Notary)")
    p_not.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_not.add_argument("--policy", default="config/config.example.toml")
    p_not.add_argument("--now", default=FIXTURE_TIME)
    p_not.set_defaults(func=_cmd_notary_check)

    p_sarif = sub.add_parser("export-sarif", help="Экспорт OASIS SARIF 2.1.0 отчёта")
    p_sarif.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_sarif.add_argument("--db", default="outputs/demo.db")
    p_sarif.add_argument("--out", default="outputs/audit.sarif.json")
    p_sarif.set_defaults(func=_cmd_export_sarif)

    p_att = sub.add_parser("attest-bundle", help="Выпуск квитанции целостности in-toto Statement v1")
    p_att.add_argument("--dir", required=True)
    p_att.add_argument("--db")
    p_att.add_argument("--run-id", default="local-run")
    p_att.add_argument("--out", default="outputs/attestation.intoto.json")
    p_att.set_defaults(func=_cmd_attest_bundle)

    p_clr = sub.add_parser("clarify", help="Сохранить разъяснение кандидата для чата (Svod loop)")
    p_clr.add_argument("--db", default="outputs/demo.db")
    p_clr.add_argument("--question", required=True)
    p_clr.add_argument("--answer", required=True)
    p_clr.set_defaults(func=_cmd_clarify)

    p_vc = sub.add_parser("verify-consistency", help="Кросс-табличная проверка applications == state_events + Merkle")
    p_vc.add_argument("--db", default="outputs/demo.db")
    p_vc.set_defaults(func=_cmd_verify_consistency)

    p_seams = sub.add_parser("audit-seams", help="5-линзовый самоаудит швов системы (монотонность, БД, профиль, шардинг, ТК РФ)")
    p_seams.add_argument("--db", default="outputs/demo.db")
    p_seams.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_seams.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_seams.add_argument("--sharding-total", type=int, default=4500)
    p_seams.add_argument("--now", default=FIXTURE_TIME)
    p_seams.set_defaults(func=_cmd_audit_seams)

    p_adapt = sub.add_parser("adapt-resume", help="Zero-fabrication адаптация резюме под ATS и оценка /10 («К Собесу!»)")
    p_adapt.add_argument("--vacancy-id", required=True)
    p_adapt.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_adapt.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_adapt.add_argument("--out-html")
    p_adapt.add_argument("--out-tex")
    p_adapt.add_argument("--out-json-resume")
    p_adapt.add_argument("--out-docx")
    p_adapt.add_argument("--contact-scope", help="Подмножество каналов: email,telegram,phone,github")
    p_adapt.add_argument("--now", default=FIXTURE_TIME)
    p_adapt.set_defaults(func=_cmd_adapt_resume)

    p_snaps = sub.add_parser("profile-snapshots", help="Показать версионные снимки локального профиля (без ПДн)")
    p_snaps.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_snaps.set_defaults(func=_cmd_profile_snapshots)

    p_rb = sub.add_parser("rollback-profile", help="Восстановить локальный профиль из сохранённого снимка")
    p_rb.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_rb.add_argument("--snapshot-id", required=True)
    p_rb.set_defaults(func=_cmd_rollback_profile)

    p_bk = sub.add_parser("backup", help="Создать проверенный WAL-safe ZIP бэкап базы SQLite и профиля")
    p_bk.add_argument("--db", default=DEFAULT_DB_PATH)
    p_bk.add_argument("--profile", help="Профиль JSON, по умолчанию локальный при наличии")
    p_bk.add_argument("--out", default="outputs/hh_agent_backup.zip")
    p_bk.set_defaults(func=_cmd_backup)

    p_verify_backup = sub.add_parser("verify-backup", help="Проверить ZIP пробным восстановлением во временную папку")
    p_verify_backup.add_argument("--file", required=True)
    p_verify_backup.set_defaults(func=_cmd_verify_backup)

    p_rs = sub.add_parser("restore", help="Проверить ZIP и восстановить базу и профиль в новые файлы")
    p_rs.add_argument("--file", required=True)
    p_rs.add_argument("--db", default=DEFAULT_DB_PATH)
    p_rs.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_rs.set_defaults(func=_cmd_restore)

    p_bnd = sub.add_parser("export-bundle", help="Выгрузить синхронизированный пакет отклика (DOCX+HTML+JSON+письмо+manifest)")
    p_bnd.add_argument("--vacancy-id", required=True)
    p_bnd.add_argument("--db", default=DEFAULT_DB_PATH)
    p_bnd.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_bnd.add_argument("--contact-scope", help="Подмножество каналов: email,telegram,phone,github")
    p_bnd.add_argument("--out", default="outputs/application_bundle.zip")
    p_bnd.set_defaults(func=_cmd_export_bundle)

    p_rdy = sub.add_parser("readiness", help="Единая Go/No-Go проверка готовности контура к запуску (Zero-PII JSON)")
    p_rdy.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_rdy.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_rdy.add_argument("--db", default=DEFAULT_DB_PATH)
    p_rdy.set_defaults(func=_cmd_readiness)

    p_prep = sub.add_parser("prep-interview", help="Пакет подготовки к собеседованию: Topic Map, STAR, мок-вопросы, ЗП («Предсобес»)")
    p_prep.add_argument("--vacancy-id", required=True)
    p_prep.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_prep.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_prep.add_argument("--interview-role", choices=["technical", "manager", "hr", "ai"], default="technical")
    p_prep.add_argument("--out")
    p_prep.add_argument("--now", default=FIXTURE_TIME)
    p_prep.set_defaults(func=_cmd_prep_interview)

    p_tg = sub.add_parser("parse-tg", help="Парсинг вакансии из Telegram-поста + 9-факторный Red-Flag анализ")
    tg_grp = p_tg.add_mutually_exclusive_group(required=True)
    tg_grp.add_argument("--text")
    tg_grp.add_argument("--file")
    p_tg.add_argument("--channel", default="@tg_jobs")
    p_tg.set_defaults(func=_cmd_parse_tg)

    p_kb = sub.add_parser("kanban", help="Канбан-трекер откликов и SLA-напоминания («Сопровод» + JobRemind)")
    p_kb.add_argument("--db", default="outputs/demo.db")
    p_kb.add_argument("--out-html")
    p_kb.add_argument("--now")
    p_kb.set_defaults(func=_cmd_kanban)

    p_twin = sub.add_parser("hh-twin", help="Цифровой двойник 8 читателей hh.ru и обратный Deep Search (v1.6.0)")
    p_twin.add_argument("--vacancy-id", required=True)
    p_twin.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_twin.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_twin.add_argument("--resume-id")
    p_twin.add_argument("--out")
    p_twin.add_argument("--now", default=FIXTURE_TIME)
    p_twin.set_defaults(func=_cmd_hh_twin)

    p_init = sub.add_parser("init", help="Инициализировать локальное рабочее окружение (.env, config.local.toml, data/private/)")
    p_init.add_argument("--force", action="store_true")
    p_init.set_defaults(func=_cmd_init)

    p_imp = sub.add_parser("import-resume", help="Импорт резюме из JSON hh.ru, DOCX, Markdown или TXT")
    p_imp.add_argument("--file", required=True)
    p_imp.add_argument("--out", default="data/private/candidate_profile.json")
    p_imp.add_argument("--candidate-id", default="cand_local_001")
    import_action = p_imp.add_mutually_exclusive_group()
    import_action.add_argument("--preview", action="store_true", help="Сравнить с профилем --out без записи")
    import_action.add_argument("--confirm", metavar="REVISION", help="Подтвердить просмотренную замену профиля")
    import_action.add_argument("--compare-with", metavar="FILE", help="Сравнить два исходных резюме без записи")
    p_imp.set_defaults(func=_cmd_import_resume)

    p_sync = sub.add_parser(
        "sync-live",
        help="[DEPRECATED с 2027-02-08] Разовая синхронизация с api.hh.ru (альтернативы: VacancyInbox, import-career-feed)",
    )
    p_sync.add_argument("--query", required=True)
    p_sync.add_argument("--area", default="1")
    p_sync.add_argument("--per-page", type=int, default=20)
    p_sync.add_argument("--hydrate", type=int, default=8)
    p_sync.add_argument("--policy", default=LOCAL_POLICY_PATH)
    p_sync.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_sync.add_argument("--db", default="outputs/hh_agent.db")
    p_sync.add_argument("--review-dir", default="outputs/review_queue")
    p_sync.add_argument("--llm-mode", choices=("auto", "heuristic", "openai_compat"), default="auto")
    p_sync.set_defaults(func=_cmd_sync_live)

    p_srv = sub.add_parser("serve", help="Запустить локальный Web Control Center (+ опционально совмещённый MCP)")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8787)
    p_srv.add_argument("--policy", default=os.environ.get("HH_AGENT_POLICY") or DEFAULT_POLICY_PATH)
    p_srv.add_argument("--profile", default=os.environ.get("HH_AGENT_PROFILE"))
    p_srv.add_argument("--fallback-profile")
    p_srv.add_argument("--db", default=os.environ.get("HH_AGENT_DB") or DEFAULT_DB_PATH)
    p_srv.add_argument("--review-dir", default="outputs/review_queue")
    p_srv.add_argument("--with-mcp", action="store_true")
    p_srv.add_argument("--auth-token-env", default="HH_AGENT_MCP_TOKEN")
    p_srv.add_argument("--allowed-origin", action="append", default=[])
    p_srv.add_argument("--allowed-host", action="append", default=[])
    p_srv.add_argument("--llm-mode", choices=("auto", "heuristic", "openai_compat"), default="auto")
    p_srv.add_argument("--open-browser", action="store_true")
    inbox = p_srv.add_mutually_exclusive_group()
    inbox.add_argument(
        "--inbox-dir", type=Path, help="Локальная папка вакансий для разбора без API и отправки",
        default=Path("data/private/vacancies") if os.environ.get("HH_AGENT_INBOX_ENABLED", "").lower() in {"true", "1"} else None,
    )
    inbox.add_argument("--no-inbox", dest="inbox_dir", action="store_const", const=None, help="Отключить импорт из папки")
    p_srv.add_argument("--daily-backup-dir", type=Path, default=os.getenv("HH_AGENT_DAILY_BACKUP_DIR") or None,
                       help="Отдельная папка для семи ежедневных копий")
    p_srv.add_argument("--tool-profile", choices=tuple(TOOL_PROFILES), default="full")
    p_srv.set_defaults(func=_cmd_serve)

    p_bot = sub.add_parser("bot-telegram", help="Запустить интерактивный Telegram HITL-бот (команды + пересылка постов)")
    p_bot.add_argument("--policy", default=LOCAL_POLICY_PATH)
    p_bot.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_bot.add_argument("--db", default="outputs/hh_agent.db")
    p_bot.add_argument("--review-dir", default="outputs/review_queue")
    p_bot.add_argument("--llm-mode", choices=("auto", "heuristic", "openai_compat"), default="auto")
    p_bot.add_argument("--poll-interval", type=float, default=2.0)
    p_bot.set_defaults(func=_cmd_bot_telegram)

    p_gap = sub.add_parser("career-gap", help="Направленный граф навыков: единственный навык, открывающий максимум вакансий")
    p_gap.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_gap.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_gap.add_argument("--db")
    p_gap.add_argument(
        "--demand-weights",
        action="store_true",
        help="Применить эвристические веса агентского спроса (mcp, a2a, rag, llm-agents, orchestration)",
    )
    p_gap.set_defaults(func=_cmd_career_gap)

    p_mp = sub.add_parser("market-pulse", help="Рыночные квартили ЗП (net RUB, календарный МРОТ (28 935 ₽ с 01.01.2027, 357-ФЗ, 27 093 ₽ в 2026 году), fork_span) и пульс воронки")
    p_mp.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_mp.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_mp.add_argument("--db")
    p_mp.add_argument("--days", type=int, default=30)
    p_mp.set_defaults(func=_cmd_market_pulse)

    p_cmp = sub.add_parser("compare-offers", help="6-мерный A–F scorecard и сравнение вакансий с neighbor_edge")
    p_cmp.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_cmp.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_cmp.add_argument("--relocation-ready", action="store_true")
    p_cmp.add_argument("--now", default=FIXTURE_TIME)
    p_cmp.set_defaults(func=_cmd_compare_offers)

    p_pp = sub.add_parser("prompt-preview", help="Предпросмотр очищенного текста model_text перед вызовом внешней LLM (152-ФЗ)")
    pp_grp = p_pp.add_mutually_exclusive_group(required=True)
    pp_grp.add_argument("--text")
    pp_grp.add_argument("--file")
    p_pp.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_pp.set_defaults(func=_cmd_prompt_preview)

    p_exp = sub.add_parser("express", help="Единый 1-проходный экспресс-разбор вакансии (скор, ИИ hh, ATS, флаги, письмо)")
    exp_grp = p_exp.add_mutually_exclusive_group(required=True)
    exp_grp.add_argument("--vacancy-id", help="ID вакансии из файла --vacancies")
    exp_grp.add_argument("--vacancy-file", help="Путь к текстовому файлу с описанием вакансии")
    p_exp.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_exp.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_exp.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_exp.add_argument("--resume-id")
    p_exp.add_argument("--compact", action="store_true", help="Краткая сводка без полного текста письма и подробных отчётов")
    p_exp.add_argument("--now", default=FIXTURE_TIME)
    p_exp.set_defaults(func=_cmd_express)

    p_cvh = sub.add_parser(
        "check-vacancy-html",
        help="Проверить открытость HTML-страницы hh.ru по schema.org/JobPosting validThrough (код 4 = закрыта)",
    )
    p_cvh.add_argument("--file", required=True, help="Путь к сохранённому HTML вакансии hh.ru")
    p_cvh.add_argument("--now")
    p_cvh.set_defaults(func=_cmd_check_vacancy_html)

    p_ca = sub.add_parser("connect-agents", help="Автоподключение Antigravity и Codex CLI к живому MCP в 1 шаг")
    p_ca.add_argument("--client", choices=("all", "codex", "antigravity"), default="all",
                      help="Настроить только выбранный клиент. По умолчанию проверяются оба.")
    p_ca.add_argument("--url", default=os.environ.get("HH_AGENT_MCP_URL", "http://127.0.0.1:8787/mcp"))
    p_ca.add_argument("--env-file", default=os.environ.get("HH_AGENT_ENV_FILE", ".env"))
    p_ca.add_argument("--antigravity-config")
    p_ca.add_argument("--codex-config")
    p_ca.add_argument("--dry-run", action="store_true")
    p_ca.add_argument("--no-probe", action="store_true")
    p_ca.set_defaults(func=_cmd_connect_agents)

    p_os = sub.add_parser("hh-oauth-status", help="Статус подключения официального OAuth 2.0 hh.ru (без секретов)")
    p_os.add_argument("--policy", default=LOCAL_POLICY_PATH)
    p_os.set_defaults(func=_cmd_hh_oauth_status)

    p_ou = sub.add_parser("hh-oauth-url", help="Сгенерировать официальную ссылку авторизации OAuth 2.0 hh.ru")
    p_ou.add_argument("--policy", default=LOCAL_POLICY_PATH)
    p_ou.set_defaults(func=_cmd_hh_oauth_url)

    p_ap = sub.add_parser("autopilot", help="Автономный цикл поиска, оценки и подготовки откликов по официальному API hh.ru")
    p_ap.add_argument("--query", action="append", default=[])
    p_ap.add_argument("--area", default="1")
    p_ap.add_argument("--per-page", type=int, default=10)
    p_ap.add_argument("--hydrate", type=int, default=5)
    p_ap.add_argument("--interval-min", type=int, default=60)
    p_ap.add_argument("--once", action="store_true")
    p_ap.add_argument("--max-cycles", type=int)
    p_ap.add_argument("--policy", default=LOCAL_POLICY_PATH)
    p_ap.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_ap.add_argument("--db", default="outputs/hh_agent.db")
    p_ap.add_argument("--review-dir", default="outputs/review_queue")
    p_ap.add_argument("--llm-mode", choices=("auto", "heuristic", "openai_compat"), default="auto")
    p_ap.set_defaults(func=_cmd_autopilot)

    p_mrg = sub.add_parser("merge-resumes", help="Объединить 2+ резюме в единый Master Fact Ledger без потери слотов")
    p_mrg.add_argument("--files", nargs="+", required=True, help="Пути к исходным резюме (.docx, .json, .md, .txt)")
    p_mrg.add_argument("--include-current", action="store_true", help="Включить текущий --out профиль в слияние")
    p_mrg.add_argument("--out", default=LOCAL_PROFILE_PATH)
    p_mrg.add_argument("--candidate-id", default="cand_local_001")
    mrg_mode = p_mrg.add_mutually_exclusive_group()
    mrg_mode.add_argument("--preview", action="store_true")
    mrg_mode.add_argument("--confirm", metavar="REVISION")
    p_mrg.set_defaults(func=_cmd_merge_resumes)

    p_cf = sub.add_parser("coach-facts", help="CAR/STAR разбор силы формулировок и личной роли в профиле (без фабрикации)")
    p_cf.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_cf.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_cf.add_argument("--vacancy-id")
    p_cf.set_defaults(func=_cmd_coach_facts)

    p_va = sub.add_parser("verify-ats", help="Круговая проверка читаемости одноколоночного .docx и фильтрации контактов для ATS")
    p_va.add_argument("--vacancy-id", default="osint_fintech_fresh")
    p_va.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_va.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_va.add_argument("--contact-scope", help="Разрешённые каналы контактов через запятую (например email)")
    p_va.add_argument("--now", default=FIXTURE_TIME)
    p_va.set_defaults(func=_cmd_verify_ats)

    p_a2a = sub.add_parser(
        "a2a-handshake",
        help="Zero-PII двустороннее рукопожатие Agent-to-Agent (A2A) и сводка Morning Brief для облачных агентов",
    )
    p_a2a.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_a2a.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_a2a.add_argument("--inquiry-file", help="JSON-файл запроса возможностей от агента работодателя")
    p_a2a.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_a2a.add_argument("--vacancy-id", help="Оценить конкретную вакансию из --vacancies как A2A-запрос")
    p_a2a.add_argument("--challenge-nonce", default="nonce_2027_a2a_handshake_01")
    p_a2a.add_argument("--morning-brief", action="store_true", help="Построить пакетную сводку Morning Brief по всем вакансиям")
    p_a2a.add_argument("--now", default=FIXTURE_TIME)
    p_a2a.set_defaults(func=_cmd_a2a_handshake)

    p_cac = sub.add_parser(
        "cloud-agent-config",
        help="Сгенерировать Zero-Secret манифест управления для Claude Duet, OpenAI Dots, Meta Muse и xAI Grok Bot",
    )
    p_cac.add_argument(
        "--platform",
        choices=("claude-duet", "openai-dots", "meta-muse", "xai-grok-bot", "vps-mcp", "all"),
        default="all",
    )
    p_cac.add_argument("--mcp-url", default="http://127.0.0.1:8787/mcp")
    p_cac.add_argument("--inbox-dir", default="data/private/vacancies")
    p_cac.set_defaults(func=_cmd_cloud_agent_config)

    p_cos = sub.add_parser(
        "career-os",
        help="Снимок Personal Career OS: жизненный режим карьеры, здоровье фактов, рычаг навыков и A2A Morning Brief",
    )
    p_cos.add_argument(
        "--mode",
        choices=[m.value for m in CareerLifecycleMode],
        default=CareerLifecycleMode.ACTIVE_PRECISION.value,
    )
    p_cos.add_argument("--current-net-rub", type=int, help="Текущий чистый доход на руки для расчёта порога апгрейда")
    p_cos.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_cos.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_cos.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_cos.add_argument("--now", default=FIXTURE_TIME)
    p_cos.set_defaults(func=_cmd_career_os)

    p_be = sub.add_parser(
        "blind-eval",
        help="Слепая разметка двумя рецензентами, согласование kappa и выбор порядка по профессиям (C1/C2/C4)",
    )
    be_sub = p_be.add_subparsers(dest="blind_eval_command", required=True)

    p_be_exp = be_sub.add_parser("export", help="Экспортировать обезличенную анкету без баллов программы")
    p_be_exp.add_argument("--bundle", required=True)
    p_be_exp.add_argument("--reviewer", required=True)
    p_be_exp.add_argument("--out", required=True)
    p_be_exp.add_argument("--seed", type=int, default=2026)
    p_be_exp.set_defaults(func=_cmd_blind_eval_export)

    p_be_rec = be_sub.add_parser("reconcile", help="Сверить листы двух рецензентов и применить арбитраж")
    p_be_rec.add_argument("--bundle", required=True)
    p_be_rec.add_argument("--sheet-a", required=True)
    p_be_rec.add_argument("--sheet-b", required=True)
    p_be_rec.add_argument("--adjudications")
    p_be_rec.add_argument("--out", required=True)
    p_be_rec.set_defaults(func=_cmd_blind_eval_reconcile)

    p_be_eval = be_sub.add_parser("evaluate", help="Оценить стратегии после согласования разметки (правило C4)")
    p_be_eval.add_argument("--bundle", required=True)
    p_be_eval.add_argument("--labels", required=True)
    p_be_eval.add_argument("--policy", default=DEFAULT_POLICY_PATH if Path(DEFAULT_POLICY_PATH).is_file() else None)
    p_be_eval.add_argument("--k", type=int, default=5)
    p_be_eval.add_argument("--min-profiles", type=int, default=2)
    p_be_eval.add_argument("--now", default=FIXTURE_TIME)
    p_be_eval.add_argument("--out")
    p_be_eval.set_defaults(func=_cmd_blind_eval_evaluate)

    p_sb = sub.add_parser("story-bank", help="Накопительный STAR+R банк историй (Zero-Fabrication, draft-only)")
    p_sb.add_argument("story_action", choices=("list", "add", "adapt"))
    p_sb.add_argument("question", nargs="?")
    p_sb.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_sb.add_argument("--db", default=DEFAULT_DEMO_DB_PATH)
    p_sb.add_argument("--fact-ids", help="Список fact_id через запятую")
    p_sb.add_argument("--reflection", default="")
    p_sb.add_argument("--allow-self-declared", action="store_true")
    p_sb.set_defaults(func=_cmd_story_bank)

    p_fu = sub.add_parser("followup", help="График follow-up (3/7/14 дней) и черновики без отправки")
    p_fu.add_argument("followup_action", choices=("schedule", "draft"))
    p_fu.add_argument("--vacancy-id", required=True)
    p_fu.add_argument("--db", default=DEFAULT_DEMO_DB_PATH)
    p_fu.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_fu.add_argument("--stage-override", choices=("OFFER_STAGE",))
    p_fu.add_argument("--now", default=FIXTURE_TIME)
    p_fu.set_defaults(func=_cmd_followup)

    p_rep = sub.add_parser("reply", help="Детерминированная классификация ответа работодателя (HITL)")
    p_rep_sub = p_rep.add_subparsers(dest="reply_action", required=True)
    p_rep_cls = p_rep_sub.add_parser("classify")
    p_rep_cls.add_argument("--vacancy-id", required=True)
    p_rep_cls.add_argument("--text", required=True)
    p_rep_cls.add_argument("--db", default=DEFAULT_DEMO_DB_PATH)
    p_rep_cls.add_argument("--days-silent", type=int)
    p_rep_cls.set_defaults(func=_cmd_reply)

    p_gj = sub.add_parser("ghost-jobs", help="Поиск переопубликаций и зависших вакансий (advisory)")
    p_gj_sub = p_gj.add_subparsers(dest="ghost_action", required=True)
    p_gj_scan = p_gj_sub.add_parser("scan")
    p_gj_scan.add_argument("--db")
    p_gj_scan.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_gj_scan.add_argument("--now", default=FIXTURE_TIME)
    p_gj_scan.set_defaults(func=_cmd_ghost_jobs)

    p_off = sub.add_parser("offer", help="Разбор формулировок договора и расчёт Salary Gap (без юрсовета)")
    p_off_sub = p_off.add_subparsers(dest="offer_action", required=True)
    p_off_read = p_off_sub.add_parser("read")
    p_off_read.add_argument("--file", required=True)
    p_off_read.set_defaults(func=_cmd_offer)
    p_off_gap = p_off_sub.add_parser("salary-gap")
    p_off_gap.add_argument("--desired", type=int, required=True)
    p_off_gap.add_argument("--offered", type=int, required=True)
    p_off_gap.add_argument("--advertised", type=int)
    p_off_gap.add_argument("--competing", type=int)
    p_off_gap.add_argument("--currency", default="RUR")
    p_off_gap.add_argument("--gross", action="store_true")
    p_off_gap.add_argument("--different-market", action="store_true")
    p_off_gap.add_argument("--contract-file")
    p_off_gap.set_defaults(func=_cmd_offer)

    p_feed = sub.add_parser("import-career-feed", help="Локальный импорт JSON/CSV фидов карьерных страниц без OAuth")
    p_feed.add_argument("--input", required=True)
    p_feed.add_argument("--db")
    p_feed.add_argument("--out-inbox-dir")
    p_feed.add_argument("--max-age-days", type=int, default=30)
    p_feed.add_argument("--now")
    p_feed.set_defaults(func=_cmd_import_career_feed)

    p_sg = sub.add_parser("screening-gaps", help="Отчёт о требованиях без фактической опоры в резюме (без генерации ответов)")
    p_sg.add_argument("--vacancy-id")
    p_sg.add_argument("--vacancy-file")
    p_sg.add_argument("--db", default=DEFAULT_DEMO_DB_PATH)
    p_sg.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_sg.set_defaults(func=_cmd_screening_gaps)

    p_cred = sub.add_parser(
        "import-credentials",
        help="Локальный импорт подтверждений навыков (ЭТК/Госуслуги/hh.ru/W3C VC) в профиль без сети",
    )
    p_cred.add_argument("--input", required=True, help="Путь к локальному .json или .csv файлу подтверждений")
    p_cred.add_argument("--profile", default=LOCAL_PROFILE_PATH, help="Путь к профилю кандидата")
    p_cred.add_argument("--upgrade-matching-facts", action="store_true", help="Повысить verification_status совпадающих фактов")
    p_cred.add_argument("--now")
    cred_mode = p_cred.add_mutually_exclusive_group()
    cred_mode.add_argument("--preview", action="store_true", help="Предпросмотр без записи профиля (возвращает revision)")
    cred_mode.add_argument("--confirm", metavar="REVISION", help="Подтвердить запись профиля по полученной revision")
    p_cred.set_defaults(func=_cmd_import_credentials)

    p_ov = sub.add_parser(
        "export-oversight-log",
        help="Выгрузить обезличенный журнал человеческого контроля (структурный ориентир EU AI Act Art. 14)",
    )
    p_ov.add_argument("--db", default=DEFAULT_DEMO_DB_PATH, help="Путь к SQLite-базе")
    p_ov.add_argument("--out", help="Необязательный путь для сохранения JSON-отчёта")
    p_ov.set_defaults(func=_cmd_export_oversight_log)

    p_mon = sub.add_parser(
        "monetization-plan",
        help="Каталог 7 каналов Open-Core монетизации, юнит-экономика (симуляция) и ROI консультанта",
    )
    p_mon.add_argument("--oss-users", type=int, default=1000)
    p_mon.add_argument("--consultant-seats", type=int, default=15)
    p_mon.add_argument("--clients-per-month", type=int, default=12)
    p_mon.add_argument("--hourly-rate-rub", type=int, default=3500)
    p_mon.set_defaults(func=_cmd_monetization_plan)

    p_ent = sub.add_parser(
        "verify-entitlement",
        help="Автономная проверка подписанной лицензии Ed25519/JCS без сетевых вызовов",
    )
    p_ent.add_argument("--file", required=True, help="Путь к JSON-файлу лицензии")
    p_ent.add_argument("--public-key-hex", required=True, help="Доверенный 32-байтовый публичный ключ Ed25519 (hex)")
    p_ent.add_argument("--now", help="Необязательное время проверки ISO-8601")
    p_ent.set_defaults(func=_cmd_verify_entitlement)

    p_dos = sub.add_parser(
        "consultant-dossier",
        help="Сгенерировать печатное white-label HTML-досье по вакансии со строгим CSP",
    )
    p_dos.add_argument("--profile", required=True, help="Путь к профилю кандидата")
    p_dos.add_argument("--out", required=True, help="Путь для сохранения HTML-досье")
    p_dos.add_argument("--vacancy-file", help="JSON-файл одной вакансии")
    p_dos.add_argument("--vacancy-id", help="ID вакансии в SQLite-базе")
    p_dos.add_argument("--db", default=DEFAULT_DEMO_DB_PATH, help="Путь к SQLite-базе")
    p_dos.add_argument("--brand", default="hh-agent Career Advisory", help="Название бренда консультанта")
    p_dos.add_argument("--note", default="", help="Краткий комментарий консультанта")
    p_dos.add_argument("--no-letter", action="store_true", help="Не включать черновик сопроводительного письма")
    p_dos.set_defaults(func=_cmd_consultant_dossier)

    return parser


def _cmd_import_career_feed(args: argparse.Namespace) -> int:
    out_inbox = Path(args.out_inbox_dir) if args.out_inbox_dir else None
    ref_now = parse_iso_dt(args.now) if args.now else None
    if args.db:
        with SQLiteStateRepository(args.db) as repo:
            report = import_career_feed(
                Path(args.input),
                repository=repo,
                out_inbox_dir=out_inbox,
                max_age_days=args.max_age_days,
                now=ref_now,
            )
    else:
        report = import_career_feed(
            Path(args.input),
            out_inbox_dir=out_inbox,
            max_age_days=args.max_age_days,
            now=ref_now,
        )
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0


def _cmd_screening_gaps(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancy = None
    if args.vacancy_file:
        raw = load_json(args.vacancy_file)
        vacancy = vacancy_from_dict(raw)
    elif args.vacancy_id and args.db:
        with SQLiteStateRepository(args.db) as repo:
            vacancy = repo.get_vacancy(args.vacancy_id)
    if vacancy is None:
        raise ConfigValidationError("Укажите --vacancy-file или существующий --vacancy-id в --db")
    report = build_screening_gap_report(vacancy, profile)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _cmd_import_credentials(args: argparse.Namespace) -> int:
    source = Path(args.input)
    target = Path(args.profile)
    before = file_revision(target)
    if before is None:
        raise ConfigValidationError(f"Профиль не найден: {target}")
    src_rev = file_revision(source)
    if src_rev is None:
        raise ConfigValidationError(f"Файл сертификатов не найден: {source}")
    profile = load_candidate_profile(target)
    ref_now = parse_iso_dt(args.now) if args.now else None
    updated, report = import_credentials_to_profile(
        profile,
        source,
        upgrade_matching_facts=bool(args.upgrade_matching_facts),
        now=ref_now,
    )
    if file_revision(source) != src_rev or file_revision(target) != before:
        raise ValueError("Профиль или файл сертификатов изменился во время чтения. Повторите --preview.")
    revision = hashlib.sha256(
        json.dumps(
            {
                "before": before,
                "source": src_rev,
                "upgrade_matching_facts": bool(args.upgrade_matching_facts),
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    payload: dict[str, object] = {
        "preview": bool(args.preview),
        "revision": revision,
        "report": report.to_dict(),
    }
    if args.preview:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.confirm != revision:
        raise ValueError("Для сохранения подтверждений в профиль выполните --preview, затем укажите --confirm REVISION.")
    save_profile_json(updated, target, expected_revision=before)
    payload["saved"] = True
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_export_oversight_log(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        events = repo.list_merkle_events()
        merkle_root, _ = repo.get_audit_merkle_root()
    payload = build_human_oversight_log(events, merkle_root_hex=merkle_root)
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


def _cmd_monetization_plan(args: argparse.Namespace) -> int:
    payload = build_monetization_overview(
        monthly_active_oss_users=args.oss_users,
        consultant_seats=args.consultant_seats,
        clients_per_month=args.clients_per_month,
        consultant_hourly_rate_rub=args.hourly_rate_rub,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_verify_entitlement(args: argparse.Namespace) -> int:
    ent_path = Path(args.file)
    if not ent_path.is_file():
        raise ConfigValidationError(f"Файл лицензии не найден: {ent_path}")
    raw_bytes = ent_path.read_bytes()
    if not raw_bytes or len(raw_bytes) > 65_536 or b"\x00" in raw_bytes:
        raise ValueError("Файл лицензии пуст, содержит NUL-байты или превышает 64 КиБ")
    token = json.loads(raw_bytes.decode("utf-8"))
    ref_now = parse_iso_dt(args.now) if args.now else None
    result = verify_commercial_entitlement(
        token,
        trusted_public_keys_hex=(args.public_key_hex,),
        now=ref_now,
    )
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0 if result.valid else 2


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
    out_path.write_text(html_text, encoding="utf-8")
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
