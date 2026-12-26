"""Оффлайн-тесты SOTA-механизмов hh-agent v1.2.0 (FSP Talent, GitHub, Product Radar)."""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from hh_agent.application.ats_templates import (
    escape_latex,
    export_adapted_resume_json_resume,
    export_adapted_resume_latex,
    preview_llm_payload,
)
from hh_agent.application.market_intelligence import (
    MROT_2026_GROSS_RUB,
    RELOCATION_CITY_CREDIT,
    compare_offers,
    compute_employer_responsiveness,
    compute_funnel_pulse,
    compute_salary_quartiles,
    score_vacancy_multidim,
    select_contact_scope,
)
from hh_agent.application.radar_tools import VacancyRedFlagDetector
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter
from hh_agent.application.skill_graph import (
    RELATED_CREDIT,
    SKILL_TRUST,
    analyze_career_gap,
    build_candidate_skill_trust,
    explain_neighbor_edge,
    score_directed_skill_coverage,
)
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    CandidateProfile,
    EvidenceFact,
    ExecutionMode,
    ExperienceVariant,
    ResumeSlot,
    SalaryRange,
    Vacancy,
    VerificationLevel,
    VerifiedSkill,
)
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def _make_profile(
    *,
    city: str = "Москва",
    skills: tuple[str, ...] = ("PostgreSQL", "Python"),
    verified: tuple[VerifiedSkill, ...] = (),
    desired_salary_rub: int | None = 275_000,
) -> CandidateProfile:
    return CandidateProfile(
        candidate_id="cand_v120",
        full_name="Кандидат Тестовый",
        email="candidate@example.invalid",
        phone="+7-000-000-00-01",
        telegram="@candidate_demo",
        city=city,
        metro="Тверская",
        education="МГУ, ВМК",
        total_years_experience=5.0,
        gosuslugi_verified=True,
        verified_skills=verified,
        experience_variants=(
            ExperienceVariant(
                variant_id="exp_1",
                company="ТестТех",
                role_title="Backend Engineer",
                version_label="v1",
                start_date="2022-01",
            ),
        ),
        resume_slots=(
            ResumeSlot(
                resume_id="res_1",
                title="Python Backend Engineer",
                professional_role="Программист, разработчик",
                visible_to_all=True,
                experience_variant_ids=("exp_1",),
                key_skills=skills,
                work_format="remote",
                desired_salary_rub=desired_salary_rub,
                updated_at=NOW,
            ),
        ),
        evidence_facts=(
            EvidenceFact(
                fact_id="fact_pg",
                experience_variant_id="exp_1",
                category="backend",
                exact_claim="Оптимизировал запросы в PostgreSQL и ускорил отчёты на 35%",
                personal_role="Backend Engineer",
                skills=skills,
                years_of_experience=4.0,
                verification_status=VerificationLevel.SELF_DECLARED,
            ),
        ),
    )


def _make_vac(
    vid: str,
    *,
    title: str = "Python Backend Engineer",
    area: str = "Москва",
    work_format: str = "remote",
    key_skills: tuple[str, ...] = ("Python", "SQL"),
    description: str = "Разработка сервисов.",
    salary: SalaryRange | None = None,
    age_days: int = 2,
) -> Vacancy:
    return Vacancy(
        vacancy_id=vid,
        employer_id=f"emp_{vid}",
        employer_name=f"Компания {vid}",
        title=title,
        area=area,
        work_format=work_format,
        professional_role="Программист, разработчик",
        key_skills=key_skills,
        description=description,
        published_at=NOW - timedelta(days=age_days),
        salary=salary,
    )


def _http_call(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers.items()), resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read().decode("utf-8", errors="replace")


def _extract_csrf(base_url: str) -> str:
    st, _, html_body = _http_call(f"{base_url}/")
    assert st == 200
    m = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', html_body)
    assert m is not None
    return m.group(1)


