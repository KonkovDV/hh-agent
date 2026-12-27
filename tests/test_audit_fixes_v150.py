"""Регрессионные тесты загрузки вакансий, обновления черновиков и учёта откликов."""

from __future__ import annotations

import io
import json
import sqlite3
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_agent import __version__
from hh_agent.application.bandit import ThompsonSamplingRouter
from hh_agent.application.calibration import SplitConformalClassifier
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.freshness import UnifiedProfileAuditor
from hh_agent.application.hh_engine_twin import HH8ReaderDigitalTwin
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.scoring import (
    KNOWN_TECH_TERMS,
    SYNONYM_MAP,
    TECH_DOMAINS,
    ResumeSlotSelector,
    Tier1HybridScorer,
)
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    BanditArmStats,
    CandidateProfile,
    EvidenceFact,
    ExperienceVariant,
    ResumeSlot,
    SalaryRange,
    Vacancy,
    VerificationLevel,
)
from hh_agent.domain.profile_rules import (
    find_metric_conflicts,
    find_missing_salary_slot_ids,
    find_timeline_conflicts,
    has_multi_role_title,
)
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies
from hh_agent.infrastructure.runtime_config import load_dotenv_file, parse_dotenv_lines
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter
from hh_agent.interfaces import cli, mcp_http, web_dashboard
from hh_agent.interfaces.mcp_bridge import StreamableHTTPBridge, read_mcp_token
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.interfaces.web_dashboard import _DashboardRuntime, create_web_dashboard_server
from hh_agent.safety import MandateAuthority
from hh_agent.safety.mandate_outbox import safe_equal_str as canonical_safe_equal_str

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)


def _sample_profile(*, title: str = "Инженер-программист (Python, C++, ROS 2)", desired_salary: int | None = 220000) -> CandidateProfile:
    ev = ExperienceVariant(
        variant_id="exp_1",
        company="ООО Пример Роботикс",
        role_title=title,
        version_label="v1",
        start_date="2023-01-01",
        end_date=None,
    )
    slot = ResumeSlot(
        resume_id="res_main",
        title=title,
        professional_role="Программист, разработчик",
        visible_to_all=True,
        experience_variant_ids=("exp_1",),
        key_skills=("Python", "C++", "ROS2", "Docker", "Linux"),
        work_format="remote",
        desired_salary_rub=desired_salary,
        updated_at=NOW,
    )
    fact = EvidenceFact(
        fact_id="f_1",
        experience_variant_id="exp_1",
        category="project",
        exact_claim="Спроектировал конвейер телеметрии ROS 2 и Python, обработал 400 задач на LeetCode.",
        personal_role="Разработчик",
        skills=("python", "ros2", "docker"),
        years_of_experience=3.0,
        verification_status=VerificationLevel.SELF_DECLARED,
    )
    return CandidateProfile(
        candidate_id="cand_test_v150",
        full_name="Кандидат",
        email="",
        phone="",
        telegram="",
        city="Москва",
        metro="",
        education="Бакалавриат",
        total_years_experience=3.0,
        gosuslugi_verified=False,
        verified_skills=(),
        experience_variants=(ev,),
        resume_slots=(slot,),
        evidence_facts=(fact,),
    )


def test_bandit_incremental_from_submitted_counts_pull_once() -> None:
    arm = BanditArmStats("res1::concise_star", "res1", "concise_star", 1.0, 1.0, 0.5, 0)
    a1 = ThompsonSamplingRouter.update_arm_incremental(
        arm, ApplicationState.VIEWED, prev_outcome=ApplicationState.SUBMITTED
    )
    assert a1.pulls == 1
    assert abs(a1.alpha - 1.15) < 1e-4

    a2 = ThompsonSamplingRouter.update_arm_incremental(
        a1,
        ApplicationState.CHAT_AI_FOLLOWUP,
        prev_outcome=ApplicationState.VIEWED,
        pull_already_counted=True,
    )
    assert a2.pulls == 1
    assert abs(a2.alpha - 1.45) < 1e-4

    a3 = ThompsonSamplingRouter.update_arm_incremental(
        a2,
        ApplicationState.INVITED,
        prev_outcome=ApplicationState.CHAT_AI_FOLLOWUP,
        pull_already_counted=True,
    )
    assert a3.pulls == 1
    assert abs(a3.alpha - 2.0) < 1e-4


