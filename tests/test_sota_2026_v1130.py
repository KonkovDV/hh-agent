"""Регрессионные тесты v1.13.0 (SOTA 2026): слияние резюме (D2), CAR/STAR коуч фактов (D3), круговая проверка ATS .docx (E2) и порог покрытия критериев (C4)."""

from __future__ import annotations

import json
import re
import threading
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_agent.application.ats_templates import (
    export_adapted_resume_docx,
    extract_docx_plain_text,
    verify_ats_roundtrip,
)
from hh_agent.application.fact_coach import audit_fact_ledger_star_car
from hh_agent.application.local_heuristics import LocalHeuristicLLMProvider
from hh_agent.application.profile_merge import merge_candidate_profiles
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter
from hh_agent.application.sandbox_eval import SandboxConfig, SandboxEvaluator, SandboxItem
from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    EvidenceFact,
    ExecutionMode,
    ExperienceVariant,
    ResumeSlot,
    VerificationLevel,
    VerifiedSkill,
)
from hh_agent.infrastructure.loaders import (
    load_candidate_profile,
    load_json,
    load_vacancies,
    vacancy_from_dict,
)
from hh_agent.infrastructure.profile_history import list_profile_snapshots, save_profile_json
from hh_agent.interfaces.cli import main as cli_main
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server

ROOT = Path(__file__).resolve().parents[1]
REF_NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)


def _make_profile(
    cid: str,
    slot_title: str,
    company: str,
    role: str,
    start: str,
    end: str,
    claims: list[tuple[str, str, tuple[str, ...], VerificationLevel]],
    *,
    email: str = "dev@example.org",
    phone: str = "+79990001122",
    telegram: str = "@dev_handle",
) -> CandidateProfile:
    ev = ExperienceVariant(
        variant_id="exp_1",
        company=company,
        role_title=role,
        version_label="v1",
        start_date=start,
        end_date=end,
    )
    slot = ResumeSlot(
        resume_id="slot_1",
        title=slot_title,
        professional_role=slot_title,
        visible_to_all=True,
        experience_variant_ids=("exp_1",),
        key_skills=tuple({sk for _, _, sks, _ in claims for sk in sks}),
        work_format="remote",
        desired_salary_rub=250000,
        updated_at=REF_NOW,
    )
    facts = tuple(
        EvidenceFact(
            fact_id=f"f_{idx}",
            experience_variant_id="exp_1",
            category="experience",
            exact_claim=claim,
            personal_role=p_role,
            skills=sks,
            verification_status=ver,
        )
        for idx, (claim, p_role, sks, ver) in enumerate(claims, 1)
    )
    return CandidateProfile(
        candidate_id=cid,
        full_name="Тестовый Кандидат",
        email=email,
        phone=phone,
        telegram=telegram,
        city="Москва",
        metro="",
        education="Высшее",
        total_years_experience=5.0,
        gosuslugi_verified=True,
        verified_skills=(VerifiedSkill("Python", VerificationLevel.SELF_DECLARED),),
        experience_variants=(ev,),
        resume_slots=(slot,),
        evidence_facts=facts,
    )


