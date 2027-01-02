"""Сборка статического сайта hh-agent из учебных данных.

    python scripts/build_site.py --out _site

Каждая цифра и демонстрационный артефакт вычисляются напрямую из кода текущего
коммита на учебных данных из `data/fixtures/` и `tests/selection_cases.json`.
Неизвестный или незаполненный плейсхолдер `{{key}}` аварийно завершает сборку.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import html
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
for source in (SRC, ROOT / "scripts"):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

from check_mutations import CASES as MUTATION_CASES  # noqa: E402
from check_offline import check_examples  # noqa: E402

from hh_agent import __version__  # noqa: E402
from hh_agent.application.a2a_protocol import (  # noqa: E402
    build_cloud_agent_profile,
    evaluate_bilateral_zopa,
)
from hh_agent.application.career_os import (  # noqa: E402
    CareerLifecycleMode,
    evaluate_personal_career_os,
)
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator  # noqa: E402
from hh_agent.application.filters import Tier0Filter  # noqa: E402
from hh_agent.application.freshness import UnifiedProfileAuditor  # noqa: E402
from hh_agent.application.hh_engine_twin import HH8ReaderDigitalTwin  # noqa: E402
from hh_agent.application.interview_prep import InterviewPrepEngine  # noqa: E402
from hh_agent.application.market_intelligence import compute_sector_arbitrage  # noqa: E402
from hh_agent.application.mirror_judge import MirrorHHJudge  # noqa: E402
from hh_agent.application.monetization import build_monetization_overview  # noqa: E402
from hh_agent.application.pipeline import ApplicationPipeline  # noqa: E402
from hh_agent.application.precision_strategy import FunnelDiagnosticsEngine, StrategySimulator  # noqa: E402
from hh_agent.application.radar_tools import KanbanTrackerEngine  # noqa: E402
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter  # noqa: E402
from hh_agent.application.sandbox_eval import (  # noqa: E402
    HOLDOUT_DATASET_JCS_SHA256,
    HOLDOUT_DATASET_SHA256,
    HOLDOUT_PREREGISTERED_CONFIG,
    HOLDOUT_PREREGISTERED_PARAMS,
    SandboxConfig,
    SandboxEvaluator,
    SandboxItem,
    compute_holdout_jcs_sha256,
    compute_paired_power_sample_size,
    compute_tost_equivalence,
    verify_holdout_bytes,
)
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer  # noqa: E402
from hh_agent.application.search_lab import compare_search  # noqa: E402
from hh_agent.domain.models import ApplicationPolicy, ExecutionMode  # noqa: E402
from hh_agent.domain.salary_tax import mrot_info_for_date  # noqa: E402
from hh_agent.infrastructure.hh_api_adapter import FixtureVacancySource, hh_api_access_advisory  # noqa: E402
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider, classify_model_provenance  # noqa: E402
from hh_agent.infrastructure.loaders import (  # noqa: E402
    load_candidate_profile,
    load_json,
    load_policy,
    vacancy_from_dict,
)
from hh_agent.infrastructure.runtime_config import import_resume_text_to_profile  # noqa: E402
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository  # noqa: E402
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter  # noqa: E402
from hh_agent.interfaces.attestation_export import build_human_oversight_log, build_sarif_report  # noqa: E402
from hh_agent.interfaces.mcp_server import MCPToolRegistry  # noqa: E402
from hh_agent.interfaces.protocol_2027 import build_a2a_agent_card, build_vc_claim_bundle  # noqa: E402

SITE_URL = "https://konkovdv.github.io/hh-agent/"
REPO_URL = "https://github.com/KonkovDV/hh-agent"
SITE_SRC = ROOT / "site"
REF_NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)
PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-z0-9_]+)\s*\}\}")
CLAIM_ROW_RE = re.compile(r"^\|\s*\*\*C-\d+\*\*", re.MULTILINE)


def _count_pytest_functions() -> int:
    total = 0
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                total += 1
    return total


def _fill_template(template: str, values: dict[str, str], where: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise SystemExit(f"{where}: неизвестный плейсхолдер {{{{{key}}}}}")
        return values[key]

    rendered = PLACEHOLDER_RE.sub(_replace, template)
    if "{{" in rendered:
        raise SystemExit(f"{where}: обнаружен незаменённый или сломанный плейсхолдер")
    return rendered


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _strategy_rows_html(results: list[Any]) -> str:
    rows: list[str] = []
    for item in results:
        cls = ' class="row-highlight"' if item.strategy_name == "precision_first_18" else ""
        rows.append(
            f"<tr{cls}>"
            f'<td class="mono">{html.escape(item.strategy_name)}</td>'
            f'<td class="mono">{item.daily_volume}</td>'
            f'<td class="mono">{item.total_applications}</td>'
            f'<td class="mono">{item.expected_invites_attended:.1f}</td>'
            f'<td class="mono">{item.avg_invite_rate * 100:.1f}%</td>'
            f'<td class="mono">{item.expected_quality_offers:.3f}</td>'
            f'<td class="mono">{item.survival_probability * 100:.1f}%</td>'
            f'<td class="mono">{item.burned_employers:.1f}</td>'
            f'<td class="mono">{item.net_career_utility:.2f}</td>'
            f"</tr>"
        )
    return "\n                ".join(rows)


def _training_examples() -> dict[str, Any]:
    """Build only the public fields of the synthetic examples, without reading a user's profile."""
    cases = load_json(ROOT / "tests" / "selection_cases.json")
    by_id = {c["id"]: c for c in cases["cases"]}
    profile = import_resume_text_to_profile(cases["profiles"]["base"])
    judge = MirrorHHJudge(LocalHeuristicLLMProvider(), ApplicationPolicy())
    results: dict[str, Any] = {}
    for key in ("degree_required", "degree_desirable", "no_degree_needed", "base"):
        case = by_id[key]
        vacancy = vacancy_from_dict({
            "vacancy_id": key, "employer_id": "sample", "employer_name": "Учебная компания",
            "title": "Python-разработчик", "description": case["description"], "area": "Москва",
            "published_at": REF_NOW.isoformat(),
        })
        report = judge.evaluate(vacancy, profile.resume_slots[0], profile)
        if key == "base":
            engine = InterviewPrepEngine()
            pack = engine.build_prep_pack(vacancy, profile, judge_report=report)
            question = next(q for q in pack.mock_questions if "postgres" in q.topic.lower())
            results["answers"] = []
            for answer in cases["answers"]:
                feedback = engine.evaluate_mock_answer(question, answer, profile, slot=profile.resume_slots[0])
                results["answers"].append({
                    "answer": answer, "score": feedback["score_10"], "criteria": feedback["strengths"],
                    "follow_up": feedback["follow_up"],
                })
        else:
            outcome = "QUALIFICATION_UNKNOWN" if report.deterministic_score is None else report.bucket.value
            if outcome != case["expected"]:
                raise ValueError(f"Пересмотрите описание учебного примера {key}: получено {outcome}")
            results[key] = {
                "requirement": case["description"], "outcome": outcome, "score": report.deterministic_score,
            }
    return results


