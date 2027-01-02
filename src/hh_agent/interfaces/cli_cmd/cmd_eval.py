"""Подкоманды оценки качества, бенчмарков, слепой разметки и аудита."""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import sys
from pathlib import Path

from hh_agent import __version__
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
from hh_agent.application.draft_review import build_screening_gap_report
from hh_agent.application.freshness import UnifiedProfileAuditor
from hh_agent.application.online_quota import ActionableRecourseEngine
from hh_agent.application.precision_strategy import (
    FunnelDiagnosticsEngine,
    PrecisionPortfolioPlanner,
    SearchRegime,
)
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
from hh_agent.application.search_lab import compare_search
from hh_agent.domain.errors import ConfigValidationError
from hh_agent.domain.models import ApplicationPolicy, BanditArmStats, CandidateProfile, parse_iso_dt, utc_now
from hh_agent.infrastructure.hh_api_adapter import FixtureVacancySource
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import (
    candidate_profile_from_dict,
    load_candidate_profile,
    load_json,
    load_policy,
    vacancy_from_dict,
)
from hh_agent.infrastructure.runtime_config import import_resume_text_to_profile
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.safety import verify_application_package

from ..attestation_export import build_human_oversight_log, build_in_toto_statement, render_sarif_json
from .common import FIXTURE_TIME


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

def _cmd_verify_consistency(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        chain_ok, chain_cnt_or_id, chain_reason, merkle_hex, tree_size = repo.verify_audit_and_merkle()
        cons_ok, mismatches = repo.verify_state_event_consistency()
        _ = merkle_hex, tree_size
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

def _cmd_export_oversight_log(args: argparse.Namespace) -> int:
    from hh_agent.safety.jcs_merkle import build_journal_merkle

    with SQLiteStateRepository(args.db) as repo:
        events = repo.list_merkle_events()
    merkle_root, _ = build_journal_merkle(events)
    payload = build_human_oversight_log(events, merkle_root_hex=merkle_root)
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0
