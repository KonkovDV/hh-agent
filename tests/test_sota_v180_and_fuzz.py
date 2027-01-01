"""Регрессионные и fuzz-тесты v1.8.0: гибрид Tier1+судья, stdlib DOCX, снимки/откат профиля, calm_pace."""

from __future__ import annotations

import io
import json
import random
import re
import threading
import time
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_agent.application.ats_templates import export_adapted_resume_docx
from hh_agent.application.precision_strategy import PrecisionPortfolioPlanner, SearchRegime
from hh_agent.application.radar_tools import TelegramVacancyParser, VacancyRedFlagDetector
from hh_agent.application.requirements import extract_requirements
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter
from hh_agent.application.sandbox_eval import SandboxConfig, SandboxEvaluator, SandboxItem
from hh_agent.domain.errors import UnsafeUrlError
from hh_agent.domain.models import ApplicationPolicy, ExecutionMode, SalaryRange, Vacancy
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import (
    load_candidate_profile,
    load_json,
    load_policy,
    load_vacancies,
    vacancy_from_dict,
)
from hh_agent.infrastructure.runtime_config import (
    extract_docx_text,
    file_revision,
    import_resume_text_to_profile,
    list_profile_snapshots,
    rollback_profile_snapshot,
    save_profile_json,
)
from hh_agent.interfaces.cli import main as cli_main
from hh_agent.interfaces.mcp_framing import FramingError, read_frame
from hh_agent.interfaces.mcp_http import is_host_allowed, is_origin_allowed, sanitize_http_header
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server
from hh_agent.safety.jcs_merkle import canonicalize_jcs, inclusion_proof, merkle_root, verify_inclusion
from hh_agent.safety.url_guard import ensure_safe_url

ROOT = Path(__file__).resolve().parents[1]
REF_NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)


def test_sandbox_hybrid_tier1_judge_blend_recovers_multidomain_and_eliminates_ties() -> None:
    with pytest.raises(ValueError, match="tier1_blend_weight"):
        SandboxConfig("bad", ApplicationPolicy(), tier1_blend_weight=1.5)
    with pytest.raises(ValueError, match="tier1_blend_weight"):
        SandboxConfig("bad2", ApplicationPolicy(), tier1_blend_weight=-0.1)

    profile = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    policy = load_policy(ROOT / "config/config.example.toml")
    evaluator = SandboxEvaluator(llm_factory=LocalHeuristicLLMProvider)

    pure = SandboxConfig("pure_judge", policy, use_tier1_gate=True, use_mirror_judge=True, tier1_blend_weight=0.0)
    hybrid = SandboxConfig("hybrid_05", policy, use_tier1_gate=True, use_mirror_judge=True, tier1_blend_weight=0.5)

    ds_primary = [
        SandboxItem(vacancy_from_dict(r["vacancy"]), r["ground_truth_outcome"])
        for r in load_json(ROOT / "data/fixtures/sandbox_dataset.json")
    ]
    m_pure_1 = evaluator.evaluate_config(pure, ds_primary, profile, k=5, now=REF_NOW)
    m_hyb_1 = evaluator.evaluate_config(hybrid, ds_primary, profile, k=5, now=REF_NOW)
    assert m_hyb_1.ndcg_at_k == 1.0
    assert m_hyb_1.tie_averaged_ndcg == 1.0
    assert m_hyb_1.tie_averaged_ndcg > m_pure_1.tie_averaged_ndcg

    ds_multi = [
        SandboxItem(vacancy_from_dict(r["vacancy"]), r["ground_truth_outcome"])
        for r in load_json(ROOT / "data/fixtures/sandbox_multidomain.json")
    ]
    m_pure_m = evaluator.evaluate_config(pure, ds_multi, profile, k=5, now=REF_NOW)
    m_hyb_m = evaluator.evaluate_config(hybrid, ds_multi, profile, k=5, now=REF_NOW)
    assert (m_pure_m.ndcg_at_k, m_hyb_m.ndcg_at_k) == (0.5796, 0.6629)
    assert (m_pure_m.tie_averaged_ndcg, m_hyb_m.tie_averaged_ndcg) == (0.6754, 0.7432)
    assert m_hyb_m.tie_averaged_ndcg > m_pure_m.tie_averaged_ndcg