def _sandbox(name: str, profile: Any) -> dict[str, Any]:
    raw = load_json(ROOT / "data" / "fixtures" / name)
    items = [SandboxItem(vacancy=vacancy_from_dict(row["vacancy"]), ground_truth_outcome=row["ground_truth_outcome"])
             for row in raw]
    comparison = SandboxEvaluator(llm_factory=LocalHeuristicLLMProvider).compare(
        SandboxConfig("baseline", ApplicationPolicy(min_salary_rub=0, min_tier1_score=0.05), False, False),
        SandboxConfig("tuned", ApplicationPolicy(min_salary_rub=160_000, min_tier1_score=0.35), True, True),
        items, profile, k=5, now=REF_NOW,
    )
    return {
        "n": len(items), "k": 5,
        "baseline_ndcg_at_5": round(comparison.baseline.ndcg_at_k, 3),
        "tuned_ndcg_at_5": round(comparison.tuned.ndcg_at_k, 3),
        "token_savings_pct": round(comparison.tuned.token_savings_ratio * 100, 1),
    }


def _holdout_eval(profile: Any) -> dict[str, Any]:
    path = ROOT / "data" / "fixtures" / "holdout_multidomain.json"
    raw_bytes = path.read_bytes()
    dataset_sha256 = verify_holdout_bytes(raw_bytes, expected_sha256=HOLDOUT_DATASET_SHA256)
    dataset_jcs_sha256 = compute_holdout_jcs_sha256(raw_bytes)
    if dataset_jcs_sha256 != HOLDOUT_DATASET_JCS_SHA256:
        raise ValueError("HOLDOUT_JCS_SHA256_MISMATCH")
    raw = json.loads(raw_bytes.decode("utf-8"))
    items = [
        SandboxItem(
            vacancy=vacancy_from_dict(row["vacancy"]),
            ground_truth_outcome=row["ground_truth_outcome"],
            domain=str(row.get("domain", "")),
            mixed_domain_flag=bool(row.get("mixed_domain_flag", False)),
        )
        for row in raw
    ]
    evaluator = SandboxEvaluator(llm_factory=LocalHeuristicLLMProvider)
    filtered_cfg = SandboxConfig(
        name="filtered_tier1",
        policy=ApplicationPolicy(min_salary_rub=160_000, min_tier1_score=0.35),
        use_tier1_gate=True,
        use_mirror_judge=False,
        reorder_by_requirements=False,
    )
    unguarded_cfg = SandboxConfig(
        name="tuned_cascade_judge",
        policy=ApplicationPolicy(min_salary_rub=160_000, min_tier1_score=0.35),
        use_tier1_gate=True,
        use_mirror_judge=True,
        reorder_by_requirements=True,
        min_criteria_for_reorder=0,
    )
    filt = evaluator.evaluate_config(filtered_cfg, items, profile, k=5, now=REF_NOW)
    ung = evaluator.evaluate_config(unguarded_cfg, items, profile, k=5, now=REF_NOW)
    sel = evaluator.evaluate_config(HOLDOUT_PREREGISTERED_CONFIG, items, profile, k=5, now=REF_NOW)
    diffs = [s - f for s, f in zip(sel.per_item_gains, filt.per_item_gains, strict=True)]
    tost = compute_tost_equivalence(diffs, margin=0.02, alpha=0.05)
    filt_mean = sum(filt.per_item_gains) / max(1, len(filt.per_item_gains))
    filt_var = sum((g - filt_mean) ** 2 for g in filt.per_item_gains) / max(1, len(filt.per_item_gains) - 1)
    power = compute_paired_power_sample_size(max(1e-6, filt_var**0.5), 0.10, alpha=0.05, power=0.80)
    return {
        "data_origin": "synthetic_preregistered_holdout",
        "n": len(items),
        "k": 5,
        "dataset_sha256": dataset_sha256,
        "dataset_jcs_sha256": dataset_jcs_sha256,
        "sha256_pinned_verified": True,
        "preregistered_params": dict(HOLDOUT_PREREGISTERED_PARAMS),
        "filtered_tier1_ndcg_at_5": round(filt.tie_averaged_ndcg, 4),
        "unguarded_ndcg_at_5": round(ung.tie_averaged_ndcg, 4),
        "selective_ndcg_at_5": round(sel.tie_averaged_ndcg, 4),
        "abstained_count": sel.abstained_count,
        "ranked_count": sel.ranked_count,
        "abstention_pct": round(sel.abstention_ratio * 100, 1),
        "batch_mixed_domain": sel.batch_mixed_domain,
        "tost_equivalence": dataclasses.asdict(tost),
        "power_analysis": dataclasses.asdict(power),
    }


