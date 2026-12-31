import json
from pathlib import Path
from typing import Any

import pytest

from hh_agent.domain.models import ApplicationPolicy, ApplicationState, ExecutionMode, Vacancy
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.infrastructure.vacancy_inbox import VacancyInbox
from hh_agent.interfaces import web_dashboard as web
from hh_agent.interfaces.cli import build_parser

PROFILE = Path("data/fixtures/candidate_profile.example.json")
TEXT = "Python Developer\nКомпания: Синтетик\nRemote. Python, PostgreSQL, Docker, FastAPI\nот 350 000 ₽ gross"


def _page(identifier: str, *, expires: str = "2099-12-31") -> str:
    posting = {
        "@type": "JobPosting", "identifier": identifier, "title": "Senior Python Developer",
        "jobLocationType": "TELECOMMUTE", "hiringOrganization": {"name": "Синтетик"},
        "description": "Python, FastAPI, PostgreSQL, Docker, Redis. Разработка сервисов на Python.",
        "baseSalary": {"currency": "RUR", "value": {"minValue": 320000}},
        "validThrough": expires,
    }
    return '<script type="application/ld+json">' + json.dumps(posting) + "</script>"


def test_inbox_opt_in_and_shared_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HH_AGENT_INBOX_ENABLED", raising=False)
    assert build_parser().parse_args(["serve"]).inbox_dir is None
    monkeypatch.setenv("HH_AGENT_INBOX_ENABLED", "true")
    assert build_parser().parse_args(["serve"]).inbox_dir == Path("data/private/vacancies")
    assert build_parser().parse_args(["serve", "--no-inbox"]).inbox_dir is None
    assert build_parser().parse_args(["serve", "--inbox-dir", str(tmp_path)]).inbox_dir == tmp_path
    ready = False
    seen: list[Vacancy] = []

    def ingest(v: Vacancy) -> str:
        seen.append(v)
        return "processed"

    inbox = VacancyInbox(tmp_path, ingest, profile_ready=lambda: ready)
    job = tmp_path / "private-job.txt"
    job.write_text(TEXT, encoding="utf-8-sig")
    inbox.scan()
    assert inbox.status()["state"] == "profile_required"
    ready = True
    inbox.scan()
    assert inbox.status()["pending"] == 1
    job.write_text(TEXT + " и тесты", encoding="utf-8")
    inbox.scan()
    assert not seen
    pause = tmp_path / ".pause"
    pause.touch()
    inbox.scan()
    assert inbox.status()["state"] == "paused" and not seen
    pause.unlink()
    for _ in range(4):
        inbox.scan()
    assert len(seen) == 1 and seen[0].description.endswith("и тесты")
    assert seen[0].vacancy_id.startswith("inbox_")
    assert "private-job" not in str(inbox.status())
    inbox.stop()


def test_inbox_ignores_partial_files_and_recovers(tmp_path: Path) -> None:
    attempts = 0

    def ingest(v: Vacancy) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("temporary")
        assert v.archived and ".." not in v.vacancy_id
        return "processed"

    directory = tmp_path / "in"
    inbox = VacancyInbox(directory, ingest, profile_ready=lambda: True)
    inbox.scan()
    assert inbox.status()["state"] == "missing"
    directory.mkdir()
    (directory / "vacancy.html").write_text(_page("../../private", expires="2020-01-01"), encoding="utf-8")
    (directory / "ignore.txt.part").write_bytes(b"pending")
    (directory / "bad.htm").write_bytes(b"<html>sign in</html>")
    (directory / "invalid.md").write_bytes(b"\xff")
    (directory / "too-large.txt").write_bytes(b"x" * (4 * 1024 * 1024 + 1))
    (directory / "empty.txt").touch()
    (directory / "private.json").write_bytes(b"{}")
    (directory / "dir.txt").mkdir()
    inbox.scan()
    inbox.scan()
    # private.json теперь проверяется как карьерный фид ({} -> invalid).
    assert inbox.status()["invalid"] == 6 and inbox.status()["retrying"] == 1
    inbox.scan()
    inbox.scan()
    assert attempts == 2 and inbox.status()["processed"] == 1


def test_local_pipeline_restarts_without_reassessment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = web.build_llm_provider
    modes: list[str] = []

    def local(*args: Any, **kwargs: Any) -> Any:
        assert kwargs["provider_mode"] == "heuristic"
        assert args[0].mode == ExecutionMode.APPROVAL
        assert not args[0].enable_real_apply and not args[0].auto_apply_enabled
        modes.append(kwargs["provider_mode"])
        return original(*args, **kwargs)

    monkeypatch.setattr(web, "build_llm_provider", local)
    db = tmp_path / "offline.db"
    profile = load_candidate_profile(PROFILE)
    config = ApplicationPolicy(mode=ExecutionMode.AUTO, auto_min_score=0, enable_real_apply=True, auto_apply_enabled=True)
    directory = tmp_path / "in"
    directory.mkdir()
    job = directory / "job.html"
    job.write_text(_page("test"), encoding="utf-8")
    for expected in ("processed", "duplicates"):
        runtime = web._DashboardRuntime(
            policy=config, profile=profile, db_path=db, review_dir=tmp_path / "reviews",
            profile_path=PROFILE, llm_mode="openai_compat",
        )
        inbox = VacancyInbox(directory, runtime._ingest_local, profile_ready=runtime._profile_ready)
        inbox.scan()
        inbox.scan()
        assert inbox.status()[expected] == 1
        assert runtime.policy == config
        with web.SQLiteStateRepository(db) as repo:
            records = repo.list_applications()
            assert len(records) == 1
            assert records[0].state == ApplicationState.AWAITING_APPROVAL
            assert repo.verify_audit_chain()[0] and repo.verify_state_event_consistency()[0]
    assert modes == ["heuristic"]
    runtime.start_inbox(directory)
    assert runtime.inbox is not None
    runtime.inbox.stop()
    assert runtime.inbox.status()["state"] == "stopped"