def test_multi_resume_merge_preserves_slots_deduplicates_facts_and_flags_date_conflicts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p1 = _make_profile(
        "cand_1",
        "Python Backend Developer",
        "Финтех Лаб",
        "Senior Python Developer",
        "2022-01",
        "2025-12",
        [
            (
                "Спроектировал платёжный сервис на Python и FastAPI с нагрузкой 1200 RPS.",
                "Автор архитектуры",
                ("Python", "FastAPI"),
                VerificationLevel.SELF_DECLARED,
            ),
            (
                "Оптимизировал запросы PostgreSQL за счёт составных индексов.",
                "",
                ("PostgreSQL",),
                VerificationLevel.SELF_DECLARED,
            ),
        ],
    )
    p2 = _make_profile(
        "cand_1",
        "Tech Lead / Архитектор",
        "Финтех Лаб",
        "Senior Python Developer",
        "2022-03",  # намеренное расхождение даты начала по той же компании и роли
        "2025-12",
        [
            (
                "Спроектировал платёжный сервис   на Python и FastAPI с нагрузкой 1200 RPS.",
                "Ведущий инженер",
                ("Python", "FastAPI", "Docker"),
                VerificationLevel.GITHUB_PUBLIC,
            ),
            (
                "Руководил командой из 6 разработчиков и выстроил CI/CD в GitLab.",
                "Тимлид",
                ("GitLab", "CI/CD"),
                VerificationLevel.ETK_VERIFIED,
            ),
        ],
        email="lead@example.org",
    )

    res = merge_candidate_profiles([p1, p2], now=REF_NOW)
    assert res.sources_count == 2
    assert res.slots_after == 2  # оба ролевых слота сохранены!
    assert res.facts_before == 4 and res.facts_after == 3 and res.duplicates_merged == 1
    assert len(res.date_conflicts) == 1
    assert res.date_conflicts[0].company == "Финтех Лаб"
    assert len(res.date_conflicts[0].periods) == 2

    # Проверим сохранение лучшего статуса верификации и объединения навыков на дубликате
    dedup_fact = res.merged_profile.evidence_facts[0]
    assert dedup_fact.verification_status is VerificationLevel.GITHUB_PUBLIC
    assert "Docker" in dedup_fact.skills and dedup_fact.personal_role == "Автор архитектуры"
    assert res.merged_profile.email == "lead@example.org"

    # Проверим CLI `merge-resumes --preview` -> `--confirm` + сохранение снимка предыдущего профиля
    f1 = tmp_path / "cv_backend.md"
    f2 = tmp_path / "cv_lead.md"
    out_prof = tmp_path / "merged_profile.json"
    save_profile_json(p1, out_prof)
    f1.write_text(
        "Python Backend Developer\nОпыт работы 5 лет\n- Спроектировал API на Python и FastAPI.\n",
        encoding="utf-8",
    )
    f2.write_text(
        "Tech Lead\nОпыт работы 5 лет\n- Выстроил процессы CI/CD в GitLab и Docker.\n- Спроектировал API на Python и FastAPI.\n",
        encoding="utf-8",
    )
    capsys.readouterr()
    assert (
        cli_main(
            [
                "merge-resumes",
                "--files",
                str(f1),
                str(f2),
                "--include-current",
                "--out",
                str(out_prof),
                "--preview",
            ]
        )
        == 0
    )
    prev_json = json.loads(capsys.readouterr().out)
    assert prev_json["merge_summary"]["sources_count"] == 3
    rev = prev_json["revision"]

    assert (
        cli_main(
            [
                "merge-resumes",
                "--files",
                str(f1),
                str(f2),
                "--include-current",
                "--out",
                str(out_prof),
                "--confirm",
                rev,
            ]
        )
        == 0
    )
    saved_out = json.loads(capsys.readouterr().out)
    assert saved_out["merge_summary"]["slots_after"] >= 2
    assert len(list_profile_snapshots(out_prof)) == 1  # предыдущий профиль сохранён в историю!


