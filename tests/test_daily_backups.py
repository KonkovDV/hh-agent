from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from hh_agent.infrastructure.backup import export_workspace_backup, verify_workspace_backup
from hh_agent.infrastructure.daily_backups import DailyBackups
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.cli import build_parser


def test_daily_backup_is_local_compose_opt_in(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("HH_AGENT_DAILY_BACKUP_DIR", raising=False)
    assert build_parser().parse_args(["serve"]).daily_backup_dir is None
    monkeypatch.setenv("HH_AGENT_DAILY_BACKUP_DIR", str(tmp_path))
    assert build_parser().parse_args(["serve"]).daily_backup_dir == tmp_path
    monkeypatch.setenv("HH_AGENT_DAILY_BACKUP_DIR", "")
    assert build_parser().parse_args(["serve"]).daily_backup_dir is None
    args = build_parser().parse_args(["serve", "--daily-backup-dir", str(tmp_path)])
    assert args.daily_backup_dir == tmp_path


def test_daily_backup_restart_and_corruption(tmp_path: Path) -> None:
    calls: list[Path] = []
    db = tmp_path / "source.db"
    with SQLiteStateRepository(db):
        pass

    def create(target: Path) -> bool:
        export_workspace_backup(db, target, profile_path="data/fixtures/candidate_profile.example.json")
        calls.append(target)
        return True

    today = datetime.now(UTC).date()
    service = DailyBackups(tmp_path, create)
    service.check_day(today)
    service.check_day(today)
    assert len(calls) == 1
    archive = calls[0]
    assert verify_workspace_backup(archive)["profile_included"]
    restarted = DailyBackups(tmp_path, create)
    restarted.check_day(today)
    assert len(calls) == 1 and restarted.status()["state"] == "verified"
    archive.write_bytes(b"interrupted copy")
    restarted.check_day(today)
    assert calls == [archive, archive]
    assert verify_workspace_backup(archive)["restore_verified"]
    archive.unlink()
    restarted.check_day(today)
    assert len(calls) == 3 and verify_workspace_backup(archive)["restore_verified"]


def test_daily_backup_retries_without_exposing_paths_and_rotates_seven_slots(tmp_path: Path) -> None:
    paths: list[Path] = []

    def create(target: Path) -> bool:
        paths.append(target)
        if len(paths) == 1:
            return False
        if len(paths) in (2, 4):
            raise OSError("private location")
        target.touch()
        return True

    service = DailyBackups(tmp_path, create)
    monday = date(2026, 12, 21)
    service.check_day(monday)
    assert service.status()["state"] == "waiting_for_workspace"
    service.check_day(monday)
    assert service.status() == {"state": "retrying", "verified_day_utc": None}
    service.check_day(monday)
    service.check_day(monday + timedelta(days=1))
    assert service.status() == {"state": "retrying", "verified_day_utc": monday.isoformat()}
    for offset in range(1, 9):
        service.check_day(monday + timedelta(days=offset))
    assert len(set(paths)) == 7
    assert paths[0] == paths[-2] and paths[-1] == paths[3]
    assert service.status()["verified_day_utc"] == (monday + timedelta(days=8)).isoformat()