def _run_pipeline_kanban_and_sarif(profile: Any) -> tuple[str, int, dict[str, Any], dict[str, Any]]:
    policy = ApplicationPolicy(mode=ExecutionMode.APPROVAL)
    vacancies = FixtureVacancySource(ROOT / "data" / "fixtures" / "sample_vacancies.json").fetch_vacancies()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        llm = LocalHeuristicLLMProvider()
        with SQLiteStateRepository(tmp_path / "site_demo.db") as repo:
            pipeline = ApplicationPipeline(
                policy=policy,
                repository=repo,
                submitter=HITLAssistedSubmitter(tmp_path / "review"),
                tier0_filter=Tier0Filter(policy),
                tier1_scorer=Tier1HybridScorer(),
                slot_selector=ResumeSlotSelector(policy.dilution_penalty_weight),
                judge=MirrorHHJudge(llm, policy),
                cover_letter_gen=CoverLetterGenerator(llm, AntiSlopLinter(policy)),
            )
            pipeline.run_batch(vacancies, profile, now=REF_NOW)
            records = repo.list_applications()
            by_state = repo.get_funnel_stats().get("by_state", {})
            events = repo.list_merkle_events()
            merkle_root, _ = repo.get_audit_merkle_root()

        kanban = KanbanTrackerEngine()
        board = kanban.build_board(records, now=REF_NOW)
        kanban_html = kanban.render_kanban_html(board)

        profile_findings = UnifiedProfileAuditor().audit(profile, now=REF_NOW)
        diagnostics = FunnelDiagnosticsEngine().diagnose(by_state)
        sarif = build_sarif_report(
            profile_findings=profile_findings,
            diagnostics=diagnostics,
            tool_version=__version__,
        )
        oversight_log = build_human_oversight_log(
            events,
            merkle_root_hex=merkle_root,
            code_version=__version__,
            generated_at=REF_NOW.isoformat(),
        )
        return kanban_html, board.total_cards, sarif, oversight_log