def test_sqlite_migration_v2_and_upsert_vacancy_updates_salary_and_employer(tmp_path: Path) -> None:
    db_path = tmp_path / "mig.db"
    # Создаём старую схему v1 без letter_style и bandit_pull_counted
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE applications (
            vacancy_id TEXT PRIMARY KEY,
            employer_id TEXT NOT NULL,
            state TEXT NOT NULL,
            resume_id TEXT,
            tier1_score REAL,
            judge_score REAL,
            fit_bucket TEXT,
            cutoff_failed INTEGER NOT NULL DEFAULT 0,
            cover_letter TEXT,
            lint_passed INTEGER NOT NULL DEFAULT 0,
            pause_reason TEXT,
            review_artifact_path TEXT,
            report_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            submitted_at TEXT
        )
        """
    )
    conn.commit()
    conn.close()

    with SQLiteStateRepository(db_path) as repo:
        uv = repo._conn.execute("PRAGMA user_version").fetchone()[0]
        assert uv == 2

        v1 = Vacancy(
            vacancy_id="vac_upd_1",
            employer_id="emp_old",
            employer_name="Старое ООО",
            title="Python Backend",
            area="Москва",
            work_format="remote",
            professional_role="Программист",
            key_skills=("Python",),
            description="Python PostgreSQL",
            published_at=datetime(2026, 12, 20, 10, 0, tzinfo=UTC),
            salary=SalaryRange(from_amount=200000, to_amount=250000, currency="RUR", gross=False),
        )
        repo.upsert_vacancy(v1)
        assert repo.get_vacancy("vac_upd_1").salary.net_from() == 200000  # type: ignore[union-attr]

        v2 = Vacancy(
            vacancy_id="vac_upd_1",
            employer_id="emp_new",
            employer_name="Новое ООО",
            title="Python Backend",
            area="Москва",
            work_format="remote",
            professional_role="Программист",
            key_skills=("Python",),
            description="Python PostgreSQL",
            published_at=datetime(2026, 12, 26, 10, 0, tzinfo=UTC),
            salary=SalaryRange(from_amount=200000, to_amount=250000, currency="USD", gross=True),
        )
        repo.upsert_vacancy(v2)
        row = repo._conn.execute(
            "SELECT employer_id, employer_name, salary_currency, salary_gross, published_at FROM vacancies WHERE vacancy_id = ?",
            ("vac_upd_1",),
        ).fetchone()
        assert row["employer_id"] == "emp_new"
        assert row["employer_name"] == "Новое ООО"
        assert row["salary_currency"] == "USD"
        assert row["salary_gross"] == 1
        assert row["published_at"] == "2026-12-26T10:00:00+00:00"

        rec = ApplicationRecord(
            vacancy_id="vac_upd_1",
            employer_id="emp_new",
            state=ApplicationState.SUBMITTED,
            resume_id="res_main",
            letter_style="concise_star",
            bandit_pull_counted=True,
        )
        repo.save_application(rec)
        loaded = repo.get_application("vac_upd_1")
        assert loaded is not None
        assert loaded.letter_style == "concise_star"
        assert loaded.bandit_pull_counted is True


def test_unified_profile_rules_agree_across_auditor_and_twin() -> None:
    profile = _sample_profile(title="Инженер-программист (Python, C++, ROS 2)", desired_salary=None)
    conflict_fact = EvidenceFact(
        fact_id="f_2",
        experience_variant_id="exp_1",
        category="project",
        exact_claim="Решил 950 задач на LeetCode.",
        personal_role="Разработчик",
        skills=("python",),
        years_of_experience=3.0,
        verification_status=VerificationLevel.SELF_DECLARED,
    )
    profile_conflict = CandidateProfile(
        **{**profile.__dict__, "evidence_facts": (*profile.evidence_facts, conflict_fact)}
    )
    assert not has_multi_role_title("Инженер-программист (Python, C++, ROS 2)")
    assert has_multi_role_title("Python-разработчик / DevOps")
    assert find_missing_salary_slot_ids(profile_conflict) == ["res_main"]
    assert "leetcode" in find_metric_conflicts(profile_conflict)
    assert find_timeline_conflicts(profile_conflict) == {}

    auditor_codes = {f.code for f in UnifiedProfileAuditor().audit(profile_conflict, now=NOW)}
    assert "MULTI_ROLE_TITLE" not in auditor_codes
    assert "MISSING_DESIRED_SALARY" in auditor_codes
    assert "CROSS_SLOT_METRIC_CONFLICT" in auditor_codes

    vac = Vacancy(
        vacancy_id="vac_twin_1",
        employer_id="emp_demo",
        employer_name="ООО Пример",
        title="Инженер-программист ROS 2",
        area="Москва",
        work_format="remote",
        professional_role="Программист, разработчик",
        key_skills=("Python", "C++", "ROS2"),
        description="Разработка систем робототехники на Python, C++ и ROS 2.",
        published_at=NOW,
    )
    twin = HH8ReaderDigitalTwin(ApplicationPolicy()).evaluate(vac, profile_conflict, now=NOW)
    assert twin.preview_card.headline_single_role is True
    assert "MULTI_ROLE_HEADER" not in twin.preview_card.red_flags
    assert "MISSING_DESIRED_SALARY" in twin.preview_card.red_flags
    r8 = next(r for r in twin.readers if r.reader_id == 8)
    assert "CROSS_SLOT_METRIC_CONFLICT" in r8.bottlenecks
    assert "MULTI_ROLE_TITLE" not in r8.bottlenecks


def test_tech_taxonomy_loaded_from_json_with_multidomain_terms() -> None:
    assert {"backend", "robotics_embedded", "data_ml", "devops_sre", "qa", "bioinformatics", "product_erp"} <= set(TECH_DOMAINS)
    for term in ("ros2", "stm32", "lightgbm", "pytest", "pydantic", "prometheus", "opencv", "gdal"):
        assert term in KNOWN_TECH_TERMS
    assert SYNONYM_MAP["ros 2"] == "ros2"


def test_redraft_awaiting_persists_letter_style_and_supports_reselect(tmp_path: Path) -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vac = load_vacancies("data/fixtures/sample_vacancies_osint.json")[3]
    db_path = tmp_path / "redraft_style.db"
    policy = ApplicationPolicy()
    llm = LocalHeuristicLLMProvider()
    with SQLiteStateRepository(db_path) as repo:
        pipe = ApplicationPipeline(
            policy=policy,
            repository=repo,
            submitter=HITLAssistedSubmitter(tmp_path / "review"),
            tier0_filter=Tier0Filter(policy),
            tier1_scorer=Tier1HybridScorer(),
            slot_selector=ResumeSlotSelector(policy.dilution_penalty_weight),
            judge=MirrorHHJudge(llm, policy),
            cover_letter_gen=CoverLetterGenerator(llm, AntiSlopLinter(policy)),
            mandate_authority=MandateAuthority(b"k" * 32),
            enable_notary_gate=True,
        )
        res = pipe.process_vacancy(vac, profile, now=NOW)
        assert res.state is ApplicationState.AWAITING_APPROVAL
        updated = pipe.redraft_awaiting(
            vac,
            profile,
            now=NOW,
            letter_style="concise_star",
            reselect_slot=True,
        )
        assert updated.state is ApplicationState.AWAITING_APPROVAL
        assert updated.letter_style == "concise_star"
        persisted = repo.get_application(vac.vacancy_id)
        assert persisted is not None and persisted.letter_style == "concise_star"


def test_dotenv_bom_bridge_scheme_guard_conformal_and_cli_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("\ufeffexport SAMPLE_KEY='val_123'\nHH_AGENT_MCP_TOKEN=\"tok_abc\"\n", encoding="utf-8")
    assert parse_dotenv_lines(env_file.read_text(encoding="utf-8-sig")) == [
        ("SAMPLE_KEY", "val_123"),
        ("HH_AGENT_MCP_TOKEN", "tok_abc"),
    ]
    monkeypatch.delenv("SAMPLE_KEY", raising=False)
    monkeypatch.delenv("HH_AGENT_MCP_TOKEN", raising=False)
    loaded = load_dotenv_file(env_file)
    assert "SAMPLE_KEY" in loaded
    assert read_mcp_token(env_file) == "tok_abc"

    with pytest.raises(ValueError, match="Unsupported MCP URL scheme"):
        StreamableHTTPBridge(mcp_url="file:///etc/passwd")

    cf = SplitConformalClassifier()
    with pytest.raises(ValueError, match="только 0 или 1"):
        cf.fit([0.2, 0.8], [0, 2])
    with pytest.raises(ValueError, match="только 0 или 1"):
        cf.fit([0.2, 0.8], [0, True])  # type: ignore[list-item]
    small = cf.fit([0.1, 0.2, 0.8, 0.9], [0, 0, 1, 1])
    assert small["low_sample_warning"] == 1.0
    big = cf.fit([0.1] * 10 + [0.9] * 10, [0] * 10 + [1] * 10)
    assert big["low_sample_warning"] == 0.0

    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert f"hh-agent {__version__}" in capsys.readouterr().out


def test_web_state_hides_db_path_credits_actual_bandit_arm_and_shares_mcp_helpers(tmp_path: Path) -> None:
    assert mcp_http.safe_equal_str is canonical_safe_equal_str
    assert "Обновить черновик" in web_dashboard._DASHBOARD_JS
    assert "Сохранить выбор" in web_dashboard._DASHBOARD_JS
    assert "employer_name" in web_dashboard._DASHBOARD_JS
    assert "letter_style" in web_dashboard._DASHBOARD_JS
    assert (Path("src/hh_agent/py.typed")).is_file()

    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    db_path = tmp_path / "web_v150.db"
    runtime = _DashboardRuntime(
        policy=ApplicationPolicy(),
        profile=profile,
        db_path=db_path,
        review_dir=tmp_path / "review",
        enable_mcp=True,
    )
    state = runtime.get_state()
    assert "db_path" not in state
    assert state["db_name"] == "web_v150.db"
    assert state["version"] == __version__

    # Shared MCP HTTP helpers work directly
    sessions: set[str] = set()
    reg = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    init_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}).encode("utf-8")
    st, payload, hdrs = mcp_http.handle_mcp_http_post(
        reg,
        raw_content_length=str(len(init_body)),
        rfile=io.BytesIO(init_body),
        session_id=None,
        sessions=sessions,
    )
    assert st == 200 and payload is not None
    sid = hdrs["Mcp-Session-Id"]
    st_del, payload_del = mcp_http.handle_mcp_http_delete(sid, sessions)
    assert st_del == 204 and payload_del is None
    st_del2, _ = mcp_http.handle_mcp_http_delete(sid, sessions)
    assert st_del2 == 404

    # Web outcome updates the actual stored letter_style arm (concise_star), not direct_tech_bullets
    vac = load_vacancies("data/fixtures/sample_vacancies_osint.json")[3]
    with SQLiteStateRepository(db_path) as repo:
        repo.upsert_vacancy(vac)
        repo.save_application(
            ApplicationRecord(
                vacancy_id=vac.vacancy_id,
                employer_id=vac.employer_id,
                state=ApplicationState.SUBMITTED,
                resume_id=profile.resume_slots[0].resume_id,
                letter_style="concise_star",
                bandit_pull_counted=False,
            )
        )
        repo.bandit_upsert_arm(BanditArmStats(f"{profile.resume_slots[0].resume_id}::direct_tech_bullets", profile.resume_slots[0].resume_id, "direct_tech_bullets", 1.0, 1.0, 0.5, 0))
        repo.bandit_upsert_arm(BanditArmStats(f"{profile.resume_slots[0].resume_id}::concise_star", profile.resume_slots[0].resume_id, "concise_star", 1.0, 1.0, 0.5, 0))

    import re
    import threading

    server, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(),
        profile=profile,
        db_path=db_path,
        review_dir=tmp_path / "review",
        host="127.0.0.1",
        port=0,
    )
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r_home:
            html = r_home.read().decode("utf-8")
        m_csrf = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', html)
        assert m_csrf is not None
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/applications/{vac.vacancy_id}/outcome",
            data=json.dumps({"outcome": "VIEWED"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-HH-Agent-CSRF": m_csrf.group(1)},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
        with SQLiteStateRepository(db_path) as repo:
            arms = {a.arm_id: a for a in repo.bandit_get_arms()}
            assert arms[f"{profile.resume_slots[0].resume_id}::direct_tech_bullets"].pulls == 0
            assert arms[f"{profile.resume_slots[0].resume_id}::concise_star"].pulls == 1
            app = repo.get_application(vac.vacancy_id)
            assert app is not None and app.bandit_pull_counted is True
    finally:
        server.shutdown()
        server.server_close()
