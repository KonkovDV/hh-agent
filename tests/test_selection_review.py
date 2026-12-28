"""Парные учебные сценарии. Подробности и исходные оценки в docs/quality-cases.md."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from hh_agent.application.local_heuristics import LocalHeuristicLLMProvider
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.qualifications import merged_months
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter
from hh_agent.domain.models import ApplicationPolicy, ApplicationState, Verdict, utc_now
from hh_agent.infrastructure.loaders import load_policy
from hh_agent.infrastructure.runtime_config import import_resume_text_to_profile
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.cli import _build_pipeline, main
from hh_agent.interfaces.web_dashboard import _build_jd_vacancy

DATA = json.loads(Path(__file__).with_name("selection_cases.json").read_text(encoding="utf-8"))


def vacancy(text: str, title: str = "Python-разработчик"):
    return _build_jd_vacancy({
        "title": title, "description": text, "work_format": "remote", "area": "Москва",
        "employer_name": "Учебная компания", "salary_from": 250000, "salary_to": 350000,
    })


def local_pipeline(repo, tmp_path):
    return _build_pipeline(load_policy("config/config.example.toml"), repo, tmp_path, llm_mode="heuristic")[0]


@pytest.mark.parametrize("case", DATA["cases"], ids=lambda c: c["id"])
def test_selection_contract(case, tmp_path):
    resume = DATA["profiles"][case["profile"]]
    profile = import_resume_text_to_profile(resume)
    vac = vacancy(case["description"], resume.splitlines()[0])
    with SQLiteStateRepository(":memory:") as repo:
        pipe = local_pipeline(repo, tmp_path)
        result = pipe.process_vacancy(vac, profile)
        assert result.reason == case["expected"]
        if case["expected"] == "STRONG_FIT":
            assert result.state is ApplicationState.AWAITING_APPROVAL
            assert result.judge_score == (0.8 if case["id"] in {"skill_desirable", "skill_plus", "degree_desirable"} else 1)
        else:
            assert result.state is ApplicationState.PAUSED_HUMAN_ACTION
            assert result.judge_score is None and result.artifact_path is None
            assert len(repo.list_manual_queue()) == 1
            assert repo.get_application(vac.vacancy_id).cover_letter is None
            if case["expected"] == "NO_CRITERIA":
                ats = ZeroFabricationResumeAdapter().adapt(vac, profile).ats_score
                assert ats.keyword_coverage_10 is None and ats.total_score_10 is None
        assert pipe.process_vacancy(vac, profile).reason == "SKIPPED_DUPLICATE"
        assert repo.verify_state_event_consistency()[0]


def test_version_history_tracks_changes_without_private_text(tmp_path, capsys):
    db = tmp_path / "history.db"
    now = utc_now()
    profile = import_resume_text_to_profile(DATA["profiles"]["base"])
    vac = vacancy("Python и PostgreSQL. Высшее образование обязательно.")
    vid = vac.vacancy_id
    with SQLiteStateRepository(db) as repo:
        pipe = local_pipeline(repo, tmp_path)
        pipe.process_vacancy(vac, profile, now=now)
        pipe.process_vacancy(replace(vac, published_at=now + timedelta(days=1)), profile)
        updated = import_resume_text_to_profile(DATA["profiles"]["base"] + "\nВысшее образование")
        pipe.recheck(vid, updated)
        private = "example@example.org"
        changed = replace(vac, salary=None, description=private)
        for item in (changed, changed, vac, vac):
            pipe.process_vacancy(item, updated)
        history = repo.vacancy_history(vid)
        assert [v["version"] for v in history["versions"]] == [3, 2, 1]
        assert [v["fields"] for v in history["versions"]] == [["description", "salary"]] * 2 + [[]]
        assert [a["score"] for a in history["assessments"]] == [1.0, None]
        assert history["assessments"][1]["uncertain"] == 1
        assert repo.get_application(vid).pause_reason == "VACANCY_CHANGED"
        assert repo.get_vacancy(vid) == vac
        assert private not in json.dumps(history) and private not in str(repo.list_events(vid))
        assert repo.verify_audit_chain()[0] and repo.verify_state_event_consistency()[0]
    capsys.readouterr()
    assert main(["history", "--db", str(db), "--vacancy-id", vid]) == 0
    assert json.loads(capsys.readouterr().out) == history
    with SQLiteStateRepository(db) as repo:
        repo.purge_expired_data(now=now + timedelta(days=90))
        assert not repo.vacancy_history(vid)["versions"]
        assert repo.get_vacancy(vid) is None and not repo.list_vacancies()
        assert repo.verify_audit_chain()[0]


def test_version_history_rolls_back_with_failed_pause(tmp_path, monkeypatch):
    profile = import_resume_text_to_profile(DATA["profiles"]["base"])
    vac = vacancy("Нужны Python и PostgreSQL.")
    with SQLiteStateRepository(":memory:") as repo:
        pipe = local_pipeline(repo, tmp_path)
        pipe.process_vacancy(vac, profile)
        before = repo.vacancy_history(vac.vacancy_id)

        def reject(*args, **kwargs):
            raise RuntimeError("test failed commit")

        monkeypatch.setattr(repo, "commit_transition_atomic", reject)
        with pytest.raises(RuntimeError, match="test failed commit"):
            pipe.process_vacancy(replace(vac, archived=True), profile)
        assert before == repo.vacancy_history(vac.vacancy_id)
        assert repo.get_application(vac.vacancy_id).state is ApplicationState.AWAITING_APPROVAL


@pytest.mark.parametrize(("claim", "verdict"), [
    ("Шесть лет работал с Python и один год руководил командой.", Verdict.UNKNOWN),
    ("Шесть лет разрабатывал на Python и руководил командой.", Verdict.UNKNOWN),
    ("Четыре года не руководил командой.", Verdict.UNKNOWN),
    ("Руководила командой разработки в течение трёх лет.", Verdict.YES),
    ("Руководила командой разработки в течение 36 месяцев.", Verdict.YES),
])
def test_leadership_duration_must_refer_to_the_role(claim, verdict):
    profile = import_resume_text_to_profile("Python-разработчик\nОпыт работы 6 лет\n- " + claim)
    report = MirrorHHJudge(LocalHeuristicLLMProvider(), ApplicationPolicy()).evaluate(
        vacancy("Опыт руководства командой от 3 лет."), profile.resume_slots[0], profile,
    )
    assert report.evaluations[0].verdict is verdict


@pytest.mark.parametrize(("statement", "expected"), [
    ("Высшего образования нет.", Verdict.NO),
    ("Нет высшего образования.", Verdict.NO),
    ("Неоконченное высшее образование.", Verdict.UNKNOWN),
    ("Имею высшее образование.", Verdict.YES),
])
def test_explicit_education(statement, expected):
    p = import_resume_text_to_profile(DATA["profiles"]["base"] + "\n" + statement)
    report = MirrorHHJudge(LocalHeuristicLLMProvider(), ApplicationPolicy()).evaluate(
        vacancy("Python. Высшее образование обязательно."), p.resume_slots[0], p,
    )
    assert next(e for e in report.evaluations if e.criterion_id == "req_edu").verdict is expected
    assert report.cutoff_failed == (expected is Verdict.NO)


def test_requirement_boundaries_and_metadata():
    llm = LocalHeuristicLLMProvider()
    reqs = llm.extract_requirements(vacancy("Желательно: Kubernetes. Обязательно: Python. Java не требуется."))
    assert {s: r.is_mandatory for r in reqs for s in r.required_skills} == {"python": True, "kubernetes": False}
    assert not llm.extract_requirements(vacancy("Высшее образование не требуется.", "Бухгалтер"))
    assert not llm.extract_requirements(vacancy("Компания на рынке от 10 лет.", "Бухгалтер"))


@pytest.mark.parametrize("months", [35, 36, 37])
def test_calendar_months_overlap_and_personal_role(months):
    begin = date(2021, 1, 1)
    end = date(2021 + months // 12, 1 + months % 12, 1)
    assert merged_months([(begin, end), (date(2022, 1, 1), end)] * 2) == months
    p = import_resume_text_to_profile("Разработчик\nОпыт работы 6 лет\n- Руководил командой разработчиков на Python.")
    first = replace(p.experience_variants[0], role_title="Руководитель команды",
                    start_date=begin.isoformat(), end_date=end.isoformat())
    second = replace(first, variant_id="parallel", start_date="2022-01")
    slot = replace(p.resume_slots[0], experience_variant_ids=(first.variant_id, second.variant_id))
    p = replace(p, experience_variants=(first, second), resume_slots=(slot,),
                evidence_facts=(*p.evidence_facts, replace(p.evidence_facts[0], fact_id="other", experience_variant_id="parallel")))
    report = MirrorHHJudge(LocalHeuristicLLMProvider(), ApplicationPolicy()).evaluate(
        vacancy("Опыт руководства командой от 3 лет."), slot, p,
    )
    assert (report.evaluations[0].verdict is Verdict.YES) == (months >= 36)


def test_recheck_rollback_fresh_profile_and_changed_vacancy(tmp_path, monkeypatch):
    vac = vacancy("Python и PostgreSQL. Высшее образование обязательно.")
    original = import_resume_text_to_profile(DATA["profiles"]["base"])
    updated = import_resume_text_to_profile(DATA["profiles"]["base"] + "\nВысшее образование")
    with SQLiteStateRepository(":memory:") as repo:
        pipe = local_pipeline(repo, tmp_path)
        vid = vac.vacancy_id
        pipe.process_vacancy(vac, original)
        before = repo.list_events(vid)
        with monkeypatch.context() as patch:
            def fail(*args, **kwargs):
                raise RuntimeError("test rollback")
            patch.setattr(pipe.judge, "evaluate", fail)
            with pytest.raises(RuntimeError, match="test rollback"):
                pipe.recheck(vid, updated)
        assert repo.list_events(vid) == before and len(repo.list_manual_queue()) == 1
        assert pipe.recheck(vid, updated).state is ApplicationState.AWAITING_APPROVAL
        assert not repo.list_manual_queue()
        changed = pipe.process_vacancy(replace(vac, has_test=True), updated)
        assert changed.reason == "VACANCY_CHANGED" and changed.state is ApplicationState.PAUSED_HUMAN_ACTION
        assert repo.get_vacancy(vid) == vac
        with pytest.raises(ValueError):
            pipe.recheck(vid, updated)
        assert repo.verify_state_event_consistency()[0]


def test_no_automatic_bypass_on_manual_review(tmp_path):
    p = import_resume_text_to_profile(DATA["profiles"]["sales"])
    vac = vacancy("Провести переговоры с клиентом", "Менеджер по продажам")
    with SQLiteStateRepository(":memory:") as repo:
        pipe = local_pipeline(repo, tmp_path)
        assert pipe.process_vacancy(vac, p).reason == "NO_CRITERIA"
        with pytest.raises(ValueError):
            pipe.recheck(vac.vacancy_id, p, requirement="выдуманный навык")
        with pytest.raises(ValueError):
            pipe.recheck(vac.vacancy_id, p, requirement="говор")
        assert pipe.recheck(vac.vacancy_id, p, requirement="переговоры").state is ApplicationState.AWAITING_APPROVAL
        saved = repo.get_vacancy(vac.vacancy_id)
        assert saved.key_skills == vac.key_skills and saved.reviewed_requirement == "переговоры"
        again = pipe.process_vacancy(vac, p)
        assert again.reason == "SKIPPED_DUPLICATE" and again.state is ApplicationState.AWAITING_APPROVAL
        assert pipe.process_vacancy(replace(vac, has_test=True), p).reason == "VACANCY_CHANGED"
        assert repo.verify_state_event_consistency()[0]


def test_updated_restrictions_block_a_pending_recheck(tmp_path):
    vac = vacancy("Python и PostgreSQL. Высшее образование обязательно.")
    profile = import_resume_text_to_profile(DATA["profiles"]["base"])
    with SQLiteStateRepository(":memory:") as repo:
        pipe = local_pipeline(repo, tmp_path)
        assert pipe.process_vacancy(vac, profile).reason == "QUALIFICATION_UNKNOWN"
        changed = pipe.process_vacancy(replace(vac, response_url="https://example.org"), profile)
        assert changed.reason == "VACANCY_CHANGED"
        assert repo.get_application(vac.vacancy_id).pause_reason == changed.reason
        assert len(repo.list_manual_queue()) == 1
        with pytest.raises(ValueError):
            pipe.recheck(vac.vacancy_id, profile)
        assert repo.verify_state_event_consistency()[0]
