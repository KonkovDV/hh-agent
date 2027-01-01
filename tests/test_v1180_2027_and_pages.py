"""Тесты обновлений v1.18.0: секторный арбитраж, SALARY_HISTORY_QUESTION, Art. 14 oversight log, 243-ФЗ provenance и GH Pages."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hh_agent.application.career_os import CareerLifecycleMode, evaluate_personal_career_os
from hh_agent.application.market_intelligence import classify_vacancy_sector, compute_sector_arbitrage
from hh_agent.application.radar_tools import VacancyRedFlagDetector
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    SalaryRange,
    StateEvent,
    Vacancy,
)
from hh_agent.infrastructure.llm_providers import OpenAICompatibleLLMProvider, classify_model_provenance
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.attestation_export import build_human_oversight_log
from hh_agent.interfaces.cli import main as cli_main

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str) -> Any:
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"repo_v1180_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_vac(
    vid: str,
    title: str,
    emp: str,
    desc: str,
    amount_net: int,
    now: datetime,
    skills: tuple[str, ...] = ("Python",),
) -> Vacancy:
    return Vacancy(
        vacancy_id=vid,
        employer_id=f"emp_{vid}",
        employer_name=emp,
        title=title,
        area="Москва",
        work_format="remote",
        professional_role="Разработчик",
        key_skills=skills,
        description=desc,
        published_at=now,
        salary=SalaryRange(amount_net, amount_net, "RUR", False),
    )


def test_sector_classification_arbitrage_and_career_os_quartiles_fix() -> None:
    now = datetime(2027, 1, 15, 12, 0, tzinfo=UTC)
    assert classify_vacancy_sector(_make_vac("1", "Python Dev", "Банк Учебный", "Платёжный эквайринг", 250_000, now)) == "fintech"
    assert classify_vacancy_sector(_make_vac("2", "Backend Dev", "Talantix Test", "HRtech ATS платформа", 220_000, now)) == "hrtech"
    assert classify_vacancy_sector(_make_vac("3", "Python Dev", "МедСервис", "Телемедицина и клиники", 210_000, now)) == "healthtech"
    assert classify_vacancy_sector(_make_vac("4", "Backend Dev", "Маркет", "Маркетплейс и доставка", 190_000, now)) == "ecommerce"
    assert classify_vacancy_sector(_make_vac("5", "AI Engineer", "AgentLab", "MCP и RAG пайплайны", 280_000, now)) == "ai_ml_platform"
    assert classify_vacancy_sector(_make_vac("6", "Infra Dev", "Облако", "Облачная инфраструктура k8s", 240_000, now)) == "telecom_cloud"
    assert classify_vacancy_sector(_make_vac("7", "1С Разработчик", "Завод", "ERP и производство", 180_000, now)) == "industrial_erp"
    assert classify_vacancy_sector(_make_vac("8", "Python Dev", "Сервис", "Внутренние утилиты", 200_000, now)) == "general_it"

    vacs = [
        _make_vac("g1", "Python Dev", "Сервис 1", "Внутренние сервисы", 200_000, now),
        _make_vac("g2", "Python Dev", "Сервис 2", "Внутренние сервисы", 200_000, now),
        _make_vac("g3", "Python Dev", "Сервис 3", "Внутренние сервисы", 200_000, now),
        _make_vac("h1", "Python Dev", "HR Платформа 1", "HRtech подбор персонала", 260_000, now),
        _make_vac("h2", "Python Dev", "HR Платформа 2", "HRtech ATS система", 260_000, now),
        _make_vac("h3", "Python Dev", "HR Платформа 3", "HRtech HRM модуль", 260_000, now),
        _make_vac("f1", "Python Dev", "ФинтехБанк", "Платёжный шлюз", 310_000, now),
    ]
    arb = compute_sector_arbitrage(vacs, min_cell=3, as_of=now)
    assert arb["shown"] is True
    assert arb["data_origin"] == "input_batch_only"
    assert arb["reference_sector"] == "general_it"
    assert arb["reference_median_net_rub"] == 200_000
    assert arb["under_threshold_sectors"] == ["fintech"]
    assert arb["opportunities"] == [
        {
            "sector": "hrtech",
            "n": 3,
            "median_net_rub": 260_000,
            "premium_net_rub": 60_000,
            "premium_pct": 30.0,
        }
    ]

    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    os_state = evaluate_personal_career_os(
        profile,
        vacs,
        mode=CareerLifecycleMode.PASSIVE_RADAR,
        policy=ApplicationPolicy(),
        current_net_salary_rub=200_000,
        now=now,
    )
    q = os_state["marketAndSkillLeverage"]["salaryQuartilesNetRub"]
    assert q["shown"] is True
    assert q["p25"] is not None
    assert q["median"] is not None
    assert q["p75"] is not None
    assert os_state["marketAndSkillLeverage"]["sectorArbitrage"]["reference_sector"] == "general_it"


def test_salary_history_question_red_flag_ru_and_en() -> None:
    now = datetime(2027, 1, 15, 12, 0, tzinfo=UTC)
    det = VacancyRedFlagDetector()
    vac_ru = _make_vac(
        "ru1",
        "Python Backend",
        "Учебная Компания",
        "При отклике укажите вашу предыдущую зарплату и справку 2-НДФЛ до оффера.",
        220_000,
        now,
    )
    rep_ru = det.analyze(vac_ru, as_of=now)
    assert any(f.code == "SALARY_HISTORY_QUESTION" for f in rep_ru.findings)

    vac_en = _make_vac(
        "en1",
        "Backend Engineer",
        "Sample Corp",
        "Please include your salary history and current compensation expectations.",
        220_000,
        now,
    )
    rep_en = det.analyze(vac_en, as_of=now)
    assert any(f.code == "SALARY_HISTORY_QUESTION" for f in rep_en.findings)


def test_human_oversight_log_and_cli_export(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    now = datetime(2027, 1, 15, 12, 0, tzinfo=UTC)
    db_path = tmp_path / "oversight.db"
    out_file = tmp_path / "oversight_out.json"
    vac = _make_vac("ov_1", "Python Dev", "Учебная", "Python", 220_000, now)
    with SQLiteStateRepository(db_path) as repo:
        repo.upsert_vacancy(vac)
        rec = ApplicationRecord(
            vacancy_id=vac.vacancy_id,
            employer_id=vac.employer_id,
            state=ApplicationState.DISCOVERED,
            created_at=now,
            updated_at=now,
        )
        transitions: list[tuple[ApplicationState, ApplicationState, str, dict[str, Any]]] = [
            (
                ApplicationState.DISCOVERED,
                ApplicationState.AWAITING_APPROVAL,
                "DRAFTED",
                {"approval_revision": "r1", "email": "leak@example.ru"},
            ),
            (
                ApplicationState.AWAITING_APPROVAL,
                ApplicationState.APPROVED,
                "HUMAN_APPROVED",
                {"approval_revision": "r1", "cover_letter": "Иван Иванов +79991112233"},
            ),
            (
                ApplicationState.APPROVED,
                ApplicationState.AWAITING_APPROVAL,
                "APPROVAL_REVOKED",
                {"revoked": True},
            ),
            (
                ApplicationState.AWAITING_APPROVAL,
                ApplicationState.PAUSED_HUMAN_ACTION,
                "HAS_TEST",
                {"pause_reason": "HAS_TEST"},
            ),
            (
                ApplicationState.PAUSED_HUMAN_ACTION,
                ApplicationState.APPROVED,
                "HUMAN_APPROVED",
                {"approval_revision": "r2"},
            ),
            (
                ApplicationState.APPROVED,
                ApplicationState.SUBMITTED,
                "MANUAL_SUBMIT_CONFIRMED",
                {"channel": "manual_hh", "auto_submitted": False},
            ),
        ]
        for from_st, to_st, reason, meta in transitions:
            rec.state = to_st
            rec.updated_at = now
            repo.commit_transition_atomic(
                rec,
                StateEvent(
                    vacancy_id=vac.vacancy_id,
                    from_state=from_st,
                    to_state=to_st,
                    reason=reason,
                    metadata=meta,
                    created_at=now,
                ),
            )
        events = repo.list_merkle_events()
        root_hex, _ = repo.get_audit_merkle_root()

    direct = build_human_oversight_log(events, merkle_root_hex=root_hex, generated_at=now.isoformat())
    assert direct["zeroPii"] is True
    assert direct["summary"]["approvals"] == 2
    assert direct["summary"]["revocations"] == 1
    assert direct["summary"]["human_pauses"] == 1
    assert direct["summary"]["manual_submissions"] == 1
    assert direct["summary"]["override_or_revoke_rate"] == 0.5
    blob = json.dumps(direct, ensure_ascii=False)
    assert "leak@example.ru" not in blob
    assert "Иван Иванов" not in blob

    rc = cli_main(["export-oversight-log", "--db", str(db_path), "--out", str(out_file)])
    assert rc == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["log_sha256"] == direct["log_sha256"]
    assert cli_payload["merkle_root_sha256"] == root_hex
    assert out_file.is_file()


def test_model_provenance_classification_and_no_secret_leak() -> None:
    p_heur = classify_model_provenance(None, "local_heuristic")
    assert p_heur["origin_tier"] == "local_heuristic"
    assert p_heur["is_local"] is True
    assert p_heur["ru_cloud_allowlisted"] is True

    p_loop = classify_model_provenance("http://127.0.0.1:11434/v1?token=secret", "qwen2.5:7b")
    assert p_loop["origin_tier"] == "local_loopback"
    assert p_loop["host"] == "127.0.0.1"
    assert "secret" not in json.dumps(p_loop)

    p_ru = classify_model_provenance("https://llm.api.cloud.yandex.net/v1", "yandexgpt-lite")
    assert p_ru["origin_tier"] == "ru_cloud_allowlisted"
    assert p_ru["is_local"] is False
    assert p_ru["ru_cloud_allowlisted"] is True

    p_ext = classify_model_provenance("https://api.example.com/v1", "custom-llm", ru_cloud_only=False)
    assert p_ext["origin_tier"] == "external_cloud"
    assert p_ext["ru_cloud_allowlisted"] is False

    provider = OpenAICompatibleLLMProvider(
        base_url="http://127.0.0.1:11434/v1",
        api_key="super-secret-api-key-value",
        model="local-test",
        allow_private_url=True,
        ru_cloud_only=True,
    )
    usage = provider.usage_summary()
    assert usage["model_provenance"]["origin_tier"] == "local_loopback"
    assert "super-secret-api-key-value" not in json.dumps(usage)


def test_pages_build_includes_2027_readiness_and_oversight_demos(tmp_path: Path) -> None:
    build_site = _load_script("build_site")
    verify_site = _load_script("verify_site")
    site_out = tmp_path / "_site"
    summary = build_site.build_site(site_out)
    assert verify_site.verify_site(site_out) == []
    assert summary["mutations_count"] == 41
    assert summary["readiness_2027"]["mrot_2027_gross_rub"] == 28_935
    assert summary["readiness_2027"]["api_pivot_date"] == "2027-02-08"

    oversight = json.loads((site_out / "demo" / "oversight-log.json").read_text(encoding="utf-8"))
    assert oversight["zeroPii"] is True
    assert "entries" in oversight and "log_sha256" in oversight

    readiness = json.loads((site_out / "demo" / "readiness-2027.json").read_text(encoding="utf-8"))
    assert readiness["zeroPii"] is True
    assert readiness["mrotSchedule"]["2026"]["gross_rub"] == 27_093
    assert readiness["mrotSchedule"]["2027"]["gross_rub"] == 28_935
    assert readiness["hhApiPivot"]["after_cutoff"] is True
    assert readiness["modelProvenanceDemo"]["origin_tier"] == "local_heuristic"
