"""Собирает материалы из локального хранилища без записи ответов или сетевых запросов."""

from __future__ import annotations

from time import perf_counter_ns

from hh_agent.application.employer_osint import EmployerOSINTEngine
from hh_agent.application.interview_prep import InterviewPrepEngine, InterviewPrepPack
from hh_agent.application.radar_tools import VacancyRedFlagDetector
from hh_agent.domain.models import CandidateProfile

from .storage_sqlite import SQLiteStateRepository


def saved_interview(repo: SQLiteStateRepository, profile: CandidateProfile, vacancy_id: str,
                    interview_role: str, *, trace: list[dict[str, object]] | None = None) -> InterviewPrepPack:
    started = perf_counter_ns()

    def step(name: str, count: int) -> None:
        nonlocal started
        now = perf_counter_ns()
        if trace is not None:
            trace.append({"step": name, "count": count, "ms": round((now - started) / 1_000_000, 2)})
        started = now

    vacancy = repo.get_vacancy(vacancy_id)
    if vacancy is None:
        raise KeyError(vacancy_id)
    record = repo.get_application(vacancy_id)
    slot = next((s for s in profile.resume_slots if record and s.resume_id == record.resume_id), None)
    history = repo.recent_stages(vacancy_id)
    step("Этапы отклика", len(history))
    dossier = None
    if vacancy.employer_id and vacancy.employer_name not in {"", "Не указан"}:
        dossier = EmployerOSINTEngine().analyze(vacancy, repo.list_vacancies(limit=200, employer_id=vacancy.employer_id))
    step("Другие вакансии работодателя", len(dossier.sibling_titles) if dossier else 0)
    pack = InterviewPrepEngine().build_prep_pack(
        vacancy, profile, slot=slot, interview_role=interview_role, history=history,
        osint_dossier=dossier, red_flag_report=VacancyRedFlagDetector().analyze(vacancy),
    )
    step("Подготовлено вопросов по профилю и роли", len(pack.mock_questions))
    return pack
