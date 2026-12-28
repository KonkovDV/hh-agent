"""Восстановление профиля, ротация снимков и сбои до замены файла."""

from __future__ import annotations

import hashlib
import os
from dataclasses import replace
from datetime import UTC, datetime, tzinfo
from pathlib import Path

import pytest

from hh_agent.domain.errors import DraftChangedError
from hh_agent.infrastructure import profile_history as history
from hh_agent.infrastructure.runtime_config import import_resume_text_to_profile

PROFILE = import_resume_text_to_profile("Разработчик\n- Поддерживал сервис на Python.")


def test_failed_snapshot_keeps_current_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "profile.json"
    history.save_profile_json(PROFILE, target)
    before = target.read_bytes()
    original = os.replace

    def fail_snapshot(source: Path, dest: Path) -> None:
        if dest.parent != target.parent:
            raise OSError("snapshot write failed")
        original(source, dest)

    monkeypatch.setattr(history.os, "replace", fail_snapshot)
    with pytest.raises(OSError, match="snapshot write failed"):
        history.save_profile_json(replace(PROFILE, city="Томск"), target, expected_revision=history.file_revision(target))
    assert target.read_bytes() == before
    assert list(tmp_path.iterdir()) == [target]


def test_versions_in_one_second_and_failed_replace_preserve_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return datetime(2026, 1, 1, 12, tzinfo=UTC)

    monkeypatch.setattr(history, "datetime", FrozenClock)
    target = tmp_path / "profile.json"
    directory = tmp_path / ".profile_snapshots"
    directory.mkdir()
    unrelated = directory / "notes.json"
    unrelated.write_bytes(b"{}")
    revisions = []
    for i in range(13):
        history.save_profile_json(replace(PROFILE, city=str(i)), target, expected_revision=history.file_revision(target))
        revisions.append(history.file_revision(target))
    versions = history.list_profile_snapshots(target)
    assert [v["sha256"] for v in versions] == revisions[-2:-12:-1]
    assert unrelated.read_bytes() == b"{}"
    latest = history.read_profile_snapshot(target, versions[0]["snapshot_id"])
    assert latest.profile.city == "11"

    original = os.replace

    def fail_profile(source: Path, dest: Path) -> None:
        if dest == target:
            raise OSError("profile write failed")
        original(source, dest)

    monkeypatch.setattr(history.os, "replace", fail_profile)
    with pytest.raises(OSError, match="profile write failed"):
        history.rollback_profile_snapshot(target, versions[-1]["snapshot_id"])
    assert history.file_revision(target) == revisions[-1]
    assert history.list_profile_snapshots(target) == versions
    assert not list(tmp_path.rglob(".profile-*"))


@pytest.mark.parametrize("legacy", [True, False])
def test_rollback_checks_version_contents_before_writing(tmp_path: Path, legacy: bool) -> None:
    target = tmp_path / "profile.json"
    history.save_profile_json(PROFILE, target)
    before = target.read_bytes()
    history.save_profile_json(replace(PROFILE, city="Томск"), target, expected_revision=history.file_revision(target))
    latest = target.read_bytes()
    name = history.list_profile_snapshots(target)[0]["snapshot_id"]
    snapshot = tmp_path / ".profile_snapshots" / f"{name}.json"
    if legacy:
        name = "20260101T120000Z_" + hashlib.sha256(before).hexdigest()[:12]
        snapshot = snapshot.rename(snapshot.with_name(f"{name}.json"))
    assert history.read_profile_snapshot(target, name).raw == before
    snapshot.write_bytes(latest)
    with pytest.raises(ValueError, match="контрольной сумме"):
        history.rollback_profile_snapshot(target, name)
    assert history.list_profile_snapshots(target) == []
    assert target.read_bytes() == latest
    snapshot.write_bytes(before)
    history.rollback_profile_snapshot(target, name)
    assert target.read_bytes() == before


def test_edit_during_snapshot_is_not_overwritten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "profile.json"
    history.save_profile_json(PROFILE, target)
    before = history.file_revision(target)
    original = os.replace

    def edit_profile(source: Path, dest: Path) -> None:
        original(source, dest)
        if dest != target:
            target.write_bytes(b"outside change")

    monkeypatch.setattr(history.os, "replace", edit_profile)
    with pytest.raises(DraftChangedError):
        history.save_profile_json(replace(PROFILE, city="Томск"), target, expected_revision=before)
    assert target.read_bytes() == b"outside change"
    assert history.list_profile_snapshots(target) == []
