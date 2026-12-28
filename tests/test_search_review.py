"""Раздельный учёт переходов и приватность локального календаря."""

from datetime import UTC, datetime

import pytest

from hh_agent.application.search_review import calendar_entry, compare_stages, mark_overlaps, meeting_values
from hh_agent.domain.errors import DraftChangedError
from hh_agent.infrastructure.loaders import load_vacancies
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository


def test_parallel_funnels_keep_unknown_denominators_and_zero_successes():
    stages = compare_stages([
        {"impressions": 2000, "opens": 40, "inbound": 4, "sent": 0, "replies": 0},
        {"impressions": 200, "opens": 40, "inbound": 4, "sent": 5, "replies": 0},
    ])
    assert stages[0]["delta_pp"] == 18 and stages[1]["delta_pp"] == 0
    assert stages[2]["delta_pp"] is None and stages[2]["samples"][0] is None
    assert stages[2]["samples"][1]["rate"] == 0
    assert stages[2]["samples"][1]["interval"] == (0, 0.4345)
    assert stages[3]["samples"] == [None, None]
    for count in (-1, 3, False, 1.1):
        with pytest.raises(ValueError):
            compare_stages([{"sent": 2, "replies": count}, {}])


def test_overlapping_nested_and_touching_meetings():
    def at(t, minutes):
        return meeting_values({"start": "2026-12-20T" + t, "stage": "hr", "minutes": minutes})

    items = [at("10:00+03:00", 60), at("07:15Z", 5), at("07:50Z", 10), at("08:00Z", 10)]
    mark_overlaps(items)
    assert [m["overlap"] for m in items] == [True, True, True, False]
    with pytest.raises(ValueError):
        at("10:15", 30)
    with pytest.raises(ValueError):
        at("10:15Z", 0)


def test_meeting_edit_conflict_export_and_retention(tmp_path):
    vac = load_vacancies("data/fixtures/sample_vacancies.json")[0]
    with SQLiteStateRepository(tmp_path / "meet.db") as repo:
        repo.upsert_vacancy(vac)
        values = meeting_values({"stage": "technical", "start": "2026-12-22T23:45Z", "minutes": 45,
                                 "clarify": "Private note\r\nATTENDEE:example"})
        repo.save_meeting(vac.vacancy_id, values)
        item, = repo.list_meetings()
        now = datetime(2026, 12, 24, tzinfo=UTC)
        ics = calendar_entry(item, now)
        assert "DTEND:20261223T003000Z\r\n" in ics and "ATTENDEE" not in ics and "Private" not in ics
        assert all(len(line.encode()) <= 75 for line in ics.splitlines())
        repo.save_meeting(vac.vacancy_id, dict(values, minutes=20), item["id"], 1)
        with pytest.raises(DraftChangedError):
            repo.save_meeting(vac.vacancy_id, None, item["id"], 1)
        edit, = repo.list_meetings()
        assert edit["revision"] == 2 and edit["uid"] == item["uid"]
        repo.purge_expired_data(retention_days=1, now=now)
        assert not repo.list_meetings() and not repo.list_events()
