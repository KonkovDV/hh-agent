"""Повторный импорт локальных выгрузок и границы подтверждения пользователем."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from hh_agent.domain.errors import IllegalStateTransitionError
from hh_agent.domain.models import ApplicationPolicy, ApplicationRecord, ApplicationState, ExecutionMode
from hh_agent.infrastructure.career_page_import import import_career_feed
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.vacancy_inbox import VacancyInbox
from hh_agent.interfaces import web_dashboard as web

JOB = {
    "id": "engineer", "title": "Python Backend Developer", "company": "Учебная лаборатория",
    "description": "Разработка API на Python и FastAPI. PostgreSQL, Docker.",
    "work_format": "remote", "salary_from": 300_000, "skills": ["Python", "FastAPI"],
}


@pytest.fixture
def runtime(tmp_path: Path) -> web._DashboardRuntime:
    return web._DashboardRuntime(
        policy=ApplicationPolicy(mode=ExecutionMode.AUTO, enable_real_apply=True, auto_apply_enabled=True, auto_min_score=0),
        profile=load_candidate_profile(Path("data/fixtures/candidate_profile.example.json")),
        db_path=tmp_path / "state.db", review_dir=tmp_path / "review", llm_mode="openai_compat",
    )


def upload(runtime: web._DashboardRuntime, rows: list[Any]) -> dict[str, Any]:
    data = json.dumps(rows).encode()
    return runtime.ingest_career_feed_upload(filename="jobs.json", content_b64=base64.b64encode(data).decode())


@pytest.mark.parametrize("state", [ApplicationState.AWAITING_APPROVAL, ApplicationState.APPROVED])
@pytest.mark.parametrize("change", [
    {"salary_from": 100_000}, {"has_test": True}, {"response_url": "https://example.org/apply"},
    {"response_letter_required": True}, {"role": "Lead"}, {"work_format": "office"},
])
def test_changed_terms_invalidate_review(runtime, tmp_path, state, change):
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps([JOB]), encoding="utf-8")
    with SQLiteStateRepository(runtime.db_path) as repo:
        vid, = import_career_feed(path, repository=repo).created_ids
        v = repo.get_vacancy(vid)
        repo.save_application(ApplicationRecord(vid, v.employer_id, state=state))
        unchanged = upload(runtime, [dict(JOB, published_at=v.published_at.replace(microsecond=0).isoformat())])
        assert unchanged["matched_unchanged_ids"] == [vid]
        assert repo.get_application(vid).state == state
        report = upload(runtime, [dict(JOB, **change)])
        assert report["updated_ids"] == [vid] and report["review_count"] == 1
        assert repo.get_application(vid).state == ApplicationState.PAUSED_HUMAN_ACTION
        assert repo.get_application(vid).pause_reason == "VACANCY_CHANGED"
        assert len(repo.list_manual_queue()) == 1
        with pytest.raises(IllegalStateTransitionError):
            runtime._build_pipeline(repo, local_only=True).confirm_submitted(vid)
        assert upload(runtime, [dict(JOB, **change)])["processed"] == []
        assert len(repo.vacancy_history(vid)["versions"]) == 2
        assert len(repo.list_events(vid)) == 1
        assert repo.verify_state_event_consistency()[0]
        assert repo.assert_audit_chain_intact() == 1


@pytest.mark.parametrize("change", [{"salary_from": 100_000}, {"archived": True}])
def test_feed_write_rolls_back_with_event(tmp_path, monkeypatch, change):
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps([JOB]), encoding="utf-8")
    with SQLiteStateRepository(":memory:") as repo:
        vid, = import_career_feed(path, repository=repo).created_ids
        original = repo.get_vacancy(vid)
        repo.save_application(ApplicationRecord(vid, original.employer_id, state=ApplicationState.APPROVED))
        path.write_text(json.dumps([dict(JOB, **change)]), encoding="utf-8")

        def reject_event(*args, **kwargs):
            raise OSError("write failed")

        monkeypatch.setattr(repo, "append_event", reject_event)
        with pytest.raises(OSError, match="write failed"):
            import_career_feed(path, repository=repo)
        assert repo.get_vacancy(vid) == original
        assert repo.get_application(vid).state == ApplicationState.APPROVED
        assert len(repo.vacancy_history(vid)["versions"]) == 1
        assert not repo.list_manual_queue()


def test_web_feed_is_local_and_resumes(runtime, monkeypatch):
    original = web.build_llm_provider
    modes = []

    def check_local(policy, *args, **kwargs):
        assert policy.mode == ExecutionMode.APPROVAL
        assert not policy.auto_apply_enabled and not policy.enable_real_apply
        assert kwargs["provider_mode"] == "heuristic"
        modes.append(policy.mode)
        return original(policy, *args, **kwargs)

    monkeypatch.setattr(web, "build_llm_provider", check_local)
    monkeypatch.setattr(web, "_MAX_WEB_FEED_PROCESS", 1)
    feed = [dict(JOB, has_test="да"), dict(JOB, id="link", response_url="https://example.org/form")]
    first = upload(runtime, feed)
    assert first["remaining_count"] == 1 and first["processed"][0]["reason"] == "EMPLOYER_TEST_REQUIRED"
    second = upload(runtime, feed)
    assert second["remaining_count"] == 0 and second["processed"][0]["reason"] == "EXTERNAL_RESPONSE_URL"
    assert second["processed"][0]["vacancy_id"] != first["processed"][0]["vacancy_id"]
    assert not upload(runtime, feed)["processed"]
    page = '<script type="application/ld+json">' + json.dumps({
        "@type": "JobPosting", "identifier": "html-test", "description": JOB["description"],
        "title": JOB["title"], "validThrough": "2099-01-01", "hiringOrganization": {"name": JOB["company"]},
    }) + "</script>"
    result = runtime.ingest_career_feed_upload(filename="one.html", content_b64=base64.b64encode(page.encode()).decode())
    assert result["hitl_enforced"] and result["processed"][0]["state"] != "SUBMITTED"
    assert len(modes) >= 3


def test_bad_rows_are_counted_and_do_not_stop_a_valid_import(runtime):
    bad = [None, 42, {"is_open": "?"}, {"status": "pending"}, {"published_at": 123},
           {"salary_to": 50_000}, {"response_url": "not a URL"}, {"has_test": "unclear"},
           {"salary_from": 10**30}, {"description": ["Python"]}, {"title": 10}]
    report = upload(runtime, [dict(JOB, **r) if isinstance(r, dict) else r for r in bad] + [
        dict(JOB, archived="да"), dict(JOB, id="office", work_format="office", has_test="1"),
    ])
    assert report["invalid_rows"] == len(bad) and report["total_rows"] == len(bad) + 2
    assert len(report["closed_removed_ids"]) == len(report["processed"]) == 1
    with SQLiteStateRepository(runtime.db_path) as repo:
        assert repo.get_vacancy(report["created_ids"][0]).work_format == "office"


@pytest.mark.parametrize("closure_first", [True, False])
def test_closed_id_wins_and_submitted_history_survives(runtime, tmp_path, closure_first):
    path = tmp_path / "two.json"
    path.write_text(json.dumps([JOB, dict(JOB, id="sent")]), encoding="utf-8")
    with SQLiteStateRepository(runtime.db_path) as repo:
        pending, sent = import_career_feed(path, repository=repo).created_ids
        for vid, state in ((pending, ApplicationState.APPROVED), (sent, ApplicationState.SUBMITTED)):
            repo.save_application(ApplicationRecord(vid, repo.get_vacancy(vid).employer_id, state=state))
        close = {"company": JOB["company"], "id": JOB["id"], "status": "closed"}
        rows = [close, dict(close, id="sent"), JOB]
        result = upload(runtime, rows if closure_first else rows[::-1])
        assert not result["processed"] and result["invalid_rows"] == 1
        assert set(result["closed_removed_ids"]) == {pending, sent}
        assert repo.get_application(pending).state == ApplicationState.WITHDRAWN
        assert repo.get_application(sent).state == ApplicationState.SUBMITTED
        assert repo.get_vacancy(pending).title == JOB["title"]
        assert all(repo.get_vacancy(vid).archived for vid in (pending, sent))
        assert repo.verify_state_event_consistency()[0]


def test_inbox_reconciles_known_jobs_beyond_cap(runtime, tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    feed = folder / "input.csv"
    inbox = VacancyInbox(folder, runtime._ingest_local, profile_ready=lambda: True, reconcile=runtime._reconcile_inbox)

    def load(rows):
        feed.write_text("id,title,company,description,work_format,archived,has_test\n" + "".join(
            f"{i},Backend,Lab,Python,hybrid,{closed},true\n" for i, closed in rows
        ), encoding="utf-8")
        inbox.scan()
        inbox.scan()
        assert inbox.status()["retrying"] == 0

    load([("first", "false")])
    with SQLiteStateRepository(runtime.db_path) as repo:
        original, = repo.list_vacancies()
        assert original.work_format == "hybrid" and original.has_test
        load([(str(i), "false") for i in range(65)] + [("first", "true"), ("unknown", "true")])
        assert repo.get_vacancy(original.vacancy_id).archived
        assert repo.get_application(original.vacancy_id).state == ApplicationState.WITHDRAWN
        assert len(repo.list_vacancies()) == 65
        assert repo.verify_state_event_consistency()[0]
        assert not any(q.vacancy_id == original.vacancy_id for q in repo.list_manual_queue())
