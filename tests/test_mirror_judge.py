"""Тесты MirrorHHJudge: детерминированный скор, cutoff-вето, 10 рубрик, proactive chat gaps."""

from __future__ import annotations

from datetime import UTC, datetime

from hh_agent.application.mirror_judge import MirrorHHJudge, compute_deterministic_score
from hh_agent.domain.models import (
    ApplicationPolicy,
    CriterionEvaluation,
    FitBucket,
    SalaryRange,
    Vacancy,
    VacancyRequirement,
    Verdict,
)
from hh_agent.infrastructure.loaders import load_candidate_profile


class _StubLLM:
    def __init__(self, reqs: list[VacancyRequirement], evals: dict[str, CriterionEvaluation]) -> None:
        self._reqs = reqs
        self._evals = evals

    def extract_requirements(self, vacancy: Vacancy) -> list[VacancyRequirement]:
        return self._reqs

    def evaluate_criterion(self, requirement, facts, slot, profile):
        return self._evals[requirement.criterion_id]

    def generate_cover_letter(self, *args, **kwargs) -> str:
        return ""

    def generate_chat_reply(self, *args, **kwargs) -> str:
        return ""


def _dummy_vacancy() -> Vacancy:
    return Vacancy(
        vacancy_id="vj1",
        employer_id="ej1",
        employer_name="TestCo",
        title="Python Dev",
        area="Москва",
        work_format="remote",
        professional_role="Программист, разработчик",
        key_skills=("Python", "Docker"),
        description="Python от 10 лет, Docker и Kubernetes.",
        published_at=datetime(2026, 12, 25, tzinfo=UTC),
        salary=SalaryRange(200_000, 300_000),
    )


def test_cutoff_veto_overrides_high_score() -> None:
    evals = [
        CriterionEvaluation("c1", "Python", True, False, Verdict.YES, "resume", ("f1",), "q", "ok"),
        CriterionEvaluation("c2", "Docker", True, False, Verdict.YES, "resume", ("f2",), "q", "ok"),
        CriterionEvaluation("c3", "Linux", True, False, Verdict.YES, "resume", ("f3",), "q", "ok"),
        CriterionEvaluation("c4", "Опыт от 10 лет", True, True, Verdict.NO, "resume", (), "", "no"),
    ]
    score, ratio, cutoff_failed = compute_deterministic_score(evals)
    assert score == 0.75
    assert ratio == 0.75
    assert cutoff_failed is True


def test_mirror_judge_audits_precision_classification_logic_and_cutoff() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    slot = profile.resume_slots[0]

    reqs = [
        VacancyRequirement("r_ungrounded", "Python", True, False),
        VacancyRequirement("r_weak", "Kubernetes", False, False),
        VacancyRequirement("r_compound", "Docker и Helm", True, False, is_compound=True, sub_parts=("Docker", "Helm")),
        VacancyRequirement("r_cutoff", "Опыт от 10 лет", True, True, min_years=10.0),
    ]
    evals = {
        "r_ungrounded": CriterionEvaluation(
            "r_ungrounded", "Python", True, False, Verdict.YES, "resume", ("fact_py_fastapi",), "выдуманная цитата", ""
        ),
        "r_weak": CriterionEvaluation(
            "r_weak",
            "Kubernetes",
            False,
            False,
            Verdict.YES,
            "resume",
            ("fact_k8s_partial",),
            "Разворачивал тестовые сервисы в Kubernetes",
            "",
        ),
        "r_compound": CriterionEvaluation(
            "r_compound",
            "Docker и Helm",
            True,
            False,
            Verdict.YES,
            "resume",
            ("fact_docker_linux_cicd",),
            "Настроил сборку Docker-образов",
            "",
        ),
        "r_cutoff": CriterionEvaluation(
            "r_cutoff", "Опыт от 10 лет", True, True, Verdict.NO, "resume", (), "", "мало лет"
        ),
    }

    judge = MirrorHHJudge(_StubLLM(reqs, evals), ApplicationPolicy())
    report = judge.evaluate(_dummy_vacancy(), slot, profile)

    assert report.cutoff_failed is True
    assert report.bucket == FitBucket.SKIP
    by_id = {e.criterion_id: e for e in report.evaluations}
    assert by_id["r_ungrounded"].verdict == Verdict.NO
    assert "PRECISION_UNGROUNDED_QUOTE" in by_id["r_ungrounded"].rubric_flags
    assert by_id["r_compound"].verdict == Verdict.PARTIALLY
    assert "LOGIC_PARTIAL_COMPOUND" in by_id["r_compound"].rubric_flags
    assert "CUTOFF_VETO" in by_id["r_cutoff"].rubric_flags
    assert any(g["criterion_id"] == "r_compound" for g in report.proactive_chat_gaps)
