"""Сборка статического сайта hh-agent из учебных данных.

    python scripts/build_site.py --out _site

Каждая цифра и демонстрационный артефакт вычисляются напрямую из кода текущего
коммита на синтетических фикстурах `data/fixtures/` (без внешних зависимостей и CDN).
Неизвестный или незаполненный плейсхолдер `{{key}}` аварийно завершает сборку.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import html
import json
import re
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from hh_agent import __version__  # noqa: E402
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator  # noqa: E402
from hh_agent.application.filters import Tier0Filter  # noqa: E402
from hh_agent.application.freshness import UnifiedProfileAuditor  # noqa: E402
from hh_agent.application.hh_engine_twin import HH8ReaderDigitalTwin  # noqa: E402
from hh_agent.application.mirror_judge import MirrorHHJudge  # noqa: E402
from hh_agent.application.pipeline import ApplicationPipeline  # noqa: E402
from hh_agent.application.precision_strategy import FunnelDiagnosticsEngine, StrategySimulator  # noqa: E402
from hh_agent.application.radar_tools import KanbanTrackerEngine  # noqa: E402
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter  # noqa: E402
from hh_agent.application.sandbox_eval import SandboxConfig, SandboxEvaluator, SandboxItem  # noqa: E402
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer  # noqa: E402
from hh_agent.domain.models import ApplicationPolicy, ExecutionMode  # noqa: E402
from hh_agent.infrastructure.hh_api_adapter import FixtureVacancySource  # noqa: E402
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider  # noqa: E402
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json, vacancy_from_dict  # noqa: E402
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository  # noqa: E402
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter  # noqa: E402
from hh_agent.interfaces.attestation_export import build_sarif_report  # noqa: E402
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


def _run_pipeline_kanban_and_sarif(profile: Any) -> tuple[str, int, dict[str, Any]]:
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
        return kanban_html, board.total_cards, sarif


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

    # 3. Kanban HTML & SARIF 2.1.0 from clean temp SQLite run
    kanban_html, kanban_cards, sarif_payload = _run_pipeline_kanban_and_sarif(profile)
    (demo_dir / "kanban-board.html").write_text(kanban_html, encoding="utf-8")
    _write_json(demo_dir / "audit.sarif.json", sarif_payload)

    # 4. Zero-PII A2A Agent Card + W3C VC 2.0
    policy = ApplicationPolicy()
    a2a_bundle = {
        "agentCard": build_a2a_agent_card(profile, policy),
        "verifiableCredentials": build_vc_claim_bundle(profile),
    }
    _write_json(demo_dir / "a2a-agent-card.json", a2a_bundle)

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

    sandbox_raw = load_json(ROOT / "data" / "fixtures" / "sandbox_dataset.json")
    sandbox_items = [
        SandboxItem(vacancy=vacancy_from_dict(row["vacancy"]), ground_truth_outcome=row["ground_truth_outcome"])
        for row in sandbox_raw
    ]
    sandbox_cmp = SandboxEvaluator(llm_factory=LocalHeuristicLLMProvider).compare(
        SandboxConfig("baseline", ApplicationPolicy(min_salary_rub=0, min_tier1_score=0.05), False, False),
        SandboxConfig("tuned", ApplicationPolicy(min_salary_rub=160_000, min_tier1_score=0.35), True, True),
        sandbox_items,
        profile,
        k=5,
        now=REF_NOW,
    )

    # 6. Repo counts computed from checkout
    tests_count = _count_pytest_functions()
    mcp_tools_count = len(MCPToolRegistry().list_tools())
    docs_count = len([p for p in (ROOT / "docs").rglob("*.md") if p.name != "README.md"])
    claims_text = (ROOT / "CLAIMS_REGISTRY.md").read_text(encoding="utf-8")
    claims_count = len(CLAIM_ROW_RE.findall(claims_text))

    fin_top = fin_report.highest_leverage_actions[0]
    bio_top = bio_report.highest_leverage_actions[0]

    summary = {
        "version": __version__,
        "repo_url": REPO_URL,
        "site_url": SITE_URL,
        "reference_time_utc": REF_NOW.isoformat(),
        "data_origin": "synthetic_fixtures_and_simulator",
        "tests_count": tests_count,
        "mcp_tools_count": mcp_tools_count,
        "docs_count": docs_count,
        "claims_count": claims_count,
        "sandbox": {
            "n": len(sandbox_items),
            "k": 5,
            "baseline_ndcg_at_5": round(sandbox_cmp.baseline.ndcg_at_k, 3),
            "tuned_ndcg_at_5": round(sandbox_cmp.tuned.ndcg_at_k, 3),
            "token_savings_pct": round(sandbox_cmp.tuned.token_savings_ratio * 100, 1),
        },
        "ats_score_10": ats_pkg.ats_score.total_score_10,
        "kanban_cards": kanban_cards,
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
    _write_json(out_dir / "evidence-summary.json", summary)

    replacements = {
        "version": __version__,
        "tests_count": str(tests_count),
        "mcp_tools_count": str(mcp_tools_count),
        "docs_count": str(docs_count),
        "claims_count": str(claims_count),
        "sandbox_n": str(len(sandbox_items)),
        "sandbox_ndcg_base": f"{sandbox_cmp.baseline.ndcg_at_k:.3f}",
        "sandbox_ndcg_tuned": f"{sandbox_cmp.tuned.ndcg_at_k:.3f}",
        "sandbox_savings_pct": f"{sandbox_cmp.tuned.token_savings_ratio * 100:.1f}",
        "ats_score_10": f"{ats_pkg.ats_score.total_score_10:.2f}",
        "kanban_cards": str(kanban_cards),
        "strategy_rows": _strategy_rows_html(strategy_results),
        "fin_resume": html.escape(fin_report.resume_id),
        "fin_waves": str(fin_report.reverse_deep_search.waves_matched),
        "fin_cliff": f"{fin_report.reverse_deep_search.estimated_budget_cliff_survival:.4f}",
        "fin_push": f"{fin_report.push_survival_prob:.4f}",
        "fin_pull": f"{fin_report.pull_survival_prob:.4f}",
        "fin_combined": f"{fin_report.combined_survival_prob:.4f}",
        "fin_weakest": html.escape(fin_report.weakest_link),
        "fin_top_action": html.escape(f"#{fin_top.reader_id} {fin_top.reader_name}"),
        "fin_top_delta": f"{fin_top.delta_combined_survival:.4f}",
        "bio_resume": html.escape(bio_report.resume_id),
        "bio_waves": str(bio_report.reverse_deep_search.waves_matched),
        "bio_cliff": f"{bio_report.reverse_deep_search.estimated_budget_cliff_survival:.4f}",
        "bio_blockers": html.escape(", ".join(bio_report.reverse_deep_search.hard_blockers) or "none"),
        "bio_push": f"{bio_report.push_survival_prob:.4f}",
        "bio_pull": f"{bio_report.pull_survival_prob:.4f}",
        "bio_combined": f"{bio_report.combined_survival_prob:.4f}",
        "bio_weakest": html.escape(bio_report.weakest_link),
        "bio_top_action": html.escape(f"#{bio_top.reader_id} {bio_top.reader_name}"),
        "bio_top_delta": f"{bio_top.delta_combined_survival:.4f}",
    }

    for page_name in ("index.html", "404.html"):
        raw_html = (SITE_SRC / page_name).read_text(encoding="utf-8")
        (out_dir / page_name).write_text(_fill_template(raw_html, replacements, page_name), encoding="utf-8")

    shutil.copyfile(SITE_SRC / "styles.css", out_dir / "styles.css")
    shutil.copyfile(SITE_SRC / "app.js", out_dir / "app.js")
    for asset in sorted((SITE_SRC / "assets").iterdir()):
        if asset.is_file():
            shutil.copyfile(asset, assets_out / asset.name)

    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    (out_dir / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE_URL}sitemap.xml\n", encoding="utf-8")
    urls = [
        SITE_URL,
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
        f"tests={summary['tests_count']} | mcp={summary['mcp_tools_count']} | claims={summary['claims_count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