def test_directed_skill_graph_implication_asymmetry_career_gap_and_neighbor_edge() -> None:
    profile = _make_profile(skills=("PostgreSQL", "Python"))
    trust = build_candidate_skill_trust(profile)
    assert trust["postgresql"] == "fact_quoted"

    forward = score_directed_skill_coverage(["sql"], trust)
    assert "sql" in forward.matched_implied
    assert forward.matched_implied["sql"] == ("postgresql", round(0.85 * SKILL_TRUST["fact_quoted"], 4))
    assert forward.coverage_ratio == 1.0

    # Обратное направление sql -> postgresql НЕ является импликацией, а только RELATED_CREDIT
    reverse = score_directed_skill_coverage(["postgresql"], {"sql": "fact_quoted"})
    assert "postgresql" not in reverse.matched_implied
    assert reverse.matched_related["postgresql"] == ("sql", round(RELATED_CREDIT * SKILL_TRUST["fact_quoted"], 4))
    assert reverse.coverage_ratio == 0.0

    vacs = [
        _make_vac("v1", key_skills=("sql", "kubernetes")),
        _make_vac("v2", key_skills=("postgresql", "kubernetes")),
        _make_vac("v3", key_skills=("sql", "docker")),
    ]
    gap = analyze_career_gap(profile, vacs)
    assert gap.vacancies_analyzed == 3
    assert gap.top_unlock_skill == "kubernetes"
    assert gap.top_unlock_count == 2
    assert all(item.skill != "sql" for item in gap.ranked_gaps)

    edge = explain_neighbor_edge(
        [("skills", "Направленный стек", 1.2), ("comp", "Компенсация", 0.9)],
        [("skills", "Направленный стек", 1.2), ("comp", "Компенсация", 0.7)],
    )
    assert edge is not None
    assert edge["key"] == "comp"
    assert edge["points"] == 0.2
    assert "Компенсация" in edge["text"]


def test_employer_responsiveness_wilson_right_censoring_and_salary_market_guards() -> None:
    # Мало данных (n < 5)
    few = [(NOW - timedelta(days=15), NOW - timedelta(days=12))] * 4
    r_few = compute_employer_responsiveness(few, now=NOW)
    assert r_few["shown"] is False and r_few["n"] == 4 and r_few["note"] == "мало данных"

    # Right-censoring: свежие (<7д) непросмотренные отклики исключаются
    fresh_unseen = [(NOW - timedelta(days=2), None)] * 5
    r_fresh = compute_employer_responsiveness(fresh_unseen, now=NOW)
    assert r_fresh["shown"] is False and r_fresh["n"] == 0

    mixed = [
        (NOW - timedelta(days=20), NOW - timedelta(days=18)),
        (NOW - timedelta(days=18), NOW - timedelta(days=15)),
        (NOW - timedelta(days=16), NOW - timedelta(days=12)),
        (NOW - timedelta(days=14), NOW - timedelta(days=13)),
        (NOW - timedelta(days=12), None),  # старше 7д -> считается как отсутствие ответа
        (NOW - timedelta(days=2), None),   # моложе 7д -> right-censored
    ]
    r_ok = compute_employer_responsiveness(mixed, now=NOW)
    assert r_ok["shown"] is True
    assert r_ok["n"] == 5
    assert r_ok["count"] == 4
    assert 0.0 < r_ok["wilson_lower"] < 0.8
    assert r_ok["median_days"] == 2.5

    vacs = [
        _make_vac("mrot", salary=SalaryRange(from_amount=20_000, to_amount=25_000, currency="RUR", gross=False)),
        _make_vac("low", salary=SalaryRange(from_amount=40_000, to_amount=50_000, currency="RUR", gross=False)),
        _make_vac("wide", salary=SalaryRange(from_amount=100_000, to_amount=400_000, currency="RUR", gross=False)),
        _make_vac("mid1", salary=SalaryRange(from_amount=250_000, to_amount=270_000, currency="RUR", gross=False)),
        _make_vac("mid2", salary=SalaryRange(from_amount=260_000, to_amount=280_000, currency="RUR", gross=False)),
        _make_vac("mid3", salary=SalaryRange(from_amount=270_000, to_amount=290_000, currency="RUR", gross=False)),
        _make_vac("susp", salary=SalaryRange(from_amount=900_000, to_amount=1_000_000, currency="RUR", gross=False)),
    ]
    q = compute_salary_quartiles(vacs, candidate_target_rub=275_000)
    assert q["shown"] is True
    assert q["mrot_2026_gross_rub"] == MROT_2026_GROSS_RUB
    assert "mrot" in q["below_mrot_ids"]
    assert "wide" in q["wide_fork_ids"]
    assert "low" in q["below_market_ids"]
    assert "susp" in q["suspicious_ids"]
    assert q["candidate_band"] == "through_p75"