def test_stdlib_docx_export_roundtrip_cyrillic_contact_scope_and_web_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    profile = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    vac = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")[0]
    pkg = ZeroFabricationResumeAdapter().adapt(vac, profile, now=REF_NOW, contact_channels=("email",))

    raw_a = export_adapted_resume_docx(pkg, profile, contact_channels=("email",))
    raw_b = export_adapted_resume_docx(pkg, profile, contact_channels=("email",))
    assert raw_a == raw_b  # Детерминированные воспроизводимые байты

    docx_path = tmp_path / "resume_out.docx"
    docx_path.write_bytes(raw_a)
    with zipfile.ZipFile(docx_path, "r") as zf:
        assert set(zf.namelist()) == {"[Content_Types].xml", "_rels/.rels", "word/document.xml"}
    extracted = extract_docx_text(docx_path)
    assert profile.full_name in extracted
    assert profile.email in extracted
    assert profile.phone not in extracted
    assert profile.telegram not in extracted
    assert pkg.tailored_bullets[0]["exact_claim"] in extracted

    # Проверка XML-экранирования и удаления запрещённых управляющих символов
    from dataclasses import replace

    dirty_profile = replace(profile, full_name="Иван <Dev & Ops>\x00\x0b \"Тест\"")
    dirty_docx = tmp_path / "dirty.docx"
    dirty_docx.write_bytes(export_adapted_resume_docx(pkg, dirty_profile, contact_channels=()))
    dirty_text = extract_docx_text(dirty_docx)
    assert "Иван <Dev & Ops>" in dirty_text
    assert profile.email not in dirty_text

    # CLI --out-docx
    cli_docx = tmp_path / "cli_cv.docx"
    rc = cli_main(
        [
            "adapt-resume",
            "--vacancy-id",
            vac.vacancy_id,
            "--contact-scope",
            "email",
            "--out-docx",
            str(cli_docx),
        ]
    )
    assert rc == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["out_docx"] == str(cli_docx.resolve())
    assert cli_docx.is_file() and extract_docx_text(cli_docx).startswith(profile.full_name)

    # Web GET /api/resume-docx/<id>?channels=email
    srv, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(mode=ExecutionMode.APPROVAL),
        profile=profile,
        db_path=tmp_path / "docx_web.db",
        review_dir=tmp_path / "rw",
        host="127.0.0.1",
        port=0,
        llm_mode="heuristic",
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        with urllib.request.urlopen(f"{base}/") as r_html:
            m = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', r_html.read().decode("utf-8"))
            assert m is not None
            csrf = m.group(1)
        req_seed = urllib.request.Request(
            f"{base}/api/demo/seed",
            data=b"{}",
            headers={"Content-Type": "application/json", "X-HH-Agent-CSRF": csrf},
            method="POST",
        )
        with urllib.request.urlopen(req_seed) as r_seed:
            assert r_seed.status == 200
        with urllib.request.urlopen(f"{base}/api/resume-docx/{vac.vacancy_id}?channels=email") as r_doc:
            assert r_doc.status == 200
            assert "wordprocessingml.document" in r_doc.headers.get("Content-Type", "")
            assert f'filename="resume_{vac.vacancy_id}.docx"' in r_doc.headers.get("Content-Disposition", "")
            web_docx = tmp_path / "web_cv.docx"
            web_docx.write_bytes(r_doc.read())
            web_text = extract_docx_text(web_docx)
            assert profile.email in web_text and profile.phone not in web_text
    finally:
        srv.shutdown()
        srv.server_close()


