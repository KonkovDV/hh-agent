"""Регрессионные тесты v1.21.0: 4 находки живого прогона Codex CLI и актуальность 2027-01-01."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

from hh_agent.application.precision_strategy import FunnelDiagnosticsEngine
from hh_agent.application.radar_tools import TelegramVacancyParser
from hh_agent.application.skill_graph import ESCO_RU_SNAPSHOT_SHA256, EscoOntology
from hh_agent.domain.models import ApplicationPolicy, SalaryRange
from hh_agent.infrastructure.loaders import load_candidate_profile, vacancy_from_dict
from hh_agent.interfaces.mcp_server import MCPToolRegistry

ROOT = Path(__file__).resolve().parents[1]


def _load_build_site() -> Any:
    path = ROOT / "scripts" / "build_site.py"
    spec = importlib.util.spec_from_file_location("repo_v1210_build_site", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_telegram_parser_extracts_all_agentic_skills_and_respects_negex() -> None:
    parser = TelegramVacancyParser()
    text = (
        "Senior Python / AI Agent Engineer\n"
        "Компания: ФинТех Лаб (учебный тест)\n"
        "Локация: Москва, удалённо\n"
        "Условия: оклад 280 000 руб. на руки, квартальная премия до 70 000 ₽ gross, ДМС до 150 000 ₽\n"
        "Стек: Python, FastAPI, PostgreSQL, Docker, MCP, RAG, A2A, ИИ-агенты, LangGraph.\n"
    )
    vac = parser.parse_raw_post(text).vacancy
    assert vac.salary == SalaryRange(280_000, 280_000, "RUR", gross=False)
    assert vac.work_format == "remote"
    for term in ("python", "fastapi", "postgresql", "docker", "mcp", "rag", "a2a", "llm-agents", "orchestration"):
        assert term in vac.key_skills, f"Missing {term} in {vac.key_skills}"

    neg_vac = parser.parse_raw_post(
        "AI Engineer\nНужны Python и Docker.\nБез RAG. Не требуется MCP.\nУдалённо."
    ).vacancy
    assert "python" in neg_vac.key_skills
    assert "docker" in neg_vac.key_skills
    assert "rag" not in neg_vac.key_skills
    assert "mcp" not in neg_vac.key_skills

    # ESCO-RU снимок и его SHA-256 не затронуты
    onto = EscoOntology.load_default()
    assert len(onto.nodes_by_uri) == 129
    assert len(ESCO_RU_SNAPSHOT_SHA256) == 64


def test_vacancy_from_dict_amount_shorthand_and_monotonicity_seams() -> None:
    vac_dict = {
        "vacancy_id": "v_amt_1",
        "employer_id": "emp_amt_1",
        "employer_name": "ФинТех Лаб",
        "title": "Senior Python Engineer",
        "area": "Москва",
        "work_format": "remote",
        "description": "Python, FastAPI, PostgreSQL",
        "key_skills": ["Python", "FastAPI", "PostgreSQL"],
        "salary": {"amount": 280_000, "currency": "RUR", "gross": False},
    }
    vac = vacancy_from_dict(vac_dict)
    assert vac.salary == SalaryRange(280_000, 280_000, "RUR", False)

    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    reg = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    seams = reg.call_tool("audit_system_seams", {"vacancies": [vac_dict]})
    assert seams["monotonicity_certified"] is True
    assert seams["monotonicity_counterexamples"] == []


def test_mcp_verify_with_notary_supports_optional_drafts_and_off_equals_on() -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    reg = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    vac = {
        "vacancy_id": "v_notary_1",
        "employer_id": "emp_1",
        "employer_name": "Acme",
        "title": "Python Backend",
        "area": "Москва",
        "work_format": "remote",
        "description": "Python, PostgreSQL",
        "key_skills": ["Python", "PostgreSQL"],
    }
    # 1. Обратная совместимость без drafts
    res_no_draft = reg.call_tool("verify_with_notary", {"vacancies": [vac]})
    assert res_no_draft["passed"] is True
    assert res_no_draft["outcome"] == "PASS"
    assert res_no_draft["advisory_ignored_for_verdict"] is True

    # 2. Пустое письмо отклоняется нотариусом
    res_empty = reg.call_tool(
        "verify_with_notary",
        {
            "vacancies": [vac],
            "drafts": [
                {
                    "vacancy_id": "v_notary_1",
                    "resume_id": profile.resume_slots[0].resume_id,
                    "cover_letter": "",
                    "cited_fact_ids": [],
                }
            ],
        },
    )
    assert res_empty["passed"] is False
    assert res_empty["outcome"] == "FAILED"
    codes_empty = {v["code"] for v in res_empty["violations"]}
    assert "EMPTY_OR_SHORT_COVER_LETTER" in codes_empty
    assert "UNGROUNDED_DRAFT" in codes_empty
    assert res_empty["advisory_ignored_for_verdict"] is True

    # 3. Несуществующий fact_id отклоняется нотариусом
    long_letter = " ".join(["Опыт работы с Python и PostgreSQL в продакшене."] * 6)
    res_bad_fact = reg.call_tool(
        "verify_with_notary",
        {
            "vacancies": [vac],
            "drafts": [
                {
                    "vacancy_id": "v_notary_1",
                    "resume_id": profile.resume_slots[0].resume_id,
                    "cover_letter": long_letter,
                    "cited_fact_ids": ["nonexistent_fact_999"],
                }
            ],
        },
    )
    assert res_bad_fact["passed"] is False
    assert res_bad_fact["outcome"] == "FAILED"


def test_funnel_diagnostics_excludes_withdrawn_in_core_and_mcp() -> None:
    by_state = {"JUDGE_REJECTED": 3, "WITHDRAWN": 2}
    recs = FunnelDiagnosticsEngine().diagnose(by_state)
    assert recs[0].code == "INSUFFICIENT_SAMPLE_KEEP_COLLECTING"
    assert recs[0].metric_value == 0.0

    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    reg = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    out = reg.call_tool("diagnose_funnel", {"by_state": by_state})
    assert out["recommendations"][0]["metric_name"] == "submitted_count"
    assert out["recommendations"][0]["metric_value"] == 0.0


def test_build_site_readiness_2027_includes_active_mrot_2027(tmp_path: Path) -> None:
    bs = _load_build_site()
    bs.build_site(tmp_path)
    readiness = json.loads((tmp_path / "demo" / "readiness-2027.json").read_text(encoding="utf-8"))
    assert readiness["activeMrot2027"] == {
        "year": 2027,
        "gross_rub": 28_935,
        "effective_since": "2027-01-01",
    }