def test_funnel_pulse_contact_scope_and_extended_red_flags_mrot_fork() -> None:
    records = [
        ApplicationRecord(
            vacancy_id="c1",
            employer_id="e1",
            state=ApplicationState.INVITED,
            submitted_at=NOW - timedelta(days=5),
            updated_at=NOW - timedelta(days=3),
            created_at=NOW - timedelta(days=5),
        ),
        ApplicationRecord(
            vacancy_id="c2",
            employer_id="e2",
            state=ApplicationState.SUBMITTED,
            submitted_at=NOW - timedelta(days=4),
            updated_at=NOW - timedelta(days=4),
            created_at=NOW - timedelta(days=4),
        ),
        ApplicationRecord(
            vacancy_id="p1",
            employer_id="e3",
            state=ApplicationState.VIEWED,
            submitted_at=NOW - timedelta(days=40),
            updated_at=NOW - timedelta(days=38),
            created_at=NOW - timedelta(days=40),
        ),
    ]
    pulse = compute_funnel_pulse(records, now=NOW, days=30)
    assert pulse["current"]["submitted"] == 2
    assert pulse["current"]["invited"] == 1
    assert pulse["current"]["invite_rate"] == 0.5
    assert pulse["previous"]["submitted"] == 1
    assert pulse["previous"]["viewed"] == 1
    assert pulse["previous"]["view_rate"] == 1.0

    profile = _make_profile()
    scoped = select_contact_scope(profile, channels=("email",))
    assert scoped["shared_channels"] == ["email"]
    assert "telegram" in scoped["omitted_channels"]
    assert "phone" in scoped["omitted_channels"]
    assert scoped["contacts"]["email"] == "candidate@example.invalid"
    assert scoped["contacts"]["telegram"] is None
    assert scoped["contacts"]["phone"] is None

    scam_vac = _make_vac(
        "scam",
        description="Оплатите рассмотрение заявки перед собеседованием.",
        salary=SalaryRange(from_amount=10_000, to_amount=20_000, currency="RUR", gross=True),
    )
    fork_vac = _make_vac(
        "fork",
        salary=SalaryRange(from_amount=100_000, to_amount=400_000, currency="RUR", gross=False),
    )
    det = VacancyRedFlagDetector()
    rf_scam = det.analyze(scam_vac)
    codes_scam = {f.code for f in rf_scam.findings}
    assert "PAYMENT_FROM_CANDIDATE" in codes_scam
    assert "BELOW_MROT_2026" in codes_scam
    rf_fork = det.analyze(fork_vac)
    assert "WIDE_SALARY_FORK" in {f.code for f in rf_fork.findings}


def test_multidim_scorecard_a_to_f_and_offer_comparator() -> None:
    profile = _make_profile(city="Москва", skills=("Python", "PostgreSQL"))
    remote_good = _make_vac(
        "v_good",
        area="Москва",
        work_format="remote",
        key_skills=("Python", "SQL"),
        salary=SalaryRange(from_amount=300_000, to_amount=340_000, currency="RUR", gross=False),
    )
    other_city = _make_vac(
        "v_other",
        area="Казань",
        work_format="office",
        key_skills=("Python", "Go"),
        salary=SalaryRange(from_amount=180_000, to_amount=200_000, currency="RUR", gross=False),
    )
    card_stay = score_vacancy_multidim(other_city, profile, relocation_ready=False, now=NOW)
    card_reloc = score_vacancy_multidim(other_city, profile, relocation_ready=True, now=NOW)
    assert len(card_stay.dimensions) == 6
    assert all(1.0 <= v <= 5.0 for v in card_stay.dimensions.values())
    assert card_stay.grade in {"A", "B", "C", "D", "F"}
    assert card_reloc.dimensions["format_location"] == round(1.0 + 4.0 * RELOCATION_CITY_CREDIT, 3)
    assert card_reloc.overall_5 > card_stay.overall_5

    comp = compare_offers(
        [other_city, remote_good],
        profile,
        perks_by_id={"v_good": ["dms", "learning"]},
        now=NOW,
    )
    assert comp["count"] == 2
    assert comp["ranked"][0]["vacancy_id"] == "v_good"
    assert comp["ranked"][0]["perks"] == ["ДМС", "Бюджет на обучение"]
    assert comp["ranked"][0]["neighbor_edge"] is not None


def test_latex_json_resume_export_and_prompt_transparency_model_text() -> None:
    profile = _make_profile(skills=("Python", "PostgreSQL", "Docker"))
    vac = _make_vac(
        "v_exp",
        title="Backend & Data Engineer 100% #1",
        key_skills=("Python", "PostgreSQL"),
        description="Нужен Python и PostgreSQL для сервисов.",
    )
    pkg = ZeroFabricationResumeAdapter().adapt(vac, profile)

    assert escape_latex(r"a\&%$#_{}~^b") == (
        r"a\textbackslash{}\&\%\$\#\_\{\}\textasciitilde{}\textasciicircum{}b"
    )
    tex = export_adapted_resume_latex(pkg, profile, contact_channels=("email",))
    assert r"\documentclass[10pt,a4paper]{article}" in tex
    assert "candidate@example.invalid" in tex
    assert "@candidate_demo" not in tex
    assert "+7-000-000-00-01" not in tex
    assert f"grounded={pkg.truth_grounded}" in tex

    jr = export_adapted_resume_json_resume(pkg, profile, contact_channels=("email",))
    assert jr["basics"]["email"] == "candidate@example.invalid"
    assert "phone" not in jr["basics"]
    assert "profiles" not in jr["basics"]
    assert jr["meta"]["truth_grounded"] == pkg.truth_grounded
    assert jr["meta"]["shared_contact_channels"] == ["email"]

    raw = (
        f"Меня зовут {profile.full_name}, почта {profile.email}, "
        f"тел {profile.phone}, тг {profile.telegram}. Опыт Python."
    )
    preview = preview_llm_payload(raw, profile)
    assert profile.full_name not in preview["model_text"]
    assert profile.email not in preview["model_text"]
    assert profile.phone not in preview["model_text"]
    assert profile.telegram not in preview["model_text"]
    assert preview["pii_removed_count"] >= 4