def build_site(out_dir: Path) -> dict[str, Any]:
    """Не перезаписывает посторонние файлы и не публикует их вместе с сайтом."""
    if out_dir.is_symlink() or out_dir.is_junction():
        raise ValueError(f"Каталог сайта не должен быть ссылкой: {out_dir}")
    out_dir = out_dir.resolve()
    previous_build = all((out_dir / name).is_file() for name in (".nojekyll", "evidence-summary.json"))
    if not previous_build and out_dir.exists() and any(out_dir.iterdir()):
        raise ValueError(f"Выберите пустой каталог для сборки: {out_dir}")
    with tempfile.TemporaryDirectory() as tmp:
        staged = Path(tmp)
        summary = _render_site(staged)
        for old in out_dir.rglob("*"):
            fresh = staged / old.relative_to(out_dir)
            if old.is_symlink() or old.is_junction() or not fresh.exists() or old.is_dir() != fresh.is_dir():
                raise ValueError(f"В каталоге сборки есть посторонний файл: {old}")
        shutil.copytree(staged, out_dir, dirs_exist_ok=True)
        return summary


def _render_site(out_dir: Path) -> dict[str, Any]:
    demo_dir = out_dir / "demo"
    assets_out = out_dir / "assets"
    demo_dir.mkdir(parents=True, exist_ok=True)
    assets_out.mkdir(parents=True, exist_ok=True)

    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    osint_vacs = FixtureVacancySource(ROOT / "data" / "fixtures" / "sample_vacancies_osint.json").fetch_vacancies()
    vac_by_id = {v.vacancy_id: v for v in osint_vacs}

    # 1. Digital Twin case runs
    twin = HH8ReaderDigitalTwin()
    fin_report = twin.evaluate(vac_by_id["osint_fintech_fresh"], profile, now=REF_NOW)
    bio_report = twin.evaluate(
        vac_by_id["osint_csp_bio"],
        profile,
        slot=profile.get_slot("res_bioinfo_dev"),
        now=REF_NOW,
    )
    _write_json(demo_dir / "hh-twin-fintech.json", dataclasses.asdict(fin_report))
    _write_json(demo_dir / "hh-twin-bio.json", dataclasses.asdict(bio_report))

    # 2. Zero-Fabrication ATS resume HTML
    ats_pkg = ZeroFabricationResumeAdapter().adapt(vac_by_id["osint_fintech_fresh"], profile, now=REF_NOW)
    (demo_dir / "resume-ats.html").write_text(ats_pkg.single_column_html, encoding="utf-8")

    # 3. Kanban HTML, SARIF 2.1.0 & Art. 14 oversight log from clean temp SQLite run
    kanban_html, kanban_cards, sarif_payload, oversight_log = _run_pipeline_kanban_and_sarif(profile)
    (demo_dir / "kanban-board.html").write_text(kanban_html, encoding="utf-8")
    _write_json(demo_dir / "audit.sarif.json", sarif_payload)
    _write_json(demo_dir / "oversight-log.json", oversight_log)

    mrot_2026_rub, mrot_2026_year = mrot_info_for_date(date(2026, 12, 31))
    mrot_2027_rub, mrot_2027_year = mrot_info_for_date(date(2027, 1, 1))
    readiness_2027 = {
        "schemaVersion": "hh-agent-readiness-2027/v1",
        "zeroPii": True,
        "dataOrigin": "synthetic_fixtures_and_policy_dates",
        "mrotSchedule": {
            "2026": {"year": mrot_2026_year, "gross_rub": mrot_2026_rub},
            "2027": {"year": mrot_2027_year, "gross_rub": mrot_2027_rub},
        },
        "activeMrot2027": {
            "year": mrot_2027_year,
            "gross_rub": mrot_2027_rub,
            "effective_since": "2027-01-01",
        },
        "hhApiPivot": hh_api_access_advisory(as_of=date(2027, 2, 8)),
        "sectorArbitrageDemo": compute_sector_arbitrage(osint_vacs, min_cell=2, as_of=REF_NOW),
        "modelProvenanceDemo": classify_model_provenance(None, "local_heuristic"),
    }
    _write_json(demo_dir / "readiness-2027.json", readiness_2027)
    monetization_plan = build_monetization_overview()
    _write_json(demo_dir / "monetization-plan.json", monetization_plan)

    # 4. Zero-PII A2A Agent Card + W3C VC 2.0 + Personal Career OS / Cloud Agents / Nash ZOPA
    policy = ApplicationPolicy()
    a2a_bundle = {
        "agentCard": build_a2a_agent_card(profile, policy),
        "verifiableCredentials": build_vc_claim_bundle(profile),
    }
    _write_json(demo_dir / "a2a-agent-card.json", a2a_bundle)

    career_modes = {
        mode.value: evaluate_personal_career_os(
            profile,
            osint_vacs,
            mode=mode,
            policy=policy,
            current_net_salary_rub=240_000,
            now=REF_NOW,
        )
        for mode in CareerLifecycleMode
    }
    cloud_profiles = {
        platform: build_cloud_agent_profile(
            platform,
            mcp_url="https://career.example.invalid/mcp",
        )
        for platform in ("claude-duet", "openai-dots", "meta-muse", "xai-grok-bot")
    }
    zopa_demo = evaluate_bilateral_zopa(
        candidate_min_net_rub=250_000,
        employer_from_amount=310_000,
        employer_to_amount=410_000,
        currency="RUR",
        gross=False,
        employer_id="emp_fintech_demo",
    )
    career_os_bundle = {
        "schemaVersion": "hh-agent-career-os-showcase/2027-v1",
        "zeroPii": True,
        "modes": career_modes,
        "cloudAgentProfiles": cloud_profiles,
        "bilateralZopaDemo": zopa_demo,
    }
    _write_json(demo_dir / "career-os.json", career_os_bundle)
    spence_val = float(
        career_modes["passive_radar"]["evidenceVaultHealth"]["spenceSignal"]["spenceSignalIndex"]
    )
    zopa_net_val = int(zopa_demo["settlementNetRub"] or 0)

    # 5. Precision-First strategy simulation & Sandbox evaluation
    strategy_results = StrategySimulator().compare_strategies(
        horizon_days=60,
        daily_relevant_supply=18,
        base_top_p=0.14,
    )
    _write_json(
        demo_dir / "strategy-sim.json",
        [dataclasses.asdict(item) for item in strategy_results],
    )

    sandbox = _sandbox("sandbox_dataset.json", profile)
    multidomain = _sandbox("sandbox_multidomain.json", profile)
    holdout = _holdout_eval(profile)
    _write_json(demo_dir / "holdout-eval.json", holdout)
    training = _training_examples()
    _write_json(demo_dir / "training.json", training)
    _write_json(demo_dir / "offers.json", check_examples())
    policy = load_policy(ROOT / "config" / "config.example.toml")
    comparison = compare_search(osint_vacs, profile, policy, now=REF_NOW)
    _write_json(demo_dir / "search-lab.json", comparison)

    # 6. Repo counts computed from checkout
    tests_count = _count_pytest_functions()
    mcp_tools_count = len(MCPToolRegistry().list_tools())
    docs_count = len([p for p in (ROOT / "docs").rglob("*.md") if p.name != "README.md"])
    claims_text = (ROOT / "CLAIMS_REGISTRY.md").read_text(encoding="utf-8")
    claims_count = len(CLAIM_ROW_RE.findall(claims_text))
    mutations_count = len(MUTATION_CASES)

    fin_top = fin_report.highest_leverage_actions[0]
    bio_top = bio_report.highest_leverage_actions[0]

    revision = os.environ.get("GITHUB_SHA", "")
    summary = {
        "source_revision": revision if re.fullmatch(r"[a-f0-9]{40}", revision) else None,
        "version": __version__,
        "repo_url": REPO_URL,
        "site_url": SITE_URL,
        "reference_time_utc": REF_NOW.isoformat(),
        "data_origin": "synthetic_fixtures_and_simulator",
        "tests_count": tests_count,
        "test_count_unit": "test_functions_before_parametrization",
        "mcp_tools_count": mcp_tools_count,
        "docs_count": docs_count,
        "claims_count": claims_count,
        "mutations_count": mutations_count,
        "sandbox": sandbox,
        "multidomain": multidomain,
        "holdout": {
            "n": holdout["n"],
            "dataset_sha256": holdout["dataset_sha256"],
            "dataset_jcs_sha256": holdout["dataset_jcs_sha256"],
            "sha256_pinned_verified": holdout["sha256_pinned_verified"],
            "filtered_tier1_ndcg_at_5": holdout["filtered_tier1_ndcg_at_5"],
            "unguarded_ndcg_at_5": holdout["unguarded_ndcg_at_5"],
            "selective_ndcg_at_5": holdout["selective_ndcg_at_5"],
            "abstention_pct": holdout["abstention_pct"],
            "tost_equivalent": holdout["tost_equivalence"]["equivalent"],
            "tost_informative_judge_test": holdout["tost_equivalence"]["informative_judge_test"],
            "tost_interpretation_code": holdout["tost_equivalence"]["interpretation_code"],
            "power_required_n": holdout["power_analysis"]["required_n"],
            "power_required_n_exact_t": holdout["power_analysis"]["required_n_exact_t"],
        },
        "ats_score_10": ats_pkg.ats_score.total_score_10,
        "kanban_cards": kanban_cards,
        "career_os": {
            "modes": sorted(career_modes.keys()),
            "cloud_agents": sorted(cloud_profiles.keys()),
            "spence_signal_index": spence_val,
            "zopa_settlement_net_rub": zopa_net_val,
        },
        "readiness_2027": {
            "mrot_2027_gross_rub": mrot_2027_rub,
            "api_pivot_date": "2027-02-08",
            "oversight_events": oversight_log["summary"]["oversight_events_count"],
        },
        "monetization": {
            "channels_count": monetization_plan["channels_count"],
            "oss_core_always_free": monetization_plan["oss_core_always_free"],
            "offline_ed25519_entitlements": monetization_plan["offline_ed25519_entitlements"],
            "data_origin": monetization_plan["data_origin"],
        },
        "hh_twin": {
            "osint_fintech_fresh": {
                "resume_id": fin_report.resume_id,
                "push": fin_report.push_survival_prob,
                "pull": fin_report.pull_survival_prob,
                "combined": fin_report.combined_survival_prob,
                "waves_matched": fin_report.reverse_deep_search.waves_matched,
                "budget_cliff": fin_report.reverse_deep_search.estimated_budget_cliff_survival,
                "weakest_link": fin_report.weakest_link,
                "top_leverage_reader": fin_top.reader_name,
                "top_leverage_delta": fin_top.delta_combined_survival,
            },
            "osint_csp_bio": {
                "resume_id": bio_report.resume_id,
                "push": bio_report.push_survival_prob,
                "pull": bio_report.pull_survival_prob,
                "combined": bio_report.combined_survival_prob,
                "hard_blockers": list(bio_report.reverse_deep_search.hard_blockers),
                "waves_matched": bio_report.reverse_deep_search.waves_matched,
                "budget_cliff": bio_report.reverse_deep_search.estimated_budget_cliff_survival,
                "weakest_link": bio_report.weakest_link,
                "top_leverage_reader": bio_top.reader_name,
                "top_leverage_delta": bio_top.delta_combined_survival,
            },
        },
    }
    from check_skill_budget import check_all_skills

    skills = check_all_skills()
    if not skills["ok"]:
        raise ValueError("Agent Skills failed safety checks")
    summary["skill_sha256"] = {
        item["skill"]: {"SKILL.md": item["sha256"], **{r["path"]: r["sha256"] for r in item["references"]}}
        for item in skills["skills"]
    }
    _write_json(out_dir / "evidence-summary.json", summary)

    replacements = {
        "version": __version__, "repo": REPO_URL, "site": SITE_URL,
        "tests_count": str(tests_count), "mcp_tools_count": str(mcp_tools_count),
        "claims_count": str(claims_count), "mutations_count": str(mutations_count), "kanban_cards": str(kanban_cards),
        "holdout_n": str(holdout["n"]),
        "holdout_filtered": f"{holdout['filtered_tier1_ndcg_at_5']:.3f}",
        "holdout_unguarded": f"{holdout['unguarded_ndcg_at_5']:.3f}",
        "holdout_selective": f"{holdout['selective_ndcg_at_5']:.3f}",
        "holdout_abstention": f"{holdout['abstention_pct']:.0f}%",
        "ats_score_10": f"{ats_pkg.ats_score.total_score_10:.2f}",
        "career_spence_index": f"{spence_val:.2f}",
        "zopa_settlement_net": f"{zopa_net_val:,}".replace(",", " "),
        "strategy_rows": _strategy_rows_html(strategy_results),
    }
    for prefix, dataset in (("primary", sandbox), ("mixed", multidomain)):
        replacements[f"{prefix}_n"] = str(dataset["n"])
        for method in ("baseline", "tuned"):
            replacements[f"{prefix}_{method}"] = f"{dataset[method + '_ndcg_at_5']:.3f}"
    for kind in ("degree_required", "degree_desirable", "no_degree_needed"):
        item = training[kind]
        replacements[kind] = html.escape(item["requirement"])
        replacements[f"{kind}_score"] = "—" if item["score"] is None else f"{100 * item['score']:.0f}/100"
    for key, answer in zip(("specific", "generic"), training["answers"], strict=True):
        replacements[f"{key}_answer"] = html.escape(answer["answer"])
        replacements[f"{key}_score"] = f"{answer['score']:g}"
        replacements[f"{key}_probe"] = html.escape(answer["follow_up"])
    translations = load_json(SITE_SRC / "copy.json")
    template = (SITE_SRC / "index.html").read_text(encoding="utf-8")
    for language, filename in (("ru", "index.html"), ("en", "en.html")):
        loc = {key: html.escape(pair[language]) for key, pair in translations.items()}
        if loc.keys() & replacements.keys():
            raise ValueError("Перевод заменяет вычисляемое значение")
        params = {**replacements, **loc, "lang": language, "canonical": SITE_URL + ("" if language == "ru" else filename)}
        (out_dir / filename).write_text(_fill_template(template, params, filename), encoding="utf-8")
    error_page = (SITE_SRC / "404.html").read_text(encoding="utf-8")
    (out_dir / "404.html").write_text(_fill_template(error_page, replacements, "404.html"), encoding="utf-8")
    try_page = (SITE_SRC / "try.html").read_text(encoding="utf-8")
    (out_dir / "try.html").write_text(_fill_template(try_page, replacements, "try.html"), encoding="utf-8")

    shutil.copyfile(SITE_SRC / "styles.css", out_dir / "styles.css")
    shutil.copyfile(SITE_SRC / "app.js", out_dir / "app.js")
    shutil.copyfile(SITE_SRC / "try.js", out_dir / "try.js")
    for asset in sorted((SITE_SRC / "assets").iterdir()):
        if asset.is_file():
            shutil.copyfile(asset, assets_out / asset.name)

    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    (out_dir / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE_URL}sitemap.xml\n", encoding="utf-8")
    urls = [
        SITE_URL,
        f"{SITE_URL}en.html",
        f"{SITE_URL}try.html",
        f"{SITE_URL}demo/resume-ats.html",
        f"{SITE_URL}demo/kanban-board.html",
    ]
    sitemap_entries = "".join(f"  <url><loc>{u}</loc></url>\n" for u in urls)
    (out_dir / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{sitemap_entries}</urlset>\n",
        encoding="utf-8",
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Сборка статического сайта GitHub Pages для hh-agent")
    parser.add_argument("--out", default="_site", help="Выходной каталог (по умолчанию _site)")
    args = parser.parse_args(argv)
    summary = build_site(Path(args.out))
    print(
        f"SITE BUILT: out={Path(args.out).resolve()} | version={summary['version']} | "
        f"test_functions={summary['tests_count']} | mcp={summary['mcp_tools_count']} | claims={summary['claims_count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
