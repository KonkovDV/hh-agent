"""Проверки сравнения двух резюме, подтверждения и сохранности исходного файла."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hh_agent.application.profile_comparison import compare_profiles
from hh_agent.domain.errors import DraftChangedError
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.infrastructure.runtime_config import file_revision, import_resume_text_to_profile, save_profile_json
from hh_agent.interfaces.cli import main

OLD = "Спроектировал индекс для поиска истории заказов в PostgreSQL"
NEW = "Настроил диагностику запросов в PostgreSQL"
DROPPED = "Настроил сбор метрик для службы сопровождения"


def _resume(start: str, *claims: str, end: str | None = None) -> str:
    return json.dumps({
        "title": "Разработчик",
        "experience": [{
            "company": "Учебная компания", "position": "Разработчик", "start": start,
            "end": end, "description": "\n".join(claims),
        }],
    }, ensure_ascii=False)


def test_comparison_uses_claim_text_and_groups_dates_by_role() -> None:
    old = import_resume_text_to_profile(_resume("2021-02", DROPPED, OLD, end="2024-01"))
    fresh = import_resume_text_to_profile(_resume("2022-03", OLD, NEW, NEW, "Почта для доступа user@example.org"))
    result = compare_profiles(old, fresh)
    assert result["shared"]["examples"] == [OLD]
    assert result["duplicates"]["examples"] == [NEW]
    assert result["removed"]["examples"] == [DROPPED]
    assert "user@example.org" not in json.dumps(result)
    dates, = result["date_changes"]["examples"]
    assert dates["current"] == [{"start": "2021-02", "end": "2024-01"}]
    assert dates["proposed"] == [{"start": "2022-03", "end": ""}]
    assert old.evidence_facts[0].exact_claim == DROPPED


def test_multiple_periods_are_not_paired_by_list_position() -> None:
    data = json.loads(_resume("2021", OLD))
    data["experience"].append({**data["experience"][0], "start": "2024"})
    data["experience"].append({**data["experience"][0], "start": "2020", "position": "Аналитик"})
    first = import_resume_text_to_profile(json.dumps(data))
    data["experience"].reverse()
    second = import_resume_text_to_profile(json.dumps(data))
    assert compare_profiles(first, second)["date_changes"]["count"] == 0
    data["experience"][1]["start"] = "2025"
    third = import_resume_text_to_profile(json.dumps(data))
    diff, = compare_profiles(first, third)["date_changes"]["examples"]
    assert [d["start"] for d in diff["current"]] == ["2021", "2024"]
    assert [d["start"] for d in diff["proposed"]] == ["2021", "2025"]


def test_resume_cli_requires_matching_preview_for_replacement(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    raw = tmp_path / "source.json"
    other = tmp_path / "other.json"
    target = tmp_path / "local.json"
    raw.write_text(_resume("2020", OLD), encoding="utf-8-sig")
    other.write_text(_resume("2021", NEW), encoding="utf-8")
    args = ["import-resume", "--file", str(raw), "--out", str(target)]
    assert main([*args, "--compare-with", str(other)]) == 0
    assert json.loads(capsys.readouterr().out)["date_changes"]["count"] == 1
    assert not target.exists()
    assert main(args) == 0
    capsys.readouterr()
    original = target.read_bytes()
    raw.write_text(_resume("2021", NEW), encoding="utf-8")
    assert main(args) == 1
    assert "--preview" in capsys.readouterr().err
    assert main([*args, "--preview"]) == 0
    review = json.loads(capsys.readouterr().out)
    assert review["comparison"]["removed"]["count"] == 1
    confirm = [*args, "--confirm", review["revision"]]
    raw.write_text(_resume("2022", NEW), encoding="utf-8")
    assert main(confirm) == 1 and target.read_bytes() == original
    raw.write_text(_resume("2021", NEW), encoding="utf-8")
    target.write_bytes(original + b"\n")
    assert main(confirm) == 1 and target.read_bytes() == original + b"\n"
    target.write_bytes(original)
    assert main(confirm) == 0
    assert load_candidate_profile(target).evidence_facts[0].exact_claim == NEW
    assert main(confirm) == 1


def test_profile_write_failure_preserves_file_and_removes_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_replace(*args: object) -> None:
        raise OSError("write failure")

    target = tmp_path / "local.json"
    target.write_bytes(b"unchanged")
    proposed = import_resume_text_to_profile(_resume("2020", OLD))
    with pytest.raises(DraftChangedError):
        save_profile_json(proposed, target)
    monkeypatch.setattr("hh_agent.infrastructure.runtime_config.os.replace", fail_replace)
    with pytest.raises(OSError, match="write failure"):
        save_profile_json(proposed, target, expected_revision=file_revision(target))
    assert target.read_bytes() == b"unchanged"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("value", [{}, {"experience": "test"}, {"resume_slots": []}, {"title": "X", "salary": {"amount": "xxx"}}])
def test_invalid_resume_cannot_erase_a_profile(value: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        import_resume_text_to_profile(json.dumps(value))
