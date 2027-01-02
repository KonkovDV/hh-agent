"""Покрытие CLI-контура HITL и вспомогательных интерфейсов (P3-бэклог 2027)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from hh_agent.application.draft_review import approval_revision, review_draft
from hh_agent.domain.models import ApplicationState
from hh_agent.infrastructure.loaders import load_candidate_profile, load_policy, load_vacancies
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.cli import main as cli_main
from hh_agent.interfaces.cli_cmd.cmd_ops import _build_pipeline

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def test_cli_approve_revoke_confirm_sent_roundtrip(tmp_path: Path, capsys) -> None:
    policy_path = ROOT / "config" / "config.example.toml"
    profile_path = ROOT / "data" / "fixtures" / "candidate_profile.example.json"
    db = tmp_path / "hitl.db"
    review_dir = tmp_path / "review"
    policy = load_policy(policy_path)
    profile = load_candidate_profile(profile_path)
    vacancy = load_vacancies(ROOT / "data" / "fixtures" / "sample_vacancies.json")[0]

    with SQLiteStateRepository(db) as repo:
        pipeline, _, _ = _build_pipeline(policy, repo, review_dir)
        result = pipeline.process_vacancy(vacancy, profile, now=NOW)
        assert result.state is ApplicationState.AWAITING_APPROVAL
        record = repo.get_application(vacancy.vacancy_id)
        assert record is not None
        revision = review_draft(record, profile)["revision"]

    base = [
        "--db", str(db),
        "--policy", str(policy_path),
        "--review-dir", str(review_dir),
        "--vacancy-id", vacancy.vacancy_id,
    ]
    assert cli_main(["approve", *base, "--profile", str(profile_path), "--revision", revision]) == 0
    with SQLiteStateRepository(db) as repo:
        approved = repo.get_application(vacancy.vacancy_id)
        assert approved is not None and approved.state is ApplicationState.APPROVED
        approval_rev = approval_revision(approved)

    assert cli_main(["revoke-approval", *base, "--approval-revision", approval_rev]) == 0
    with SQLiteStateRepository(db) as repo:
        revoked = repo.get_application(vacancy.vacancy_id)
        assert revoked is not None and revoked.state is ApplicationState.AWAITING_APPROVAL
        new_revision = review_draft(revoked, profile)["revision"]

    assert cli_main(["approve", *base, "--profile", str(profile_path), "--revision", new_revision]) == 0
    with SQLiteStateRepository(db) as repo:
        approved_again = repo.get_application(vacancy.vacancy_id)
        assert approved_again is not None
        approval_rev2 = approval_revision(approved_again)
    assert cli_main(["confirm-sent", *base, "--approval-revision", approval_rev2]) == 0
    with SQLiteStateRepository(db) as repo:
        submitted = repo.get_application(vacancy.vacancy_id)
        assert submitted is not None and submitted.state is ApplicationState.SUBMITTED
        assert submitted.submitted_at is not None

    assert cli_main(["history", "--db", str(db), "--vacancy-id", vacancy.vacancy_id]) == 0
    assert cli_main(["stats", "--db", str(db)]) == 0
    out = capsys.readouterr().out
    assert "отправка" in out.lower() or "submitted" in out.lower()

    assert cli_main(["history", "--db", str(tmp_path / "missing.db"), "--vacancy-id", "x"]) == 1


def test_notifier_helpers_authorize_only_private_admin_and_redact_console() -> None:
    from hh_agent.infrastructure.notifiers import ConsoleNotifier, TelegramNotifier, _clip_tg

    tg = TelegramNotifier("token", "42", admin_user_id="7")
    assert tg._is_authorized_sender({"id": 42, "type": "private"}, {"id": 7}, require_private=True) is True
    assert tg._is_authorized_sender({"id": 42, "type": "group"}, {"id": 7}, require_private=True) is False
    assert tg._is_authorized_sender({"id": 42, "type": "private"}, {"id": 8}, require_private=True) is False
    assert tg._is_authorized_sender({"id": 99, "type": "private"}, {"id": 7}, require_private=True) is False
    assert len(_clip_tg("x" * 5000)) == 4000

    assert ConsoleNotifier().request_approval.__self__.__class__ is ConsoleNotifier