def test_star_car_fact_coach_detects_blurred_role_naked_pct_and_strong_car(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prof = _make_profile(
        "cand_coach",
        "Python-разработчик",
        "Компания А",
        "Разработчик",
        "2023-01",
        "2026-01",
        [
            (
                "Спроектировал сервис биллинга на Python и PostgreSQL (1500 RPS), сократив задержку с 180 до 75 мс за счёт составных индексов.",
                "Ведущий разработчик",
                ("Python", "PostgreSQL"),
                VerificationLevel.SELF_DECLARED,
            ),
            (
                "Участвовал в разработке микросервиса уведомлений вместе с командой.",
                "",
                ("Python",),
                VerificationLevel.SELF_DECLARED,
            ),
            (
                "Улучшил показатели на 99%.",
                "",
                (),
                VerificationLevel.SELF_DECLARED,
            ),
            (
                "Занимался поддержкой процессов и работой с документами.",
                "",
                (),
                VerificationLevel.SELF_DECLARED,
            ),
        ],
    )
    vacs = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")
    report = audit_fact_ledger_star_car(prof, vacs[0])
    assert report["total_facts"] == 4
    assert report["strong_car_count"] == 1
    tiers = {f["fact_id"]: f["tier"] for f in report["facts"]}
    assert tiers["f_1"] == "STRONG_CAR"
    assert tiers["f_2"] == "BLURRED_PERSONAL_ROLE"
    assert tiers["f_3"] == "UNGROUNDED_METRIC_CONTEXT"
    assert tiers["f_4"] == "PASSIVE_DUTY"
    assert report["priority_questions"]

    # Проверим CLI `coach-facts` и Web `/api/profile/merge-preview` + `/api/profile/coach-facts`
    capsys.readouterr()
    assert cli_main(["coach-facts", "--vacancy-id", "osint_fintech_fresh"]) == 0
    cli_coach = json.loads(capsys.readouterr().out)
    assert cli_coach["total_facts"] > 0

    prof_path = tmp_path / "web_prof.json"
    save_profile_json(prof, prof_path)
    srv, runtime = create_web_dashboard_server(
        policy=ApplicationPolicy(mode=ExecutionMode.APPROVAL),
        profile=prof,
        db_path=tmp_path / "coach.db",
        review_dir=tmp_path / "rw_coach",
        host="127.0.0.1",
        port=0,
        profile_path=prof_path,
        llm_mode="heuristic",
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        html_body = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
        m_csrf = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', html_body)
        assert m_csrf is not None
        headers = {"Content-Type": "application/json", "X-HH-Agent-CSRF": m_csrf.group(1)}

        req_coach = urllib.request.Request(
            f"{base}/api/profile/coach-facts",
            data=b"{}",
            method="POST",
            headers=headers,
        )
        web_coach = json.loads(urllib.request.urlopen(req_coach).read().decode("utf-8"))
        assert web_coach["total_facts"] == 4 and web_coach["strong_car_count"] == 1

        merge_body = {"raw_text": "Data Engineer\nОпыт работы 4 года\n- Построил витрины в ClickHouse и Airflow.\n"}
        req_prev = urllib.request.Request(
            f"{base}/api/profile/merge-preview",
            data=json.dumps(merge_body).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        m_prev = json.loads(urllib.request.urlopen(req_prev).read().decode("utf-8"))
        assert m_prev["merge_summary"]["slots_after"] == 2

        req_commit = urllib.request.Request(
            f"{base}/api/profile/merge",
            data=json.dumps({**merge_body, "revision": m_prev["revision"]}).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        m_done = json.loads(urllib.request.urlopen(req_commit).read().decode("utf-8"))
        assert m_done["slots_count"] == 2 and m_done["facts_count"] == 5
    finally:
        runtime.autopilot.stop()
        srv.shutdown()
        srv.server_close()


def test_ats_docx_roundtrip_verifies_single_column_contact_scope_and_number_whitelist(
    capsys: pytest.CaptureFixture[str],
) -> None:
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    vacs = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")
    pkg = ZeroFabricationResumeAdapter().adapt(
        vacs[0], prof, contact_channels=["email"], now=REF_NOW
    )
    docx_bytes = export_adapted_resume_docx(pkg, prof, contact_channels=["email"])
    plain = extract_docx_plain_text(docx_bytes)
    assert pkg.target_title in plain
    assert prof.email in plain
    assert prof.phone not in plain and prof.telegram not in plain

    audit = verify_ats_roundtrip(pkg, prof, contact_channels=["email"], docx_bytes=docx_bytes)
    assert audit["passed"] is True
    assert audit["single_column_no_tables"] is True
    assert audit["cyrillic_preserved"] is True
    assert audit["facts_roundtrip_100pct"] is True
    assert audit["reading_order_preserved"] is True
    assert audit["contact_scope_enforced"] is True
    assert audit["zero_ungrounded_numbers"] is True

    capsys.readouterr()
    assert cli_main(["verify-ats", "--vacancy-id", "osint_fintech_fresh", "--contact-scope", "email"]) == 0
    cli_audit = json.loads(capsys.readouterr().out)
    assert cli_audit["passed"] is True and cli_audit["contact_scope_enforced"] is True


def test_sandbox_domain_coverage_gate_and_browser_star_car_coach() -> None:
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    raw_multi = load_json(ROOT / "data/fixtures/sandbox_multidomain.json")
    items = [
        SandboxItem(vacancy=vacancy_from_dict(r["vacancy"]), ground_truth_outcome=r["ground_truth_outcome"])
        for r in raw_multi
    ]
    ev = SandboxEvaluator(llm_factory=LocalHeuristicLLMProvider)
    ungated = ev.evaluate_config(
        SandboxConfig(
            "ungated",
            ApplicationPolicy(min_salary_rub=160000, min_tier1_score=0.35),
            tier1_blend_weight=0.0,
            min_criteria_for_reorder=0,
        ),
        items,
        prof,
        k=5,
        now=REF_NOW,
    )
    gated = ev.evaluate_config(
        SandboxConfig(
            "gated",
            ApplicationPolicy(min_salary_rub=160000, min_tier1_score=0.35),
            tier1_blend_weight=0.0,
            min_criteria_for_reorder=5,
        ),
        items,
        prof,
        k=5,
        now=REF_NOW,
    )
    assert ungated.ndcg_at_k == 0.5839
    assert gated.ndcg_at_k >= 0.792
    assert gated.tie_averaged_ndcg >= 0.792

    # Проверим браузерный коуч CAR/STAR и дедупликацию в site/try.js без innerHTML
    try_html = (ROOT / "site/try.html").read_text(encoding="utf-8")
    try_js = (ROOT / "site/try.js").read_text(encoding="utf-8")
    assert 'id="try-merge-btn"' in try_html and "connect-src 'none'" in try_html
    assert "auditResumeBullets" in try_js and "deduplicateResumeLines" in try_js
    assert "tryExtractJobPostingHtml" in try_js
    assert "innerHTML" not in try_js


def test_headhunter_topic_sota_jobposting_html_ceiling_fork_cis_fx_and_compact_express(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from hh_agent.application.express import analyze_vacancy_express
    from hh_agent.application.radar_tools import VacancyRedFlagDetector, parse_hh_jobposting_html
    from hh_agent.domain.models import SalaryRange, Vacancy
    from hh_agent.domain.salary_tax import normalize_salary_to_rub

    # 1. HTML с ложной шаблонной строкой «Вакансия в архиве», но живым JobPosting validThrough
    open_html = """<!doctype html><html><head><title>Python Developer</title>
    <script type="application/ld+json">
    {
      "@context": "https://schema.org",
      "@type": "JobPosting",
      "identifier": {"@type": "PropertyValue", "value": "139441388"},
      "title": "Senior Python Developer (FastAPI)",
      "description": "<p>Нужны Python, FastAPI, PostgreSQL и Docker.</p>",
      "datePosted": "2026-12-20T10:00:00+03:00",
      "validThrough": "2027-01-20T23:59:59+03:00",
      "jobLocationType": "TELECOMMUTE",
      "hiringOrganization": {"@type": "Organization", "name": "ФинТех Лаб"},
      "jobLocation": {"@type": "Place", "address": {"addressLocality": "Москва"}},
      "baseSalary": {"@type": "MonetaryAmount", "currency": "RUR", "value": {"maxValue": 320000}}
    }
    </script></head><body><div class="tmpl-hidden">Вакансия в архиве</div></body></html>"""
    open_res = parse_hh_jobposting_html(open_html, now=REF_NOW)
    assert open_res["status"] == "OPEN" and open_res["is_open"] is True
    assert open_res["template_archive_trap_ignored"] is True
    vac = open_res["vacancy"]
    assert vac.vacancy_id == "139441388" and vac.archived is False and vac.work_format == "remote"
    assert vac.salary is not None and vac.salary.from_amount is None and vac.salary.to_amount == 320000

    # 2. Вилка «только потолок» (CEILING_ONLY_SALARY_FORK)
    rf = VacancyRedFlagDetector().analyze(vac)
    assert any(f.code == "CEILING_ONLY_SALARY_FORK" for f in rf.findings)

    # 3. Просроченный validThrough -> CLOSED_EXPIRED и код возврата CLI 4
    expired_html = open_html.replace("2027-01-20T23:59:59+03:00", "2026-11-01T00:00:00+03:00")
    html_file = tmp_path / "closed_hh.html"
    html_file.write_text(expired_html, encoding="utf-8")
    capsys.readouterr()
    assert cli_main(["check-vacancy-html", "--file", str(html_file), "--now", REF_NOW.isoformat()]) == 4
    closed_cli = json.loads(capsys.readouterr().out)
    assert closed_cli["status"] == "CLOSED_EXPIRED" and closed_cli["is_open"] is False

    # 4. Мультивалютная нормализация СНГ (KZT -> RUB gross/net) и компактный режим Express
    fx_kzt = normalize_salary_to_rub(1_500_000, 2_000_000, "KZT", gross=True)
    assert fx_kzt["supported_currency"] is True and fx_kzt["is_fx_estimate"] is True
    assert fx_kzt["rub_gross_from"] == 285_000 and fx_kzt["rub_net_from"] > 230_000

    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    kz_vac = Vacancy(
        vacancy_id="hh_kz_001",
        employer_id="emp_kz_1",
        employer_name="Almaty FinTech",
        title="Python Backend Engineer",
        area="Алматы",
        work_format="remote",
        professional_role="Программист",
        key_skills=("Python", "FastAPI", "PostgreSQL"),
        description="Обязательно: Python, FastAPI, PostgreSQL, Docker.",
        published_at=REF_NOW,
        salary=SalaryRange(from_amount=1_500_000, to_amount=2_000_000, currency="KZT", gross=True),
    )
    full_exp = analyze_vacancy_express(kz_vac, prof, now=REF_NOW, compact=False)
    comp_exp = analyze_vacancy_express(kz_vac, prof, now=REF_NOW, compact=True)
    assert full_exp["salary_normalized"]["currency"] == "KZT"
    assert len(json.dumps(comp_exp, ensure_ascii=False)) < len(json.dumps(full_exp, ensure_ascii=False)) * 0.5
    assert comp_exp["verdict"] == full_exp["verdict"]
    assert (ROOT / "examples/skills/hh-agent/SKILL.md").is_file()
