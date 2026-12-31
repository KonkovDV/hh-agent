"""Контракты на границах правил. Запускаются также на временных копиях пакета."""

from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest

from hh_agent.application.a2a_protocol import A2ASalaryProbeGuard
from hh_agent.domain.salary_tax import whole_net_rub
from hh_agent.infrastructure.backup import export_workspace_backup, restore_workspace_backup
from hh_agent.infrastructure.daily_backups import DailyBackups
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces import mcp_framing
from hh_agent.safety.jcs_merkle import JcsError, canonicalize_jcs
from hh_agent.safety.mandate_outbox import MandateAuthority
from hh_agent.safety.notary import NotaryOutcome, compute_package_outcome
from hh_agent.safety.url_guard import UnsafeUrlError, check_url_syntax


def test_one_warning_changes_outcome():
    result = compute_package_outcome(error_count=0, warning_count=1, intake_blocked=False, hitl_requires_review=False)
    assert result == NotaryOutcome.PASS_WITH_WARNINGS


def test_minimum_mandate_lifetime():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    authority = MandateAuthority(bytes(range(32)))
    mandate = authority.issue("job", "slot", "letter", ttl_minutes=0, now=start)
    assert datetime.fromisoformat(mandate.expires_at) == start + timedelta(minutes=1)


def test_json_integer_range():
    for sign in (-1, 1):
        limit = sign * (2**53 - 1)
        assert canonicalize_jcs(limit) == str(limit)
        with pytest.raises(JcsError):
            canonicalize_jcs(limit + sign)


def test_metadata_exception_is_narrow():
    check_url_syntax("https://100.100.100.201", allow_private=True)
    with pytest.raises(UnsafeUrlError):
        check_url_syntax("https://100.100.100.200", allow_private=True)


def test_frame_limit_is_inclusive(monkeypatch):
    monkeypatch.setattr(mcp_framing, "MAX_MESSAGE_BYTES", 64)
    body = b"{}" + b" " * 62
    assert mcp_framing.read_frame(BytesIO(b"Content-Length: 64\r\n\r\n" + body)) == ({}, True)
    with pytest.raises(mcp_framing.FramingError):
        mcp_framing.read_frame(BytesIO(b"Content-Length: 65\r\n\r\n" + body + b" "))


def test_daily_backup_verifies_existing_slot_on_restart(tmp_path):
    today = datetime.now(UTC).date()
    slot = tmp_path / "hh-agent-daily-v1" / f"day-{today.isoweekday()}.zip"
    slot.parent.mkdir(parents=True, exist_ok=True)
    slot.write_bytes(b"corrupted zip contents")
    calls = 0

    def create(target):
        nonlocal calls
        calls += 1
        return False

    service = DailyBackups(tmp_path, create)
    service.check_day(today)
    assert calls == 1
    assert service.status()["state"] == "waiting_for_workspace"


def test_restore_refuses_live_wal_sidecar(tmp_path):
    src_db = tmp_path / "src.db"
    backup_zip = tmp_path / "backup.zip"
    with SQLiteStateRepository(src_db):
        pass
    export_workspace_backup(src_db, backup_zip)
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "live.db-wal").write_bytes(b"wal")
    with pytest.raises(FileExistsError):
        restore_workspace_backup(backup_zip, dest / "live.db")


def test_whole_net_rub_does_not_round_before_comparison():
    net = whole_net_rub(199_943, "RUR", gross=True)
    assert net == 173_950
    assert net < 174_000


def test_probe_guard_locks_after_max_failed_probes():
    guard = A2ASalaryProbeGuard(max_failed_probes=2)
    guard.record_outcome("emp_x", zopa_exists=False)
    assert not guard.is_locked("emp_x")
    guard.record_outcome("emp_x", zopa_exists=False)
    assert guard.is_locked("emp_x")
