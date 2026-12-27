"""Тесты SOTA-решений из «К Собесу!» и экосистемы Product Radar (hh-agent v0.8.0)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from hh_agent.application.employer_osint import EmployerOSINTEngine
from hh_agent.application.interview_prep import InterviewPrepEngine
from hh_agent.application.radar_tools import (
    KanbanTrackerEngine,
    TelegramVacancyParser,
    VacancyRedFlagDetector,
)
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    SalaryRange,
    Vacancy,
)
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json, load_vacancies
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.mcp_server import MCPToolRegistry


def test_zero_fabrication_resume_adapter_scores_ats_and_exports_single_column() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vacs = load_vacancies("data/fixtures/sample_vacancies_osint.json")
    ref_now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)
    fintech = next(v for v in vacs if v.vacancy_id == "osint_fintech_fresh")

    adapter = ZeroFabricationResumeAdapter()
    pkg = adapter.adapt(fintech, profile, now=ref_now)
    assert pkg.truth_grounded is True
    assert pkg.ungrounded_rejected == ()
    assert pkg.base_resume_id == "res_python_backend"
    assert 0.0 <= pkg.ats_score.total_score_10 <= 10.0
    assert pkg.ats_score.total_score_10 >= 6.5
    assert "Python" in pkg.prioritized_skills
    assert "<table" not in pkg.single_column_html.lower()
    assert "## Опыт работы" in pkg.single_column_markdown
    assert all(b["exact_claim"] in pkg.single_column_markdown for b in pkg.tailored_bullets)

    # Вакансия с чужим стеком (PHP/Bitrix): навыки НЕ придумываются!
    php_vac = next(v for v in vacs if v.vacancy_id == "osint_php_noise")
    php_pkg = adapter.adapt(php_vac, profile, now=ref_now)
    assert php_pkg.truth_grounded is True
    assert all("php" not in s.lower() and "bitrix" not in s.lower() for s in php_pkg.prioritized_skills)
    assert any("php" in kw.lower() for kw in php_pkg.ats_score.missing_keywords)


def test_interview_prep_builds_topic_map_verified_star_and_evaluates_mock_answer() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vacs = load_vacancies("data/fixtures/sample_vacancies_osint.json")
    ref_now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)
    bio = next(v for v in vacs if v.vacancy_id == "osint_csp_bio")
    dossier = EmployerOSINTEngine().analyze(bio, vacs, now=ref_now)
    rf = VacancyRedFlagDetector().analyze(bio)

    engine = InterviewPrepEngine(LocalHeuristicLLMProvider())
    pack = engine.build_prep_pack(bio, profile, osint_dossier=dossier, red_flag_report=rf)
    assert len(pack.topic_map) >= 3
    assert len(pack.star_stories) >= 1
    assert len(pack.mock_questions) >= 2
    assert pack.salary_brief.recommended_anchor_rub is not None
    assert len(pack.questions_for_employer) >= 1

    # Оценка тренировочного ответа: хороший vs слабый с выдуманным навыком
    q = pack.mock_questions[0]
    good = engine.evaluate_mock_answer(
        q,
        f"В рамках задачи по {q.topic} я спроектировал и запустил сервис на Python и Docker, что ускорило обработку данных в 3 раза и снизило ошибки на 40%.",
        profile,
    )
    bad = engine.evaluate_mock_answer(q, "Участвовал в работе с Rust и PHP.", profile)
    assert good["score_10"] > bad["score_10"]
    assert "rust" in bad["ungrounded_skills"] or "php" in bad["ungrounded_skills"]


def test_telegram_vacancy_parser_extracts_structured_vacancy_and_contacts() -> None:
    parser = TelegramVacancyParser()
    post = (
        "#python #remote Senior Python Backend Developer (FastAPI, PostgreSQL, Docker) в ФинТех Стартап.\n"
        "Удаленка, вилка 250-340к net.\n"
        "Нужно выполнить тестовое задание. Писать @hr_fintech_lead или jobs@fintech.example"
    )
    parsed = parser.parse_raw_post(post, channel="@python_jobs_ru")
    v = parsed.vacancy
    assert v.vacancy_id.startswith("ext_telegram_")
    assert v.employer_name == "ФинТех Стартап"
    assert v.work_format == "remote"
    assert v.salary is not None
    assert v.salary.from_amount == 250_000 and v.salary.to_amount == 340_000
    assert v.salary.currency == "RUR" and v.salary.gross is False
    assert v.has_test is True
    assert "python" in v.key_skills and "fastapi" in v.key_skills
    assert "@hr_fintech_lead" in parsed.direct_contacts
    assert "jobs@fintech.example" in parsed.direct_contacts
    assert "@python_jobs_ru" not in parsed.direct_contacts


def test_vacancy_red_flag_detector_catches_toxic_patterns_and_clean_roles() -> None:
    detector = VacancyRedFlagDetector()
    toxic = Vacancy(
        vacancy_id="vac_tox",
        employer_id="emp_tox",
        employer_name="ТоксЛаб",
        title="Человек-оркестр Python",
        area="Москва",
        work_format="office",
        professional_role="Разработчик",
        key_skills=("Python",),
        description=(
            "Мы — семья! Возможны переработки и горящие дедлайны 24/7, зп в конверте. "
            "Неоплачиваемый пилот / тестовое на неделю. Только мужчины до 30 лет. Набор в кадровый резерв."
        ),
        published_at=datetime(2026, 12, 26, tzinfo=UTC),
        salary=None,
    )
    rep_tox = detector.analyze(toxic)
    codes = {f.code for f in rep_tox.findings}
    assert rep_tox.risk_level == "HIGH"
    assert {
        "UNPAID_OVERTIME_BURNOUT",
        "GREY_SALARY_RISK",
        "MULTI_ROLE_HYDRA",
        "UNPAID_HEAVY_TEST_TASK",
        "TOXIC_FAMILY_CULTURE",
        "GHOST_RESERVE_POOL",
        "VAGUE_COMPENSATION_NO_FORK",
        "TK_RF_DISCRIMINATORY_MARKER",
    }.issubset(codes)
    assert all(f.question_to_ask for f in rep_tox.findings)

    clean = Vacancy(
        vacancy_id="vac_ok",
        employer_id="emp_ok",
        employer_name="ГудТех",
        title="Python Backend Developer",
        area="Москва",
        work_format="remote",
        professional_role="Разработчик",
        key_skills=("Python", "FastAPI"),
        description="Развитие API на Python и FastAPI. Белое оформление по ТК РФ, ДМС.",
        published_at=datetime(2026, 12, 26, tzinfo=UTC),
        salary=SalaryRange(220_000, 300_000, "RUR", False),
    )
    rep_ok = detector.analyze(clean)
    assert rep_ok.risk_level == "LOW"
    assert rep_ok.findings == []


def test_kanban_tracker_groups_states_detects_overdue_followups_and_renders_xss_safe_html() -> None:
    now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)
    records = [
        ApplicationRecord("v_chat", "e1", state=ApplicationState.CHAT_AI_FOLLOWUP, updated_at=now - timedelta(hours=1)),
        ApplicationRecord("v_view", "e2", state=ApplicationState.VIEWED, updated_at=now - timedelta(days=4)),
        ApplicationRecord("v_sub", "e3", state=ApplicationState.SUBMITTED, updated_at=now - timedelta(days=8)),
        ApplicationRecord("v_hitl", "<script>alert(1)</script>", state=ApplicationState.AWAITING_APPROVAL, updated_at=now - timedelta(hours=30)),
        ApplicationRecord("v_inv", "e5", state=ApplicationState.INVITED, updated_at=now),
        ApplicationRecord("v_rej", "e6", state=ApplicationState.REJECTED, updated_at=now),
    ]
    engine = KanbanTrackerEngine()
    board = engine.build_board(records, now=now)
    assert board.total_cards == 6
    assert len(board.columns["TO_REVIEW"]) == 1
    assert len(board.columns["APPLIED"]) == 1
    assert len(board.columns["ENGAGED"]) == 2
    assert len(board.columns["INVITED"]) == 1
    assert len(board.columns["CLOSED"]) == 1
    rem_codes = {r.code for r in board.reminders}
    assert rem_codes == {
        "URGENT_CHAT_SLA",
        "FOLLOWUP_AFTER_VIEW",
        "STALE_NO_RESPONSE_CHECK",
        "PENDING_HITL_DECAY",
    }
    html_doc = engine.render_kanban_html(board)
    assert "<script>" not in html_doc
    assert "&lt;script&gt;" in html_doc


def test_v080_mcp_tools_all_four_new_endpoints(tmp_path: Path) -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    raw_vacs = load_json("data/fixtures/sample_vacancies_osint.json")
    db_path = tmp_path / "kb.db"
    with SQLiteStateRepository(db_path) as repo:
        _ = repo.get_funnel_stats()

    reg = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile, db_path=str(db_path))

    adapted = reg.call_tool("adapt_resume_ats", {"vacancy": raw_vacs[3]})
    assert adapted["truth_grounded"] is True
    assert "total_score_10" in adapted["ats_score"]

    prep = reg.call_tool("build_interview_prep", {"vacancy": raw_vacs[0]})
    assert len(prep["star_stories"]) >= 1
    assert len(prep["mock_questions"]) >= 1

    tg = reg.call_tool(
        "parse_telegram_vacancy",
        {"raw_text": "Python Developer (FastAPI). Удаленка, 240-300к. @hr_test", "channel": "@py_jobs"},
    )
    assert tg["work_format"] == "remote"
    assert "@hr_test" in tg["direct_contacts"]

    kb = reg.call_tool("get_kanban_board", {})
    assert "columns" in kb and "reminders" in kb
