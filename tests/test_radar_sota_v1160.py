"""Тесты улучшений по триажу Product Radar и конкурентного ландшафта (v1.16.0)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_agent.application.blind_eval import (
    BlindBundle,
    BlindEvalPair,
    ReviewerLabel,
    ReviewerSheet,
    blind_eval_report_to_dict,
    compute_bundle_sha256,
    evaluate_blind_bundle,
    reconcile_reviewer_sheets,
)
from hh_agent.application.draft_review import build_screening_gap_report, describe_card_funnel_stage
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    CandidateProfile,
    EvidenceFact,
    ResumeSlot,
    SalaryRange,
    Vacancy,
    VerificationLevel,
)
from hh_agent.infrastructure.career_page_import import import_career_feed
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.cli import main as cli_main
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server

ROOT = Path(__file__).resolve().parents[1]


def _profile(now: datetime) -> CandidateProfile:
    fact = EvidenceFact(
        "f_py",
        "exp_1",
        "backend",
        "Разработал API на Python и FastAPI с PostgreSQL.",
        "Спроектировал схему БД и эндпоинты",
        ("Python", "FastAPI", "PostgreSQL"),
        4.0,
        VerificationLevel.HH_TEST,
    )
    return CandidateProfile(
        "c_rad",
        "Тест Кандидат",
        "r@example.org",
        "+70000000000",
        "@test_rad",
        "Москва",
        "",
        "Высшее",
        4.0,
        False,
        (),
        (),
        (
            ResumeSlot(
                "s1",
                "Python-разработчик",
                "Специалист",
                True,
                ("exp_1",),
                ("Python", "FastAPI", "PostgreSQL"),
                "remote",
                200_000,
                now,
            ),
        ),
        (fact,),
    )


def test_career_feed_importer_dedup_archive_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    db_path = tmp_path / "feed.db"
    inbox = tmp_path / "inbox"
    feed_json = tmp_path / "jobs.json"
    jobs_v1 = {
        "jobs": [
            {
                "id": "j1",
                "title": "Python Engineer",
                "company": "Учебная Фирма А",
                "location": "Москва",
                "work_format": "remote",
                "salary_from": 220000,
                "salary_to": 300000,
                "currency": "RUR",
                "gross": False,
                "status": "open",
                "published_at": (now - timedelta(days=2)).isoformat(),
                "skills": ["Python", "FastAPI"],
                "description": "Разработка API на Python и FastAPI.",
            },
            {
                "id": "j1",
                "title": "Python Engineer",
                "company": "Учебная Фирма А",
                "location": "Москва",
                "work_format": "remote",
                "salary_from": 220000,
                "salary_to": 300000,
                "currency": "RUR",
                "gross": False,
                "status": "open",
                "published_at": (now - timedelta(days=2)).isoformat(),
                "skills": ["Python", "FastAPI"],
                "description": "Разработка API на Python и FastAPI.",
            },
            {
                "id": "j_stale",
                "title": "Old Role",
                "company": "Учебная Фирма Б",
                "status": "open",
                "published_at": (now - timedelta(days=45)).isoformat(),
                "description": "Старое объявление.",
            },
            {
                "title": "",
                "description": "Невалидная запись без заголовка.",
            },
        ]
    }
    feed_json.write_text(json.dumps(jobs_v1, ensure_ascii=False), encoding="utf-8")

    with SQLiteStateRepository(db_path) as repo:
        rep1 = import_career_feed(feed_json, repository=repo, out_inbox_dir=inbox, max_age_days=30, now=now)
        assert len(rep1.created_ids) == 1
        assert len(rep1.matched_unchanged_ids) == 1
        assert len(rep1.stale_removed_ids) == 1
        assert rep1.invalid_rows == 1
        vid = rep1.created_ids[0]
        assert (inbox / f"{vid}.md").is_file()
        repo.save_application(ApplicationRecord(vid, "emp_x", state=ApplicationState.AWAITING_APPROVAL))

        # Same feed again -> matched unchanged
        rep2 = import_career_feed(feed_json, repository=repo, max_age_days=30, now=now)
        assert rep2.created_ids == ()
        assert vid in rep2.matched_unchanged_ids

        # Update description -> updated
        jobs_v1["jobs"][0]["description"] = "Разработка API на Python, FastAPI и Docker."
        feed_json.write_text(json.dumps([jobs_v1["jobs"][0]], ensure_ascii=False), encoding="utf-8")
        rep3 = import_career_feed(feed_json, repository=repo, out_inbox_dir=inbox, max_age_days=30, now=now)
        assert rep3.updated_ids == (vid,)

        # Close vacancy -> archived & withdrawn
        jobs_v1["jobs"][0]["status"] = "closed"
        feed_json.write_text(json.dumps([jobs_v1["jobs"][0]], ensure_ascii=False), encoding="utf-8")
        rep4 = import_career_feed(feed_json, repository=repo, max_age_days=30, now=now)
        assert rep4.closed_removed_ids == (vid,)
        closed_vac = repo.get_vacancy(vid)
        closed_rec = repo.get_application(vid)
        assert closed_vac is not None and closed_vac.archived is True
        assert closed_rec is not None and closed_rec.state is ApplicationState.WITHDRAWN

    # CSV import via CLI without DB + is_open=false withdrawal for APPROVED + header sanitization
    feed_csv = tmp_path / "jobs.csv"
    feed_csv.write_text(
        "id,title,company,location,work_format,salary_from,salary_to,currency,gross,status,is_open,published_at,url,description,skills\n"
        f"c1,\"Backend Dev\nInjected: yes\",Учебная CSV,Москва,remote,200000,260000,RUR,false,open,true,{now.isoformat()},javascript:alert(1),Python PostgreSQL,Python|PostgreSQL\n",
        encoding="utf-8",
    )
    inbox_csv = tmp_path / "inbox_csv"
    rc = cli_main(
        [
            "import-career-feed",
            "--input",
            str(feed_csv),
            "--db",
            str(db_path),
            "--out-inbox-dir",
            str(inbox_csv),
            "--now",
            now.isoformat(),
        ]
    )
    assert rc == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["source_origin"] == "career_feed_csv"
    assert cli_payload["created_count"] == 1
    csv_vid = cli_payload["created_ids"][0]
    md_text = (inbox_csv / f"{csv_vid}.md").read_text(encoding="utf-8")
    assert md_text.splitlines()[0] == "# Backend Dev Injected: yes"
    assert "javascript:" not in md_text

    with SQLiteStateRepository(db_path) as repo:
        repo.save_application(ApplicationRecord(csv_vid, "emp_csv", state=ApplicationState.APPROVED))
        feed_csv_closed = tmp_path / "jobs_closed.csv"
        feed_csv_closed.write_text(
            "id,title,company,location,work_format,status,is_open,published_at,description\n"
            f"c1,Backend Dev,Учебная CSV,Москва,remote,open,false,{now.isoformat()},Python PostgreSQL\n",
            encoding="utf-8",
        )
        rep_csv_closed = import_career_feed(feed_csv_closed, repository=repo, max_age_days=30, now=now)
        assert rep_csv_closed.closed_removed_ids == (csv_vid,)
        rec_after = repo.get_application(csv_vid)
        assert rec_after is not None and rec_after.state is ApplicationState.WITHDRAWN


def test_screening_gap_report_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    profile = _profile(now)
    vac = Vacancy(
        "vac_sg_1",
        "emp_sg",
        "Учебная Компания",
        "Python Backend",
        "Москва",
        "remote",
        "Специалист",
        ("Python", "Kubernetes", "Terraform"),
        "Обязательно: Python, FastAPI, Kubernetes, Terraform.",
        now,
        salary=SalaryRange(220_000, 300_000, "RUR", gross=False),
    )
    rep = build_screening_gap_report(vac, profile)
    assert rep["fabricates_answers"] is False
    assert rep["backed_count"] >= 1
    assert rep["unanswerable_count"] >= 1
    assert len(rep["unanswerable_prompts"]) == rep["unanswerable_count"]

    prof_file = tmp_path / "profile.json"
    vac_file = tmp_path / "vac.json"
    prof_file.write_text(
        json.dumps(
            {
                "candidate_id": profile.candidate_id,
                "full_name": profile.full_name,
                "email": profile.email,
                "phone": profile.phone,
                "telegram": profile.telegram,
                "city": profile.city,
                "metro": profile.metro,
                "education": profile.education,
                "total_years_experience": profile.total_years_experience,
                "gosuslugi_verified": False,
                "verified_skills": [],
                "experience_variants": [
                    {"variant_id": "exp_1", "company": "Учебная", "role_title": "Dev", "start_date": "2022-01"}
                ],
                "resume_slots": [
                    {
                        "resume_id": "s1",
                        "title": "Python-разработчик",
                        "professional_role": "Специалист",
                        "visible_to_all": True,
                        "experience_variant_ids": ["exp_1"],
                        "key_skills": ["Python", "FastAPI"],
                        "work_format": "remote",
                        "desired_salary_rub": 200000,
                        "updated_at": now.isoformat(),
                    }
                ],
                "evidence_facts": [
                    {
                        "fact_id": "f_py",
                        "experience_variant_id": "exp_1",
                        "category": "backend",
                        "exact_claim": "Разработал API на Python и FastAPI.",
                        "personal_role": "Автор",
                        "skills": ["Python", "FastAPI"],
                        "years_of_experience": 4.0,
                        "verification_status": "hh_test",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    vac_file.write_text(
        json.dumps(
            {
                "vacancy_id": vac.vacancy_id,
                "employer_id": vac.employer_id,
                "employer_name": vac.employer_name,
                "title": vac.title,
                "area": vac.area,
                "work_format": vac.work_format,
                "professional_role": vac.professional_role,
                "key_skills": list(vac.key_skills),
                "description": vac.description,
                "published_at": now.isoformat(),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rc = cli_main(["screening-gaps", "--vacancy-file", str(vac_file), "--profile", str(prof_file)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["fabricates_answers"] is False
    assert payload["vacancy_id"] == "vac_sg_1"


def test_card_funnel_stage_dictionary_and_web_state(tmp_path: Path) -> None:
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    report_json = json.dumps(
        {
            "evaluations": [
                {"criterion_text": "Python", "verdict": "yes"},
                {"criterion_text": "Kubernetes", "verdict": "no"},
            ]
        },
        ensure_ascii=False,
    )
    rec = ApplicationRecord("v1", "e1", state=ApplicationState.AWAITING_APPROVAL, report_json=report_json)
    stage = describe_card_funnel_stage(rec)
    assert stage["stage_code"] == "ready_for_approval"
    assert stage["needs_action_code"] == "needs_approval"
    assert stage["skip_missing_facts"]["total_requirements"] == 2
    assert stage["skip_missing_facts"]["confirmed_count"] == 1
    assert stage["skip_missing_facts"]["missing_criteria"] == ["Kubernetes"]

    paused = ApplicationRecord("v2", "e1", state=ApplicationState.PAUSED_HUMAN_ACTION, pause_reason="NO_CRITERIA")
    assert describe_card_funnel_stage(paused)["needs_action_code"] == "needs_resume_facts"
    approved = ApplicationRecord("v3", "e1", state=ApplicationState.APPROVED)
    assert describe_card_funnel_stage(approved)["needs_action_code"] == "needs_manual_send"
    archived_vac = Vacancy("v4", "e1", "Учебная", "Dev", "Москва", "remote", "Dev", (), "desc", now, archived=True)
    assert describe_card_funnel_stage(ApplicationRecord("v4", "e1", state=ApplicationState.AWAITING_APPROVAL), vacancy=archived_vac)["needs_action_code"] == "closed_remove"

    db_path = tmp_path / "dash.db"
    profile = _profile(now)
    vac = Vacancy("v1", "e1", "Учебная", "Python Dev", "Москва", "remote", "Dev", ("Python",), "Python API", now)
    with SQLiteStateRepository(db_path) as repo:
        repo.upsert_vacancy(vac)
        repo.save_application(rec)
    server, runtime = create_web_dashboard_server(
        host="127.0.0.1",
        port=0,
        policy=ApplicationPolicy(),
        profile=profile,
        db_path=db_path,
        review_dir=tmp_path / "review",
    )
    try:
        state = runtime.get_state()
        assert state["review_items"][0]["funnel_stage"]["stage_code"] == "ready_for_approval"
        assert state["review_items"][0]["funnel_stage"]["skip_missing_facts"]["missing_count"] == 1
        from hh_agent.interfaces.web_dashboard import _DASHBOARD_JS

        assert "it.funnel_stage" in _DASHBOARD_JS
        assert "needs_action_label" in _DASHBOARD_JS
        assert "innerHTML" not in _DASHBOARD_JS
    finally:
        server.server_close()


def test_blind_eval_intent_axis_stratification() -> None:
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    prof = _profile(now)
    v_local = Vacancy(
        "bv1", "e1", "Учебная 1", "Python Dev", "Москва", "remote", "Dev", ("Python",),
        "Python и FastAPI разработка.", now, salary=SalaryRange(200_000, 280_000, "RUR", gross=False),
    )
    v_reloc = Vacancy(
        "bv2", "e2", "Учебная 2", "Python Dev", "Казань", "office", "Dev", ("Python",),
        "Python и PostgreSQL разработка в офисе.", now, salary=None,
    )
    bundle = BlindBundle(
        bundle_id="intent_demo",
        data_origin="synthetic",
        pairs=(
            BlindEvalPair("p1", "backend", "pr1", prof, v_local),
            BlindEvalPair("p2", "backend", "pr1", prof, v_reloc),
        ),
    )
    sha = compute_bundle_sha256(bundle)
    sheet_a = ReviewerSheet(
        "rev_a",
        sha,
        (
            ReviewerLabel("p1", 2, False, False),
            ReviewerLabel("p2", 1, False, False),
        ),
    )
    sheet_b = ReviewerSheet(
        "rev_b",
        sha,
        (
            ReviewerLabel("p1", 2, False, False),
            ReviewerLabel("p2", 1, False, False),
        ),
    )
    _, reconciled = reconcile_reviewer_sheets(bundle, sheet_a, sheet_b)
    report = evaluate_blind_bundle(
        bundle,
        reconciled,
        LocalHeuristicLLMProvider,
        ApplicationPolicy(min_salary_rub=0, min_tier1_score=0.05),
        k=5,
        now=now,
        min_profiles_per_profession=1,
    )
    as_dict = blind_eval_report_to_dict(report)
    axes = {(row["axis"], row["slice_value"]) for row in as_dict["intent_summaries"]}
    assert ("relocation_mode", "local") in axes
    assert ("relocation_mode", "relocation_ready") in axes
    assert ("salary_floor_mode", "with_floor") in axes
    assert ("salary_floor_mode", "no_floor") in axes
    assert ("work_format_slice", "remote") in axes
    assert ("work_format_slice", "office") in axes


def test_cli_load_blind_bundle_preserves_explicit_intent_axes(tmp_path: Path) -> None:
    from hh_agent.interfaces.cli import _load_blind_bundle

    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    bundle_file = tmp_path / "bundle.json"
    bundle_file.write_text(
        json.dumps(
            {
                "bundle_id": "intent_cli",
                "data_origin": "synthetic",
                "profiles": {
                    "pr1": "Python Backend, Москва, 4 года. Разработал сервис на Python и FastAPI."
                },
                "pairs": [
                    {
                        "pair_id": "p_cli_1",
                        "profession": "backend",
                        "profile_id": "pr1",
                        "relocation_mode": "relocation_ready",
                        "salary_floor_mode": "with_floor",
                        "work_format_slice": "hybrid",
                        "vacancy": {
                            "vacancy_id": "v_cli_1",
                            "employer_id": "e1",
                            "employer_name": "Учебная",
                            "title": "Python Dev",
                            "area": "Москва",
                            "work_format": "remote",
                            "professional_role": "Dev",
                            "key_skills": ["Python"],
                            "description": "Python FastAPI",
                            "published_at": now.isoformat(),
                        },
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    loaded = _load_blind_bundle(bundle_file)
    assert loaded.pairs[0].relocation_mode == "relocation_ready"
    assert loaded.pairs[0].salary_floor_mode == "with_floor"
    assert loaded.pairs[0].work_format_slice == "hybrid"


def test_plugin_manifests_are_zero_secret_and_28_tools() -> None:
    for rel in (
        "deploy/plugin-manifests/antigravity-plugin.json",
        "deploy/plugin-manifests/codex-mcp-manifest.json",
    ):
        data = json.loads((ROOT / rel).read_text(encoding="utf-8"))
        assert data["secretsStoredInManifest"] is False
        assert "mcp-bridge" in data["args"]
        serialized = json.dumps(data).lower()
        assert "bearer " not in serialized
        count = data.get("readOnlyTools") or data["capabilities"]["readOnlyTools"]
        assert count == 28


def test_holdout_sha256_pinning_and_cli_fail_closed(capsys: pytest.CaptureFixture[str]) -> None:
    from hh_agent.application.sandbox_eval import (
        HOLDOUT_DATASET_JCS_SHA256,
        HOLDOUT_DATASET_SHA256,
        compute_holdout_jcs_sha256,
        verify_holdout_bytes,
    )

    raw = (ROOT / "data" / "fixtures" / "holdout_multidomain.json").read_bytes()
    assert verify_holdout_bytes(raw) == HOLDOUT_DATASET_SHA256
    assert compute_holdout_jcs_sha256(raw) == HOLDOUT_DATASET_JCS_SHA256
    with pytest.raises(ValueError, match="HOLDOUT_SHA256_MISMATCH"):
        verify_holdout_bytes(raw + b" ")

    rc = cli_main(["eval-sandbox", "--holdout", "--k", "5"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dataset_sha256"] == HOLDOUT_DATASET_SHA256
    assert payload["dataset_jcs_sha256"] == HOLDOUT_DATASET_JCS_SHA256
    assert payload["sha256_pinned_verified"] is True


def test_mrot_2027_effective_date_and_api_pivot_advisory(capsys: pytest.CaptureFixture[str]) -> None:
    from datetime import date

    from hh_agent.application.market_intelligence import compute_salary_quartiles
    from hh_agent.application.radar_tools import VacancyRedFlagDetector
    from hh_agent.domain.salary_tax import MROT_2026_GROSS_RUB, MROT_2027_GROSS_RUB, mrot_for_date
    from hh_agent.infrastructure.hh_api_adapter import HH_API_VACANCY_POLICY_DATE, hh_api_access_advisory

    assert mrot_for_date(date(2026, 12, 31)) == MROT_2026_GROSS_RUB == 27_093
    assert mrot_for_date(date(2027, 1, 1)) == MROT_2027_GROSS_RUB == 28_935

    vac_mid = Vacancy(
        "v_mrot_border",
        "e_mrot",
        "Учебная",
        "Стажёр",
        "Москва",
        "remote",
        "Dev",
        ("Python",),
        "Python",
        datetime(2027, 1, 15, 10, 0, tzinfo=UTC),
        salary=SalaryRange(28_000, 28_500, "RUR", gross=True),
    )
    det = VacancyRedFlagDetector()
    codes_2026 = {f.code for f in det.analyze(vac_mid, as_of=date(2026, 12, 31)).findings}
    codes_2027 = {f.code for f in det.analyze(vac_mid, as_of=date(2027, 1, 1)).findings}
    assert "BELOW_MROT_2026" not in codes_2026
    assert "BELOW_MROT_2027" in codes_2027

    q2027 = compute_salary_quartiles([vac_mid], as_of=date(2027, 1, 1))
    assert q2027["effective_mrot_gross_rub"] == 28_935
    assert "v_mrot_border" in q2027["below_mrot_ids"]

    adv_before = hh_api_access_advisory(as_of=date(2027, 1, 10), has_oauth_token=False)
    adv_after = hh_api_access_advisory(as_of=HH_API_VACANCY_POLICY_DATE, has_oauth_token=True)
    assert adv_before["after_cutoff"] is False
    assert adv_after["after_cutoff"] is True
    assert "sync-live" in adv_after["deprecated_commands"]

    rc_doc = cli_main(
        [
            "doctor",
            "--policy",
            str(ROOT / "config" / "config.example.toml"),
            "--profile",
            str(ROOT / "data" / "fixtures" / "candidate_profile.example.json"),
        ]
    )
    assert rc_doc == 0
    doc_out = capsys.readouterr().out
    assert "2027-02-08" in doc_out
    assert "import-career-feed" in doc_out