def test_v120_mcp_24_tools_and_web_career_os_endpoints(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    raw_vacs = load_json(ROOT / "data" / "fixtures" / "sample_vacancies_osint.json")
    policy = ApplicationPolicy(
        mode=ExecutionMode.APPROVAL,
        min_tier1_score=0.1,
        consider_threshold=0.1,
        strong_fit_threshold=0.2,
        work_window_start_hour=0,
        work_window_end_hour=24,
    )
    registry = MCPToolRegistry(policy=policy, profile=profile)
    tools = registry.list_tools()
    assert len(tools) == 24
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"] is True

    new_calls = [
        ("analyze_career_gap", {"vacancies": raw_vacs}),
        ("get_market_pulse_and_quartiles", {"vacancies": raw_vacs, "days": 30}),
        ("compare_offers_and_scorecard", {"vacancies": raw_vacs, "relocation_ready": True}),
    ]
    for name, args in new_calls:
        resp = registry.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
        )
        assert resp is not None
        assert resp["result"]["isError"] is False
        assert "structuredContent" in resp["result"]

    server, _ = create_web_dashboard_server(
        policy=policy,
        profile=profile,
        db_path=tmp_path / "v120.db",
        review_dir=tmp_path / "rev120",
        host="127.0.0.1",
        port=0,
        enable_mcp=True,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        csrf = _extract_csrf(base)
        hdrs = {"X-HH-Agent-CSRF": csrf}

        batch = (
            "Senior Python Backend (FastAPI, PostgreSQL, Docker) в АльфаТест. Удаленка, 260-320к net. @hr_a\n"
            "---\n"
            "Python Data Engineer (SQL, Airflow, Kubernetes) в БетаТест. Удаленка, 240-300к net. @hr_b"
        )
        st_b, _, body_b = _http_call(
            f"{base}/api/ingest/batch",
            method="POST",
            body={"raw_batch": batch, "channel": "@demo_jobs"},
            headers=hdrs,
        )
        assert st_b == 200
        comp = json.loads(body_b)
        assert comp["count"] == 2
        vid = comp["ranked"][0]["vacancy_id"]

        st_gap, _, body_gap = _http_call(f"{base}/api/career-gap", method="POST", body={}, headers=hdrs)
        assert st_gap == 200 and "ranked_gaps" in json.loads(body_gap)

        st_mp, _, body_mp = _http_call(f"{base}/api/market-pulse")
        assert st_mp == 200
        mp = json.loads(body_mp)
        assert "salary_quartiles" in mp and "funnel_pulse" in mp and "employer_responsiveness" in mp

        st_sc, _, body_sc = _http_call(f"{base}/api/scorecard", method="POST", body={"relocation_ready": True}, headers=hdrs)
        assert st_sc == 200 and json.loads(body_sc)["count"] >= 2

        st_pr, _, body_pr = _http_call(
            f"{base}/api/prompt-preview",
            method="POST",
            body={"text": f"Контакт: {profile.email}, {profile.telegram}"},
            headers=hdrs,
        )
        assert st_pr == 200
        pr_data = json.loads(body_pr)
        assert profile.email not in pr_data["model_text"]
        assert profile.telegram not in pr_data["model_text"]

        st_tex, tex_hdrs, body_tex = _http_call(f"{base}/api/resume-tex/{vid}?channels=email")
        assert st_tex == 200
        assert "tex" in tex_hdrs.get("Content-Type", "")
        assert r"\documentclass" in body_tex

        st_jr, jr_hdrs, body_jr = _http_call(f"{base}/api/resume-json/{vid}?channels=email")
        assert st_jr == 200
        assert "json" in jr_hdrs.get("Content-Type", "")
        jr = json.loads(body_jr)
        assert jr["meta"]["shared_contact_channels"] == ["email"]
    finally:
        server.shutdown()
        server.server_close()
