"""Тесты учений восстановления, off-host бэкапов и контракта подписи тега (v1.16.0)."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from hh_agent.infrastructure.backup import export_workspace_backup
from hh_agent.infrastructure.daily_backups import DailyBackups
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository

ROOT = Path(__file__).resolve().parents[1]


def _load_restore_drill():
    path = ROOT / "scripts" / "restore_drill.py"
    spec = importlib.util.spec_from_file_location("repo_script_restore_drill", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_restore_drill_passes_and_never_touches_live_workspace(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    drill = _load_restore_drill()
    live_db = tmp_path / "live.db"
    backup_zip = tmp_path / "backup.zip"
    with SQLiteStateRepository(live_db):
        pass
    before_bytes = live_db.read_bytes()
    before_mtime = live_db.stat().st_mtime_ns

    export_workspace_backup(live_db, backup_zip, profile_path="data/fixtures/candidate_profile.example.json")
    report = drill.run_restore_drill(backup_zip)
    assert report["ok"] is True
    assert report["drill_passed"] is True
    assert report["profile_included"] is True
    assert report["touched_live_workspace"] is False
    assert report["state_event_consistency_ok"] is True
    assert len(report["backup_sha256"]) == 64
    assert live_db.read_bytes() == before_bytes
    assert live_db.stat().st_mtime_ns == before_mtime
    # Zero-PII check: fixture candidate details must never appear in the drill report.
    dumped = json.dumps(report, ensure_ascii=False)
    for forbidden in ("Алексей Смирнов", "a.smirnov@example.ru", "+7 (999)", str(tmp_path)):
        assert forbidden not in dumped

    assert drill.main(["--backup", str(backup_zip)]) == 0
    cli_report = json.loads(capsys.readouterr().out)
    assert cli_report["drill_passed"] is True

    tampered = tmp_path / "tampered.zip"
    tampered.write_bytes(b"corrupted archive bytes")
    assert drill.main(["--backup", str(tampered)]) == 1
    err_report = json.loads(capsys.readouterr().out)
    assert err_report["ok"] is False
    assert err_report["touched_live_workspace"] is False
    assert str(tmp_path) not in json.dumps(err_report)


def test_daily_backups_offhost_opt_in_and_error_isolation(tmp_path: Path) -> None:
    db = tmp_path / "source.db"
    with SQLiteStateRepository(db):
        pass

    def create(target: Path) -> bool:
        export_workspace_backup(db, target, profile_path="data/fixtures/candidate_profile.example.json")
        return True

    today = datetime.now(UTC).date()
    # Default: off-host is disabled with zero calls.
    local_only = DailyBackups(tmp_path / "local", create)
    local_only.check_day(today)
    assert local_only.status()["state"] == "verified"
    assert local_only.offhost_status() == {"enabled": False, "state": "disabled", "synced_day_utc": None}

    # Opt-in hook runs strictly after verified snapshot, once per stamp.
    synced_calls: list[tuple[Path, date]] = []

    def ok_hook(archive: Path, day: date) -> bool:
        synced_calls.append((archive, day))
        return True

    with_hook = DailyBackups(tmp_path / "synced", create, offhost_hook=ok_hook)
    with_hook.check_day(today)
    with_hook.check_day(today)
    assert len(synced_calls) == 1
    assert with_hook.offhost_status() == {
        "enabled": True,
        "state": "synced",
        "synced_day_utc": today.isoformat(),
    }

    # Hook failure never downgrades local verified state and leaks no exception details.
    def failing_hook(archive: Path, day: date) -> bool:
        raise OSError("/secret/offhost/key")

    with_err = DailyBackups(tmp_path / "err", create, offhost_hook=failing_hook)
    with_err.check_day(today)
    assert with_err.status()["state"] == "verified"
    assert with_err.offhost_status() == {"enabled": True, "state": "retrying", "synced_day_utc": None}


def test_backup_offhost_script_and_release_sig_guard_contract() -> None:
    script = (ROOT / "deploy" / "backup-offhost.sh").read_text(encoding="utf-8")
    assert "umask 077" in script
    assert "hh-agent verify-backup --file" in script
    assert "check_key_outside_volume" in script
    assert 'UPLOAD_MODE="${OFFHOST_UPLOAD_MODE:-none}"' in script
    assert "openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt" in script

    release_wf = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "REQUIRE_SIGNED_TAGS" in release_wf
    assert ".verification.verified" in release_wf
    assert "Verify tag signature when enabled by owner" in release_wf
