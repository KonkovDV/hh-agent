"""Тесты Post-Application Completeness (v1.16.0): Story Bank, Follow-up, Reply Watch, Ghost Jobs, Offer Stage."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

import pytest

from hh_agent.application.filters import Tier0Filter
from hh_agent.application.followup import FollowupCadence
from hh_agent.application.ghost_jobs import detect_repost, detect_stale_posting
from hh_agent.application.offer_stage import (
    LEGAL_DISCLAIMER,
    ContractCompanion,
    SalaryGapAnalyzer,
    generate_negotiation_draft,
)
from hh_agent.application.reply_watch import ReplyCategory, ReplyClassifier
from hh_agent.application.story_bank import StoryBank
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    CandidateProfile,
    EvidenceFact,
    ResumeSlot,
    Vacancy,
    VerificationLevel,
)
from hh_agent.infrastructure.runtime_config import import_resume_text_to_profile
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.cli import main
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server

REF_NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)


def _rich_profile() -> CandidateProfile:
    facts = (
        EvidenceFact(
            "f_py", "v1", "backend",
            "Разработал API на Python и FastAPI с базой PostgreSQL.",
            "Ведущий разработчик", ("Python", "FastAPI", "PostgreSQL"), 3.0, VerificationLevel.HH_TEST,
        ),
        EvidenceFact(
            "f_docker", "v1", "devops",
            "Настроил сборку контейнеров Docker и Linux пайплайнов в GitLab.",
            "Автор конфигурации", ("Docker", "Linux", "GitLab"), 2.0, VerificationLevel.GOSUSLUGI_SKILL,
        ),
        EvidenceFact(
            "f_self", "v1", "backend",
            "Подготовил внутреннюю документацию сервиса.",
            "Участник", ("Docs",), 1.0, VerificationLevel.SELF_DECLARED,
        ),
    )
    slot = ResumeSlot("res_py", "Python Backend", "Developer", True, ("v1",), ("Python", "Docker"), "remote", 240_000, REF_NOW)
    return CandidateProfile(
        "cand_pa", "Тест Кандидат", "cand@example.org", "+79990001122", "@cand_tg", "Москва", "", "Высшее", 4.0,
        True, (), (), (slot,), facts,
    )


def _vac(vid: str, title: str, days_ago: int = 1, *, archived: bool = False, emp: str = "emp_1") -> Vacancy:
    return Vacancy(
        vacancy_id=vid,
        employer_id=emp,
        employer_name="Учебная компания",
        title=title,
        area="Москва",
        work_format="remote",
        professional_role="Developer",
        key_skills=("Python", "PostgreSQL"),
        description="Требуется Python и PostgreSQL.",
        published_at=REF_NOW - timedelta(days=days_ago),
        archived=archived,
    )


def test_story_bank_accumulation_grounding_and_mcp_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    profile = _rich_profile()
    bank = StoryBank()

    # Self-declared facts are rejected when require_verified=True.
    with pytest.raises(ValueError, match="SELF_DECLARED_FACT_REJECTED"):
        bank.add_story(profile, ("f_self",), require_verified=True)

    # 6 SUBMITTED records accumulate >= 2 stories (>= 1 per 3 SUBMITTED).
    submitted = [
        ApplicationRecord(f"v{i}", "emp_1", state=ApplicationState.SUBMITTED, resume_id="res_py")
        for i in range(6)
    ]
    extracted = bank.extract_from_applications(submitted, profile, require_verified=True)
    assert len(extracted) >= 2
    assert len(bank.stories) >= len(submitted) // 3

    ranked = bank.select_stories_for_question("Расскажите о Docker и Linux пайплайнах", n=2)
    assert ranked[0].fact_ids == ("f_docker",)

    adapted = bank.adapt_story(ranked[0], "Как вы строили деплой?", profile)
    assert adapted["draft_only"] is True
    assert adapted["fact_ids"] == ["f_docker"]
    assert adapted["zero_pii"] is True
    assert "cand@example.org" not in json.dumps(adapted)

    # ClaimVerifier rejects ungrounded numbers/claims outside story.fact_ids.
    with pytest.raises(ValueError, match="STORY_ADAPTATION_UNGROUNDED"):
        bank.adapt_story(ranked[0], "Сколько ускорили?", profile, extra_text="Ускорил сборку на 97%.")

    # MCP tool adapt_interview_story (read-only, Zero-PII).
    reg = MCPToolRegistry(profile=profile)
    out = reg.call_tool("adapt_interview_story", {"question": "Опыт с FastAPI", "fact_ids": ["f_py"], "require_verified": True})
    assert out["claim_verified"] is True
    assert out["fact_ids"] == ["f_py"]

    # CLI story-bank round-trip.
    prof_path = tmp_path / "profile.json"
    prof_path.write_text(
        json.dumps(
            {
                "candidate_id": profile.candidate_id,
                "full_name": profile.full_name,
                "email": profile.email,
                "phone": profile.phone,
                "telegram": profile.telegram,
                "city": profile.city,
                "education": profile.education,
                "total_years_experience": profile.total_years_experience,
                "gosuslugi_verified": True,
                "verified_skills": [],
                "experience_variants": [],
                "resume_slots": [
                    {
                        "resume_id": "res_py",
                        "title": "Python Backend",
                        "professional_role": "Developer",
                        "visible_to_all": True,
                        "experience_variant_ids": ["v1"],
                        "key_skills": ["Python"],
                        "work_format": "remote",
                        "desired_salary_rub": 240000,
                        "updated_at": REF_NOW.isoformat(),
                    }
                ],
                "evidence_facts": [
                    {
                        "fact_id": f.fact_id,
                        "experience_variant_id": f.experience_variant_id,
                        "category": f.category,
                        "exact_claim": f.exact_claim,
                        "personal_role": f.personal_role,
                        "skills": list(f.skills),
                        "years_of_experience": f.years_of_experience,
                        "verification_status": f.verification_status.value,
                    }
                    for f in profile.evidence_facts
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert main(["story-bank", "list", "--profile", str(prof_path), "--db", str(tmp_path / "missing.db")]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed["stories"]) == 2


def test_followup_cadence_hitl_and_mcp_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    profile = _rich_profile()
    cadence = FollowupCadence()

    submitted = ApplicationRecord(
        "vac_sub", "emp_1", state=ApplicationState.SUBMITTED, resume_id="res_py",
        submitted_at=REF_NOW - timedelta(days=5), updated_at=REF_NOW - timedelta(days=5),
    )
    sub_actions = cadence.compute_followup_schedule(submitted, now=REF_NOW)
    assert len(sub_actions) == 1
    assert sub_actions[0].action_code == "FIRST_FOLLOWUP"
    assert sub_actions[0].overdue_days == 2
    assert sub_actions[0].auto_send is False

    invited = ApplicationRecord(
        "vac_inv", "emp_1", state=ApplicationState.INVITED, resume_id="res_py",
        submitted_at=REF_NOW - timedelta(days=10), updated_at=REF_NOW - timedelta(days=8),
    )
    assert cadence.compute_followup_schedule(invited, now=REF_NOW)[0].action_code == "INTERVIEW_DEBRIEF"
    assert cadence.compute_followup_schedule(invited, now=REF_NOW, stage_override="OFFER_STAGE")[0].action_code == "COMPETING_OFFER_LEVERAGE"

    paused = ApplicationRecord("vac_p", "emp_1", state=ApplicationState.PAUSED_HUMAN_ACTION)
    assert cadence.compute_followup_schedule(paused, now=REF_NOW) == []
    with pytest.raises(ValueError, match="FOLLOWUP_BLOCKED_BY_PAUSE"):
        cadence.generate_followup_draft(paused, sub_actions[0], profile)

    bank = StoryBank()
    bank.add_story(profile, ("f_py",))
    draft = cadence.generate_followup_draft(submitted, sub_actions[0], profile, story_bank=bank)
    assert draft["draft_only"] is True
    assert draft["auto_send"] is False
    assert set(draft["cited_fact_ids"]) <= {f.fact_id for f in profile.evidence_facts}
    for secret in ("Тест Кандидат", "cand@example.org", "+79990001122", "@cand_tg"):
        assert secret not in draft["draft_text"]

    db_path = tmp_path / "fu.db"
    with SQLiteStateRepository(db_path) as repo:
        repo.upsert_vacancy(_vac("vac_sub", "Python Backend"))
        repo.save_application(submitted)
    reg = MCPToolRegistry(profile=profile, db_path=db_path)
    mcp_res = reg.call_tool("plan_followup_schedule", {"vacancy_id": "vac_sub", "now": REF_NOW.isoformat()})
    assert mcp_res["actions"][0]["action_code"] == "FIRST_FOLLOWUP"
    assert mcp_res["auto_send"] is False

    assert main(["followup", "schedule", "--vacancy-id", "vac_sub", "--db", str(db_path), "--now", REF_NOW.isoformat()]) == 0
    cli_res = json.loads(capsys.readouterr().out)
    assert cli_res["actions"][0]["overdue_days"] == 2


def test_reply_watch_categories_negex_and_ghost_threshold(capsys: pytest.CaptureFixture[str]) -> None:
    clf = ReplyClassifier()
    samples = {
        ReplyCategory.INTERVIEW_INVITE: [
            "Приглашаем вас на собеседование в четверг",
            "Выберите слот для технического интервью",
            "Давайте проведём созвон с тимлидом",
            "We would like to invite you to an interview",
            "Can we schedule a call next week?",
        ],
        ReplyCategory.REJECTION: [
            "К сожалению, вынуждены отказать",
            "Мы выбрали другого кандидата",
            "Позиция закрыта, спасибо за отклик",
            "Не готовы пригласить на собеседование",
            "Unfortunately we decided to move forward with another candidate",
        ],
        ReplyCategory.SALARY_QUESTION: [
            "Уточните ваши ожидания по зарплате net",
            "Какая зарплата на руки вам комфортна?",
            "Какая вилка до вычета налогов?",
            "What is your expected pay range?",
            "Please share your compensation gross expectations",
        ],
        ReplyCategory.REQUEST_MORE_INFO: [
            "Пришлите, пожалуйста, портфолио",
            "Расскажите подробнее про последний проект",
            "Уточните доступность для старта",
            "Could you share more details?",
            "Подскажите дополнительные вопросы по графику",
        ],
    }
    for expected_cat, texts in samples.items():
        for txt in texts:
            res = clf.classify_reply(txt)
            assert res.category is expected_cat, f"{txt!r} -> {res.category}"

    # 5+ GHOST checks: strictly requires >= 30 days silence.
    for silent_days in (30, 31, 45, 60, 90):
        assert clf.classify_reply("", days_since_last_contact=silent_days).category is ReplyCategory.GHOST
    assert clf.classify_reply("", days_since_last_contact=29).category is not ReplyCategory.GHOST

    rec = ApplicationRecord("vac_r", "emp_1", state=ApplicationState.SUBMITTED)
    cls_inv = clf.classify_reply("Приглашаем на собеседование")
    sug = clf.suggest_tracker_update(rec, cls_inv)
    assert rec.state is ApplicationState.SUBMITTED
    assert sug.applied is False
    assert sug.suggested_state == "INVITED"
    assert sug.requires_human_confirmation is True

    assert main(["reply", "classify", "--vacancy-id", "vac_r", "--text", "К сожалению, отказ"]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["classification"]["category"] == "REJECTION"
    assert cli_out["auto_applied"] is False


def test_ghost_jobs_repost_stale_and_tier0_advisory(capsys: pytest.CaptureFixture[str]) -> None:
    profile = import_resume_text_to_profile("Python-разработчик\nОпыт 5 лет\n- Python и PostgreSQL.")
    old_archived = _vac("v_old", "Python Backend Engineer", days_ago=45, archived=True, emp="emp_g")
    reposted = _vac("v_new", "Python Backend Engineer", days_ago=2, archived=False, emp="emp_g")
    unique = _vac("v_uniq", "Senior Data Architect", days_ago=2, archived=False, emp="emp_g")
    stale = _vac("v_stale", "Python Backend Developer", days_ago=35, archived=False, emp="emp_other")

    rep_post = detect_repost(reposted, [old_archived], now=REF_NOW)
    assert rep_post.is_repost is True
    assert "POSSIBLE_REPOST" in rep_post.advisory_flags
    assert "GHOST_JOB_RISK" in rep_post.advisory_flags
    assert rep_post.hard_block is False

    rep_uniq = detect_repost(unique, [old_archived], now=REF_NOW)
    assert rep_uniq.is_repost is False

    assert detect_stale_posting(stale, now=REF_NOW, stale_days=30) is True
    assert detect_stale_posting(reposted, now=REF_NOW, stale_days=30) is False

    t0 = Tier0Filter(ApplicationPolicy(min_salary_rub=0)).evaluate(
        reposted, profile, now=REF_NOW, existing_vacancies=[old_archived],
    )
    assert t0.passed is True
    assert "GHOST_JOB_RISK" in t0.advisory_flags

    assert main(["ghost-jobs", "scan", "--vacancies", "data/fixtures/sample_vacancies_osint.json", "--now", REF_NOW.isoformat()]) == 0
    scan_out = json.loads(capsys.readouterr().out)
    assert scan_out["advisory_only"] is True
    assert scan_out["scanned"] >= 1


def test_offer_stage_contract_salary_gap_mcp_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    contract_text = (
        "Фиксированный оклад выплачивается ежемесячно, премия на усмотрение работодателя.\n\n"
        "Все результаты интеллектуальной собственности, созданные в нерабочее время, переходят компании.\n\n"
        "Запрет на неконкуренцию после увольнения сроком на 12 месяцев.\n\n"
        "Опцион с условием 4-year cliff аннулируется при увольнении.\n\n"
        "Одностороннее расторжение договора без объяснения причин.\n\n"
        "Предоставляется ДМС и оплачиваемый отпуск."
    )
    companion = ContractCompanion()
    clauses = companion.read_contract(contract_text)
    found_types = {c.clause_type for c in clauses}
    assert {"comp", "ip", "non_compete", "equity", "termination", "benefits"} <= found_types
    assert sum(1 for c in clauses if c.red_flag) >= 4
    pack = companion.generate_lawyer_questions(clauses)
    assert pack["disclaimer"] == LEGAL_DISCLAIMER
    assert pack["is_legal_advice"] is False

    analyzer = SalaryGapAnalyzer()
    gap1 = analyzer.analyze(desired=174_000, advertised=199_943, offered=199_943, gross=True)
    assert gap1.offered_net_rub == 173_950
    assert gap1.delta_net_rub == -50
    assert gap1.whole_rubles_exact is True

    gap2 = analyzer.analyze(desired=250_000, advertised=240_000, offered=210_000, same_market=True, competing_offer=260_000)
    assert gap2.geographic_discount_pushback is True
    assert gap2.competing_offer_leverage is True
    assert gap2.delta_vs_advertised_rub == -30_000

    gap3 = analyzer.analyze(desired=200_000, advertised=200_000, offered=215_000)
    assert gap3.delta_net_rub == 15_000
    assert gap3.geographic_discount_pushback is False

    draft = generate_negotiation_draft(gap2, clauses)
    assert draft["draft_only"] is True
    assert draft["auto_send"] is False
    assert draft["disclaimer"] == LEGAL_DISCLAIMER
    assert draft["is_legal_advice"] is False

    reg = MCPToolRegistry(profile=_rich_profile())
    mcp_clauses = reg.call_tool("analyze_contract_clauses", {"contract_text": contract_text})
    assert mcp_clauses["disclaimer"] == LEGAL_DISCLAIMER
    mcp_gap = reg.call_tool("compute_salary_gap", {"desired_net_rub": 174_000, "offered_amount": 199_943, "gross": True})
    assert mcp_gap["delta_net_rub"] == -50

    contract_file = tmp_path / "contract.txt"
    contract_file.write_text(contract_text, encoding="utf-8")
    assert main(["offer", "read", "--file", str(contract_file)]) == 0
    assert json.loads(capsys.readouterr().out)["is_legal_advice"] is False
    assert main(["offer", "salary-gap", "--desired", "174000", "--offered", "199943", "--gross"]) == 0
    assert json.loads(capsys.readouterr().out)["gap"]["delta_net_rub"] == -50


def test_web_after_apply_tab_and_endpoints_csp(tmp_path: Path) -> None:
    profile = _rich_profile()
    db_path = tmp_path / "web_aa.db"
    server, _runtime = create_web_dashboard_server(
        host="127.0.0.1",
        port=0,
        policy=ApplicationPolicy(min_salary_rub=0),
        profile=profile,
        db_path=db_path,
        review_dir=tmp_path / "review",
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        html_body = urlopen(f"http://127.0.0.1:{port}/", timeout=5).read().decode("utf-8")
        assert 'data-tab="after-apply"' in html_body
        assert 'id="panel-after-apply"' in html_body
        assert "<script>" not in html_body
        assert "innerHTML" not in urlopen(f"http://127.0.0.1:{port}/app.js", timeout=5).read().decode("utf-8")

        marker = 'name="hh-csrf" content="'
        csrf = html_body.split(marker, 1)[1].split('"', 1)[0]

        def _post(path: str, payload: dict[str, object]) -> dict[str, object]:
            req = Request(
                f"http://127.0.0.1:{port}{path}",
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Origin": f"http://127.0.0.1:{port}",
                    "X-HH-Agent-CSRF": csrf,
                },
            )
            with urlopen(req, timeout=5) as resp:
                return json.loads(resp.read().decode("utf-8"))

        sb = json.loads(urlopen(f"http://127.0.0.1:{port}/api/story-bank", timeout=5).read().decode("utf-8"))
        assert sb["draft_only"] is True
        gj = json.loads(urlopen(f"http://127.0.0.1:{port}/api/ghost-jobs/scan", timeout=5).read().decode("utf-8"))
        assert gj["advisory_only"] is True

        ad = _post("/api/story-bank/adapt", {"question": "Опыт с Python"})
        assert ad["claim_verified"] is True
        rep = _post("/api/reply/classify", {"vacancy_id": "v1", "text": "Приглашаем на интервью"})
        assert rep["auto_applied"] is False
        off = _post("/api/offer/read", {"contract_text": "Запрет на неконкуренцию после увольнения."})
        assert off["disclaimer"] == LEGAL_DISCLAIMER
        gap = _post("/api/offer/salary-gap", {"desired_net_rub": 174000, "offered_amount": 199943, "gross": True})
        assert gap["gap"]["delta_net_rub"] == -50
    finally:
        server.shutdown()
        server.server_close()
