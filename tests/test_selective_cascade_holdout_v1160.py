"""Тесты селективного каскада и однократной пре-регистрированной holdout-оценки (v1.16.0)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_agent.application.local_heuristics import LocalHeuristicLLMProvider
from hh_agent.application.sandbox_eval import (
    DEFAULT_TECH_TAXONOMY,
    HOLDOUT_PREREGISTERED_CONFIG,
    SandboxConfig,
    SandboxEvaluator,
    SandboxItem,
    compute_batch_mixed_domain_flag,
    reorder_allowed,
)
from hh_agent.domain.models import ApplicationPolicy, SalaryRange, Vacancy
from hh_agent.infrastructure.loaders import load_candidate_profile, vacancy_from_dict
from hh_agent.interfaces.cli import main

REF_TIME = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)


def _vac(vid: str, title: str, description: str) -> Vacancy:
    return Vacancy(
        vacancy_id=vid,
        employer_id=f"emp_{vid}",
        employer_name="Учебная компания",
        title=title,
        area="Москва",
        work_format="remote",
        professional_role="Специалист",
        key_skills=(),
        description=description,
        published_at=REF_TIME,
        salary=SalaryRange(from_amount=220000, to_amount=280000, currency="RUR", gross=False),
    )


def _load_items(path: str) -> list[SandboxItem]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return [
        SandboxItem(
            vacancy=vacancy_from_dict(row["vacancy"]),
            ground_truth_outcome=row["ground_truth_outcome"],
            domain=str(row.get("domain", "")),
            mixed_domain_flag=bool(row.get("mixed_domain_flag", False)),
        )
        for row in raw
    ]


def test_reorder_allowed_and_abstention_paths() -> None:
    high_it = _vac("t1", "Python FastAPI Backend", "PostgreSQL Redis SQLAlchemy Alembic Pydantic")
    low_dom = _vac("t2", "Python разработчик", "Ведение длительных переговоров согласование договоров подготовка отчётов и презентаций для заказчиков")
    mixed_vac = _vac("t3", "Python PyTorch Docker", "FastAPI PostgreSQL TensorFlow Airflow Kubernetes Terraform")
    non_it = _vac("t4", "Бухгалтер по НДС", "Подготовка деклараций сверка актов расчёт зарплаты")

    # High domain confidence + enough criteria + single domain => allowed.
    assert reorder_allowed(high_it, 6, t_dom=0.25, min_criteria=5, taxonomy=DEFAULT_TECH_TAXONOMY, domain="backend")
    # Fewer criteria than min_criteria => abstain.
    assert not reorder_allowed(high_it, 4, t_dom=0.25, min_criteria=5, taxonomy=DEFAULT_TECH_TAXONOMY, domain="backend")
    # Low domain confidence => abstain.
    assert not reorder_allowed(low_dom, 8, t_dom=0.25, min_criteria=5, taxonomy=DEFAULT_TECH_TAXONOMY, domain="backend")
    # Explicit mixed_domain_flag => abstain.
    assert not reorder_allowed(
        high_it,
        8,
        t_dom=0.25,
        min_criteria=5,
        taxonomy=DEFAULT_TECH_TAXONOMY,
        domain="backend",
        mixed_domain_flag=True,
    )
    # Inferred mixed domain when domain is omitted => abstain.
    assert not reorder_allowed(mixed_vac, 8, t_dom=0.25, min_criteria=5, taxonomy=DEFAULT_TECH_TAXONOMY)
    # Non-IT / unknown domain => abstain.
    assert not reorder_allowed(non_it, 8, t_dom=0.25, min_criteria=5, taxonomy=DEFAULT_TECH_TAXONOMY, domain="finance_accounting")

    # Batch mixed-domain flag: 3 balanced domains => True; single dominant domain => False.
    balanced = [(high_it, "backend"), (non_it, "finance_accounting"), (mixed_vac, "data_ml")]
    assert compute_batch_mixed_domain_flag(balanced, min_active_domains=3, dominant_share_threshold=0.50)
    dominant = [(high_it, "backend"), (high_it, "backend"), (high_it, "backend"), (non_it, "finance_accounting")]
    assert not compute_batch_mixed_domain_flag(dominant, min_active_domains=3, dominant_share_threshold=0.50)


def test_selective_cascade_non_inferior_on_dev_sets_and_holdout_cli(
    capsys: pytest.CaptureFixture[str],
) -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    evaluator = SandboxEvaluator(llm_factory=LocalHeuristicLLMProvider)
    filtered_cfg = SandboxConfig(
        name="filtered_tier1",
        policy=ApplicationPolicy(min_salary_rub=160000, min_tier1_score=0.35),
        use_tier1_gate=True,
        use_mirror_judge=False,
        reorder_by_requirements=False,
    )

    it_items = _load_items("data/fixtures/sandbox_dataset.json")
    it_filt = evaluator.evaluate_config(filtered_cfg, it_items, profile, k=5, now=REF_TIME)
    it_sel = evaluator.evaluate_config(HOLDOUT_PREREGISTERED_CONFIG, it_items, profile, k=5, now=REF_TIME)
    assert it_sel.ndcg_at_k >= it_filt.ndcg_at_k
    assert it_sel.tie_averaged_ndcg >= it_filt.tie_averaged_ndcg
    assert it_sel.batch_mixed_domain is False
    assert it_sel.abstained_count > 0

    mixed_items = _load_items("data/fixtures/sandbox_multidomain.json")
    md_filt = evaluator.evaluate_config(filtered_cfg, mixed_items, profile, k=5, now=REF_TIME)
    md_sel = evaluator.evaluate_config(HOLDOUT_PREREGISTERED_CONFIG, mixed_items, profile, k=5, now=REF_TIME)
    assert md_sel.tie_averaged_ndcg >= md_filt.tie_averaged_ndcg
    assert md_sel.batch_mixed_domain is True
    assert md_sel.abstention_ratio == 1.0

    # Independent holdout CLI single-run contract.
    assert main(["eval-sandbox", "--holdout", "--k", "5"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "holdout_single_run"
    assert payload["n"] >= 40
    assert len(payload["dataset_sha256"]) == 64
    assert payload["preregistered_params"]["t_dom"] == 0.25
    assert payload["preregistered_params"]["min_criteria"] == 5
    assert payload["preregistered_params"]["tier1_blend_weight"] == 0.5
    hc = payload["hypothesis_check"]
    assert hc["non_inferior_to_filtered_tier1"] is True
    assert payload["metrics"]["selective_cascade"]["tie_averaged_ndcg"] >= payload["metrics"]["filtered_tier1"]["tie_averaged_ndcg"]
    assert payload["metrics"]["selective_cascade"]["batch_mixed_domain"] is True