def test_profile_versioned_snapshots_and_atomic_rollback_cli_and_web(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prof_path = tmp_path / "candidate_profile.json"
    p1 = import_resume_text_to_profile("Python-разработчик\nОпыт работы 5 лет\n- Разработал сервис на Python и FastAPI.")
    p2 = import_resume_text_to_profile("Go-разработчик\nОпыт работы 7 лет\n- Спроектировал брокер на Go и PostgreSQL.")

    save_profile_json(p1, prof_path, expected_revision=None)
    rev1 = file_revision(prof_path)
    assert list_profile_snapshots(prof_path) == []

    save_profile_json(p2, prof_path, expected_revision=rev1)
    snaps = list_profile_snapshots(prof_path)
    assert len(snaps) == 1
    assert snaps[0]["sha256"] == rev1
    snap_id = snaps[0]["snapshot_id"]

    # Защита от path traversal в snapshot_id
    with pytest.raises(ValueError, match="Некорректный идентификатор снимка"):
        rollback_profile_snapshot(prof_path, "../candidate_profile")

    # CLI profile-snapshots и rollback-profile
    assert cli_main(["profile-snapshots", "--profile", str(prof_path)]) == 0
    cli_snaps = json.loads(capsys.readouterr().out)["snapshots"]
    assert cli_snaps[0]["snapshot_id"] == snap_id

    assert cli_main(["rollback-profile", "--profile", str(prof_path), "--snapshot-id", snap_id]) == 0
    rb_out = json.loads(capsys.readouterr().out)
    assert rb_out["revision"] == rev1
    assert load_candidate_profile(prof_path).resume_slots[0].title == "Python-разработчик"
    # После отката снимок p2 тоже сохранён (обратимый откат!)
    snaps_after = list_profile_snapshots(prof_path)
    assert len(snaps_after) == 2

    # Web GET /api/profile/snapshots + POST /api/profile/rollback
    p2_snap_id = next(s["snapshot_id"] for s in snaps_after if s["sha256"] != rev1)
    srv, runtime = create_web_dashboard_server(
        policy=ApplicationPolicy(mode=ExecutionMode.APPROVAL),
        profile=load_candidate_profile(prof_path),
        db_path=tmp_path / "rb_web.db",
        review_dir=tmp_path / "rw_rb",
        profile_path=prof_path,
        host="127.0.0.1",
        port=0,
        llm_mode="heuristic",
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        with urllib.request.urlopen(f"{base}/") as r_html:
            m = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', r_html.read().decode("utf-8"))
            assert m is not None
            csrf = m.group(1)
        with urllib.request.urlopen(f"{base}/api/profile/snapshots") as r_ls:
            assert r_ls.status == 200
            ls_data = json.loads(r_ls.read().decode("utf-8"))
            assert any(s["snapshot_id"] == p2_snap_id for s in ls_data["snapshots"])
        req_rb = urllib.request.Request(
            f"{base}/api/profile/rollback",
            data=json.dumps({"snapshot_id": p2_snap_id}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-HH-Agent-CSRF": csrf},
            method="POST",
        )
        with urllib.request.urlopen(req_rb) as r_rb:
            assert r_rb.status == 200
            assert runtime.profile.resume_slots[0].title == "Go-разработчик"
            assert runtime.mcp_registry.profile is not None
            assert runtime.mcp_registry.profile.resume_slots[0].title == "Go-разработчик"
    finally:
        srv.shutdown()
        srv.server_close()


def test_calm_pace_regime_filters_scam_mrot_and_enforces_45min_and_cap() -> None:
    profile = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    planner = PrecisionPortfolioPlanner()

    def _mk_vac(
        vid: str,
        *,
        desc: str = "Требования: Python, FastAPI, PostgreSQL, Docker. Удалённо.",
        sal_from: int = 280_000,
        has_test: bool = False,
    ) -> Vacancy:
        return Vacancy(
            vacancy_id=vid,
            employer_id=f"emp_{vid}",
            employer_name=f"Компания {vid}",
            title="Senior Python Backend Developer (FastAPI)",
            professional_role="Программист, разработчик",
            area="Москва",
            work_format="remote",
            key_skills=("Python", "FastAPI", "PostgreSQL", "Docker"),
            description=desc,
            published_at=REF_NOW,
            salary=SalaryRange(from_amount=sal_from, to_amount=sal_from + 60_000, currency="RUR", gross=False),
            has_test=has_test,
        )

    vacs = [
        _mk_vac("scam_1", desc="Python, FastAPI, PostgreSQL. Перед стажировкой нужно оплатить обучение 5000 руб."),
        _mk_vac("mrot_1", sal_from=18_000),
        *[_mk_vac(f"test_vac_{i}", has_test=True) for i in range(6)],
    ]
    plan = planner.build_daily_plan(vacs, profile, regime=SearchRegime.CALM_PACE, now=REF_NOW)
    assert plan.regime is SearchRegime.CALM_PACE
    assert plan.effective_daily_cap == 5
    assert plan.skipped_reasons["scam_1"].startswith("CALM_PACE_SAFETY_FILTER:PAYMENT_FROM_CANDIDATE")
    assert plan.skipped_reasons["mrot_1"].startswith("CALM_PACE_SAFETY_FILTER:BELOW_MROT_2026")
    # Каждая has_test вакансия = 12 мин -> в 45 мин помещаются максимум 3 (36 мин <= 45 мин)
    assert len(plan.selected) == 3
    assert plan.estimated_human_minutes <= 45.0
    assert plan.stopped_reason == "CALM_PACE_TIME_BUDGET_45M"

    # Проверка доступности calm_pace через MCP
    reg = MCPToolRegistry(profile=profile)
    out = reg.call_tool(
        "plan_daily_portfolio",
        {
            "regime": "calm_pace",
            "vacancies": [
                {
                    "vacancy_id": "mcp_calm_1",
                    "employer_id": "emp_c1",
                    "employer_name": "ФинТех Пример",
                    "title": "Python Backend Developer",
                    "area": "Москва",
                    "work_format": "remote",
                    "key_skills": ["Python", "FastAPI", "PostgreSQL"],
                    "description": "Python, FastAPI, PostgreSQL, Docker.",
                    "salary_from": 260_000,
                }
            ],
        },
    )
    assert out["regime"] == "calm_pace"
    assert out["effective_daily_cap"] == 5


def test_deterministic_security_fuzz_parsers_jcs_framing_and_http_guards() -> None:
    rng = random.Random(20261229)
    alphabet = "абвгдеёжзийклмнопрстуфхцчшщъыьэюяabcxyz0123456789 \t\n-–—₽$€@#:/\\.<>\"'\r\x00"
    tg_parser = TelegramVacancyParser()
    rf_detector = VacancyRedFlagDetector()

    started = time.perf_counter()
    # 1. Fuzz Telegram parser, requirements extractor & red-flag detector (150 inputs)
    for i in range(150):
        chunks = [
            rng.choice(["от ", "250", "350к", "не требуется ", "желательно ", "Python ", "PostgreSQL ", "\n", "   "]),
            "".join(rng.choices(alphabet, k=rng.randint(10, 140))),
        ]
        raw_post = "".join(chunks)
        parsed = tg_parser.parse_raw_post(raw_post, post_id=f"fuzz_{i}", published_at=REF_NOW)
        _ = extract_requirements(parsed.vacancy)
        _ = rf_detector.analyze(parsed.vacancy)

    # 2. Fuzz JCS canonicalization & Merkle inclusion proofs (120 inputs)
    leaves: list[bytes] = []
    for i in range(120):
        obj = {
            f"k_{rng.randint(0, 9)}_{i}": rng.choice(
                [None, True, False, rng.randint(-10_000, 10_000), round(rng.uniform(-1e5, 1e5), 4), "тест\n\"\\"]
            ),
            "nested": [rng.randint(-50, 50), "ok"],
        }
        canon_a = canonicalize_jcs(obj)
        canon_b = canonicalize_jcs(dict(reversed(list(obj.items()))))
        assert canon_a == canon_b
        leaves.append(canon_a.encode("utf-8"))
    root = merkle_root(leaves)
    for idx in (0, 1, 59, 119):
        proof = inclusion_proof(idx, leaves)
        assert verify_inclusion(leaves[idx], idx, len(leaves), proof, root) is True
        assert verify_inclusion(leaves[idx] + b"x", idx, len(leaves), proof, root) is False

    # 3. Fuzz MCP binary framing (120 hostile streams)
    for _ in range(120):
        mode = rng.randrange(4)
        if mode == 0:
            blob = b"Content-Length: " + bytes(rng.choices(b"0123456789-abc \r\n", k=rng.randint(1, 30))) + b"\r\n\r\n{}"
        elif mode == 1:
            blob = b"Content-Length: 99999999\r\n\r\n{}"
        elif mode == 2:
            blob = bytes(rng.getrandbits(8) for _ in range(rng.randint(1, 80)))
        else:
            blob = b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
        try:
            frame = read_frame(io.BytesIO(blob))
            if frame is not None:
                assert isinstance(frame[0], (dict, list))
        except (FramingError, UnicodeDecodeError, json.JSONDecodeError):
            pass

    # 4. Fuzz HTTP Host / Origin / Header / URL guards (120 hostile inputs)
    for _ in range(120):
        junk = "".join(rng.choices("abc127.0.0.1localhost:@/\r\n\x00[]evil.com", k=rng.randint(1, 35)))
        _ = is_host_allowed(junk, ())
        _ = is_origin_allowed(junk, ())
        try:
            sk, sv = sanitize_http_header("X-Fuzz", junk)
            assert "\r" not in sk and "\n" not in sk and "\r" not in sv and "\n" not in sv and "\x00" not in sv
        except ValueError:
            pass
        try:
            safe_u = ensure_safe_url(junk, require_https=True, allow_private=False, ru_cloud_only=True, resolve_dns=False)
            assert safe_u.startswith("https://")
        except (UnsafeUrlError, ValueError):
            pass

    assert time.perf_counter() - started < 5.0
