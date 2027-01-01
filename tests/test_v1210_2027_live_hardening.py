"""Регрессионные тесты v1.21.0: 4 находки живого прогона Codex CLI и актуальность 2027-01-01."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hh_agent.application.monetization import build_consultant_client_dossier_html
from hh_agent.application.nlp_guard import extract_positive_tech_terms, is_negated
from hh_agent.application.precision_strategy import FunnelDiagnosticsEngine
from hh_agent.application.radar_tools import TelegramVacancyParser, parse_hh_jobposting_html
from hh_agent.application.scoring import KNOWN_TECH_TERMS, SYNONYM_MAP
from hh_agent.application.skill_graph import ESCO_RU_SNAPSHOT_SHA256, EscoOntology
from hh_agent.domain.models import ApplicationPolicy, SalaryRange, Vacancy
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


def _load_script_mod(name: str) -> Any:
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"repo_v1211_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_suffix_negex_matrix_html_agentic_skills_and_dossier_evidence() -> None:
    parser = TelegramVacancyParser()
    vac_suffix = parser.parse_raw_post(
        "AI Backend Engineer\n"
        "Нужен Python и Docker. MCP не требуется. RAG — не нужен. "
        "PHP и Java не требуются. Go is not required. Rust не используем.\n"
        "Нужен FastAPI и не требуется Kubernetes.\n"
        "Нужен PostgreSQL и Redis не требуется.\n"
        "Удалённо."
    ).vacancy
    for present in ("python", "docker", "fastapi", "postgresql"):
        assert present in vac_suffix.key_skills, f"Expected {present} in {vac_suffix.key_skills}"
    for absent in ("mcp", "rag", "php", "java", "go", "rust", "kubernetes", "redis"):
        assert absent not in vac_suffix.key_skills, f"Unexpected {absent} in {vac_suffix.key_skills}"

    opt_text = "Нужен Python. Kubernetes не обязательно."
    assert "kubernetes" in extract_positive_tech_terms(opt_text, KNOWN_TECH_TERMS, SYNONYM_MAP)
    assert is_negated("Python (не требуется знание Java)", 0) is False
    assert is_negated("Знаю Python и не использую PHP", 5) is False

    html_raw = (
        '<script type="application/ld+json">'
        '{"@type":"JobPosting","title":"AI Agent Engineer",'
        '"description":"Python, Model Context Protocol, LangGraph. RAG не требуется.",'
        '"validThrough":"2099-01-01"}'
        "</script>"
    )
    parsed_html = parse_hh_jobposting_html(html_raw, now=datetime(2027, 1, 1, tzinfo=UTC))
    assert "mcp" in parsed_html["vacancy"].key_skills
    assert "orchestration" in parsed_html["vacancy"].key_skills
    assert "rag" not in parsed_html["vacancy"].key_skills

    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    flag_vac = Vacancy(
        "v_flag_1",
        "e_flag_1",
        "Учебная Компания",
        "Python Backend",
        "Москва",
        "remote",
        "Разработчик",
        ("Python",),
        "Python, FastAPI. Укажите ваш предыдущий оклад и 2-НДФЛ до интервью.",
        datetime(2027, 1, 1, tzinfo=UTC),
        salary=SalaryRange(250_000, 300_000, "RUR", False),
    )
    dossier_html, _ = build_consultant_client_dossier_html(flag_vac, profile, now=datetime(2027, 1, 1, tzinfo=UTC))
    assert "SALARY_HISTORY_QUESTION" in dossier_html
    assert "</strong> —  <span" not in dossier_html


def test_mcp_compact_json_and_quota_efficiency_tooling(capsys: Any, tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    reg = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    res_resp = reg.handle_message(
        {"jsonrpc": "2.0", "id": 11, "method": "resources/read", "params": {"uri": "hh-agent://profile/summary"}}
    )
    assert res_resp is not None
    res_text = res_resp["result"]["contents"][0]["text"]
    assert "\n  " not in res_text
    assert json.loads(res_text)["zero_pii"] is True

    skill_mod = _load_script_mod("check_skill_budget")
    skill_rep = skill_mod.check_all_skills(ROOT)
    assert skill_rep["ok"] is True
    assert skill_rep["skills"][0]["metadata_tokens"] <= 100
    assert skill_rep["skills"][0]["body_lines"] <= 500
    assert any(r["path"] == "references/cli-recipes.md" for r in skill_rep["skills"][0]["references"])

    map_mod = _load_script_mod("gen_repo_map")
    repo_map = map_mod.build_repo_map(ROOT)
    assert "src/hh_agent/application/nlp_guard.py" in repo_map
    assert "is_negated:" in repo_map
    assert len(repo_map.encode("utf-8")) < 64_000

    mut_mod = _load_script_mod("check_mutations")
    assert mut_mod.main(["--count"]) == 0
    assert int(capsys.readouterr().out.strip()) == len(mut_mod.CASES) == 44

    gate_mod = _load_script_mod("agent_gate")
    fast_tests = gate_mod.select_fast_tests(["src/hh_agent/application/nlp_guard.py", "site/try.js"], root=ROOT)
    assert "tests/test_site_and_repo_hygiene.py" in fast_tests
    ok_rep = gate_mod.format_compact_report(
        "fast",
        [gate_mod.GateOutcome("ruff", True, 0, 0.2), gate_mod.GateOutcome("pytest", True, 0, 1.1)],
        1.3,
    )
    assert ok_rep["ok"] is True and len(json.dumps(ok_rep, separators=(",", ":"))) < 120
    fail_rep = gate_mod.format_compact_report(
        "pr",
        [gate_mod.GateOutcome(f"chk_{i}", False, 1, 0.5, "x" * 500) for i in range(5)],
        2.0,
    )
    assert fail_rep["ok"] is False and len(fail_rep["failures"]) == 3
    fast_checks = {c.name: c.cmd for c in gate_mod.build_checks("fast", root=ROOT, base_ref="main")}
    assert "--base-ref" in fast_checks["mutations_changed"] and "main" in fast_checks["mutations_changed"]
    assert any(arg.startswith("cache_dir=") for arg in fast_checks["pytest_fast"])
    with pytest.raises(ValueError, match="Invalid base_ref"):
        gate_mod.detect_changed_files(root=ROOT, base_ref="--output=evil")
    with pytest.raises(ValueError, match="Invalid base_ref"):
        mut_mod._changed_modules(base_ref="--output=evil")

    fenced_skill = tmp_path / "SKILL.md"
    fenced_skill.write_text(
        "---\nname: test\ndescription: Short skill description.\n---\n\n```md\n[ignored](missing.md)\n```\n",
        encoding="utf-8",
    )
    assert skill_mod.check_skill_file(fenced_skill)["ok"] is True

    leaked_skill = tmp_path / "LEAK_SKILL.md"
    leaked_skill.write_text(
        "---\nname: leak\ndescription: Short skill description.\n---\n\ntoken=ghp_" + ("a" * 24) + "\n",
        encoding="utf-8",
    )
    assert skill_mod.check_skill_file(leaked_skill)["ok"] is False

    # RT-14 / RT-15: _trim_output сохраняет хвост с FAILED, select_fast_tests покрывает монолиты, lint_claims отвергает --tag
    trimmed = gate_mod._trim_output("." * 500 + "\nFAILED tests/test_demo.py::test_x - AssertionError", "")
    assert "FAILED tests/test_demo.py::test_x" in trimmed and len(trimmed) <= gate_mod.MAX_SNIPPET_CHARS
    assert "tests/test_mcp_agents.py" in gate_mod.select_fast_tests(["src/hh_agent/interfaces/mcp_server.py"], root=ROOT)

    lint_mod = _load_script_mod("lint_claims")
    ev_file = tmp_path / "evidence-summary.json"
    ev_file.write_text(json.dumps({"version": "1.21.1", "source_revision": "abc"}), encoding="utf-8")
    tag_errs = lint_mod.check_evidence_tag_sync(ev_file, tag="--evil")
    assert tag_errs and "Недопустимое имя тега" in tag_errs[0]


def test_build_site_readiness_2027_includes_active_mrot_2027(tmp_path: Path) -> None:
    bs = _load_build_site()
    bs.build_site(tmp_path)
    readiness = json.loads((tmp_path / "demo" / "readiness-2027.json").read_text(encoding="utf-8"))
    assert readiness["activeMrot2027"] == {
        "year": 2027,
        "gross_rub": 28_935,
        "effective_since": "2027-01-01",
    }
