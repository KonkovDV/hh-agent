"""Регрессионные тесты v1.9.0: backup/restore, пакет отклика E1, keyword gap diff и readiness."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
import threading
import urllib.error
import urllib.request
import zipfile
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_agent.application.ats_templates import build_application_submission_bundle
from hh_agent.application.resume_adapter import compute_keyword_gap_diff
from hh_agent.domain.errors import DraftChangedError, SecurityViolationError
from hh_agent.domain.models import ApplicationPolicy, ExecutionMode, Vacancy
from hh_agent.infrastructure import backup
from hh_agent.infrastructure.backup import export_workspace_backup, restore_workspace_backup, verify_workspace_backup
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies
from hh_agent.infrastructure.runtime_config import extract_docx_text, save_profile_json
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.cli import main as cli_main
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server

ROOT = Path(__file__).resolve().parents[1]
REF_NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)


def test_workspace_backup_and_restore_verifies_sha256_merkle_and_blocks_zip_slip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_src = tmp_path / "src.db"
    prof_src = tmp_path / "profile_src.json"
    review_dir = tmp_path / "rw"
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    save_profile_json(prof, prof_src, expected_revision=None)

    assert cli_main(["demo", "--db", str(db_src), "--review-dir", str(review_dir)]) == 0
    capsys.readouterr()

    backup_zip = tmp_path / "workspace.zip"
    assert cli_main(["backup", "--db", str(db_src), "--profile", str(prof_src), "--out", str(backup_zip)]) == 0
    bk_meta = json.loads(capsys.readouterr().out)
    assert backup_zip.is_file()
    assert bk_meta["integrity"]["audit_chain_ok"] is True
    assert bk_meta["integrity"]["state_event_consistency_ok"] is True
    assert bk_meta["restore_verified"] is True
    assert cli_main(["verify-backup", "--file", str(backup_zip)]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert datetime.fromisoformat(checked.pop("created_day_utc"))
    assert checked == {
        "restore_verified": True, "profile_included": True, "audit_events": bk_meta["integrity"]["audit_events"],
    }

    # Восстановление в новое место и сверка корня Меркла
    db_dst = tmp_path / "restored" / "hh_agent.db"
    prof_dst = tmp_path / "restored" / "candidate_profile.json"
    assert cli_main(["restore", "--file", str(backup_zip), "--db", str(db_dst), "--profile", str(prof_dst)]) == 0
    rs_meta = json.loads(capsys.readouterr().out)
    assert rs_meta["merkle_root_sha256"] == bk_meta["integrity"]["merkle_root_sha256"]
    assert load_candidate_profile(prof_dst).candidate_id == prof.candidate_id
    with pytest.raises(FileExistsError):
        restore_workspace_backup(backup_zip, db_dst, profile_path=prof_dst)

    # Подмена байта внутри архива -> SecurityViolationError (SHA-256 mismatch)
    tampered_zip = tmp_path / "tampered.zip"
    with zipfile.ZipFile(backup_zip, "r") as zin, zipfile.ZipFile(tampered_zip, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename == "candidate_profile.json":
                data = data + b" "
            zout.writestr(info, data)
    with pytest.raises(SecurityViolationError, match="Контрольная сумма"):
        restore_workspace_backup(tampered_zip, tmp_path / "t.db", profile_path=tmp_path / "t.json")

    # Защита от Zip-Slip
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", b"pwn")
    with pytest.raises(SecurityViolationError, match="Недопустимая запись"):
        restore_workspace_backup(evil_zip, tmp_path / "e.db")

    # Web GET /api/workspace/backup
    srv, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(mode=ExecutionMode.APPROVAL),
        profile=prof,
        db_path=db_src,
        review_dir=review_dir,
        profile_path=prof_src,
        host="127.0.0.1",
        port=0,
        llm_mode="heuristic",
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        with urllib.request.urlopen(f"{base}/api/workspace/backup") as resp:
            assert resp.status == 200
            assert "application/zip" in resp.headers.get("Content-Type", "")
            web_zip = tmp_path / "web_backup.zip"
            web_zip.write_bytes(resp.read())
            restored_web = restore_workspace_backup(web_zip, tmp_path / "web_restored.db")
            assert restored_web["merkle_root_sha256"] == bk_meta["integrity"]["merkle_root_sha256"]
    finally:
        srv.shutdown()
        srv.server_close()

    # Проверка отказа бэкапа на отсутствующей БД
    with pytest.raises(FileNotFoundError):
        export_workspace_backup(tmp_path / "missing.db", tmp_path / "x.zip")


def test_synchronized_submission_bundle_docx_html_json_letter_and_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "bundle.db"
    prof_path = tmp_path / "profile.json"
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    save_profile_json(prof, prof_path, expected_revision=None)

    assert cli_main(["demo", "--db", str(db_path), "--review-dir", str(tmp_path / "rw")]) == 0
    capsys.readouterr()

    bundle_zip = tmp_path / "vac_001_bundle.zip"
    assert (
        cli_main(
            [
                "export-bundle",
                "--vacancy-id",
                "vac_001",
                "--db",
                str(db_path),
                "--profile",
                str(prof_path),
                "--contact-scope",
                "email",
                "--out",
                str(bundle_zip),
            ]
        )
        == 0
    )
    out = json.loads(capsys.readouterr().out)
    manifest = out["manifest"]
    assert manifest["vacancy_id"] == "vac_001"
    assert manifest["truth_grounded"] is True
    assert manifest["all_letter_facts_in_resume"] is True
    assert manifest["contact_scope"]["shared_channels"] == ["email"]
    assert "phone" in manifest["contact_scope"]["omitted_channels"]

    with zipfile.ZipFile(bundle_zip, "r") as zf:
        assert set(zf.namelist()) == {
            "bundle_manifest.json",
            "resume.docx",
            "resume.html",
            "resume.json",
            "cover_letter.txt",
        }
        for name, meta in manifest["files"].items():
            assert hashlib.sha256(zf.read(name)).hexdigest() == meta["sha256"]
        docx_tmp = tmp_path / "extracted.docx"
        docx_tmp.write_bytes(zf.read("resume.docx"))
        docx_text = extract_docx_text(docx_tmp)
        assert prof.email in docx_text and prof.phone not in docx_text

    # Если профиль изменился после создания черновика -> fail-closed DraftChangedError
    changed_prof = replace(prof, city="Новосибирск")
    with SQLiteStateRepository(db_path) as repo:
        vac = repo.get_vacancy("vac_001")
        rec = repo.get_application("vac_001")
    assert vac is not None and rec is not None
    with pytest.raises(DraftChangedError):
        build_application_submission_bundle(rec, vac, changed_prof)

    # Web GET /api/applications/vac_001/bundle?channels=email (200) и 409 при устаревшем профиле
    srv, runtime = create_web_dashboard_server(
        policy=ApplicationPolicy(mode=ExecutionMode.APPROVAL),
        profile=prof,
        db_path=db_path,
        review_dir=tmp_path / "rw",
        host="127.0.0.1",
        port=0,
        llm_mode="heuristic",
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        with urllib.request.urlopen(f"{base}/api/applications/vac_001/bundle?channels=email") as resp:
            assert resp.status == 200
            assert 'filename="bundle_vac_001.zip"' in resp.headers.get("Content-Disposition", "")
            assert len(resp.read()) > 500
        runtime.profile = changed_prof
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"{base}/api/applications/vac_001/bundle?channels=email")
        assert exc_info.value.code == 409
    finally:
        srv.shutdown()
        srv.server_close()


def test_keyword_gap_diff_3_buckets_implied_skills_and_title_alignment(capsys: pytest.CaptureFixture[str]) -> None:
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    base_vac = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")[0]
    # Вакансия просит Python (exact), SQL (implied через postgresql -> sql), и Rust (genuine gap)
    vac = Vacancy(
        vacancy_id="gap_test_1",
        employer_id="emp_gap",
        employer_name="ТестТех",
        title="Python Backend Developer (Rust)",
        professional_role="Программист, разработчик",
        area="Москва",
        work_format="remote",
        key_skills=("Python", "SQL", "Rust"),
        description="Требования: Python, SQL, Rust, PostgreSQL.",
        published_at=REF_NOW,
    )
    slot = prof.get_slot("res_python_backend")
    diff = compute_keyword_gap_diff(vac, prof, slot=slot, now=REF_NOW)
    assert "python" in diff["exact_matches"]
    assert "postgresql" in diff["exact_matches"]
    assert "rust" in diff["genuine_gaps"]
    assert diff["title_alignment"]["ratio"] > 0.0
    assert "python" in diff["title_alignment"]["matched_terms"]

    # CLI adapt-resume включает keyword_gap_diff
    assert cli_main(["adapt-resume", "--vacancy-id", base_vac.vacancy_id]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert "keyword_gap_diff" in cli_out
    assert "exact_matches" in cli_out["keyword_gap_diff"]
    assert "title_alignment" in cli_out["keyword_gap_diff"]


def test_cli_readiness_go_no_go_and_web_launch_ui_buttons(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "ready.db"
    assert cli_main(["demo", "--db", str(db_path), "--review-dir", str(tmp_path / "rw")]) == 0
    capsys.readouterr()

    assert cli_main(["readiness", "--db", str(db_path)]) == 0
    rdy = json.loads(capsys.readouterr().out)
    assert rdy["ready"] is True
    assert rdy["blockers"] == []
    assert rdy["notary_off_equals_on"] is True
    assert rdy["db"]["audit_chain_ok"] is True
    assert rdy["db"]["state_event_consistency_ok"] is True

    # Портим событие в SQLite -> readiness возвращает exit code 1 и AUDIT_CHAIN_CORRUPTED
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("UPDATE state_events SET reason='TAMPERED' WHERE id=1")
        conn.commit()
    assert cli_main(["readiness", "--db", str(db_path)]) == 1
    bad = json.loads(capsys.readouterr().out)
    assert bad["ready"] is False
    assert "AUDIT_CHAIN_CORRUPTED" in bad["blockers"]

    # Проверяем наличие новых кнопок UI в Web Control Center (без inline script)
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    srv, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(mode=ExecutionMode.APPROVAL),
        profile=prof,
        db_path=tmp_path / "ui.db",
        review_dir=tmp_path / "rw_ui",
        host="127.0.0.1",
        port=0,
        llm_mode="heuristic",
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        html_body = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
        assert 'id="btn-dl-docx"' in html_body
        assert 'id="btn-export-backup"' in html_body
        assert 'value="calm_pace"' in html_body
        assert not re.search(r"<script(?![^>]*\bsrc=)", html_body, re.IGNORECASE)
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture
def workspace_copy(tmp_path: Path) -> Path:
    source = tmp_path / "source.db"
    with SQLiteStateRepository(source):
        pass
    archive = tmp_path / "source.zip"
    export_workspace_backup(source, archive, profile_path=ROOT / "data/fixtures/candidate_profile.example.json")
    return archive


@pytest.mark.parametrize("case", ["duplicate", "undeclared", "wrong_size", "no_root", "count", "empty_db"])
def test_rehearsal_validates_the_complete_manifest(workspace_copy: Path, tmp_path: Path, case: str) -> None:
    with zipfile.ZipFile(workspace_copy) as src:
        entries = {name: src.read(name) for name in src.namelist()}
    manifest = json.loads(entries.pop("manifest.json"))
    if case == "undeclared":
        del manifest["files"]["candidate_profile.json"]
    elif case == "wrong_size":
        manifest["files"]["hh_agent.db"]["bytes"] += 1
    elif case == "no_root":
        del manifest["integrity"]["merkle_root_sha256"]
    elif case == "count":
        manifest["integrity"]["audit_events"] += 1
    elif case == "empty_db":
        entries["hh_agent.db"] = b""
        manifest["files"]["hh_agent.db"] = {"sha256": hashlib.sha256(b"").hexdigest(), "bytes": 0}
    changed = tmp_path / "changed.zip"
    with zipfile.ZipFile(changed, "w") as dst:
        dst.writestr("manifest.json", json.dumps(manifest))
        for name, data in entries.items():
            dst.writestr(name, data)
        if case == "duplicate":
            with pytest.warns(UserWarning, match="Duplicate"):
                dst.writestr("hh_agent.db", entries["hh_agent.db"])
    with pytest.raises((SecurityViolationError, ValueError)):
        verify_workspace_backup(changed)


def test_failed_export_keeps_last_verified_copy(workspace_copy: Path, tmp_path: Path, monkeypatch) -> None:
    original = workspace_copy.read_bytes()
    source = tmp_path / "source.db"
    with pytest.raises(ValueError):
        export_workspace_backup(source, source)
    assert cli_main(["backup", "--db", str(source), "--profile", str(tmp_path / "missing.json"),
                     "--out", str(workspace_copy)]) == 1
    monkeypatch.setattr(backup, "_MAX_UNCOMPRESSED_BYTES", source.stat().st_size + 1)
    with pytest.raises(SecurityViolationError):
        export_workspace_backup(source, workspace_copy)
    assert workspace_copy.read_bytes() == original
    assert not list(tmp_path.glob(".backup-*"))


def test_restore_never_replaces_live_files_or_publishes_a_partial_pair(workspace_copy: Path, tmp_path: Path, monkeypatch) -> None:
    db, profile = tmp_path / "target.db", tmp_path / "profile.json"
    wal = tmp_path / "target.db-wal"
    wal.write_bytes(b"live")
    with pytest.raises(FileExistsError):
        restore_workspace_backup(workspace_copy, db, profile_path=profile)
    assert wal.read_bytes() == b"live" and not db.exists() and not profile.exists()
    wal.unlink()
    with pytest.raises(ValueError):
        restore_workspace_backup(workspace_copy, db, profile_path=db)

    link = backup.os.link

    def raced_link(source, destination):
        if destination == profile:
            profile.write_bytes(b"written by another process")
        link(source, destination)

    monkeypatch.setattr(backup.os, "link", raced_link)
    with pytest.raises(FileExistsError):
        restore_workspace_backup(workspace_copy, db, profile_path=profile)
    assert profile.read_bytes() == b"written by another process"
    assert not db.exists() and not list(tmp_path.glob(".restore-*"))
