"""InterviewPrepEngine: карта тем, STAR-банк, мок-интервью с рубрикой и бриф по ЗП («Предсобес» + «К Собесу!»).

Принципиально НЕ реализует live-подсказки во время реального собеседования:
подготовка выполняется строго заранее и опирается на реальные `EvidenceFact`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    EmployerOSINTDossier,
    JudgeReport,
    ResumeSlot,
    Vacancy,
    Verdict,
)
from hh_agent.domain.ports import LLMProviderPort

from .mirror_judge import STRONG_VERB_RE, WEAK_VERB_RE, MirrorHHJudge
from .radar_tools import VacancyRedFlagReport
from .scoring import KNOWN_TECH_TERMS, ResumeSlotSelector, canonicalize_skill_phrase, tokenize_tech

_METRIC_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:%|мс|ms|сек|s|ч|дн|раз|x|х|млн|тыс)?\b", re.IGNORECASE)
_STAR_RESULT_RE = re.compile(r"(результат|итог|сниз\w*|ускор\w*|увелич\w*|сократ\w*|сэконом\w*|запуст\w*|в\s+прод\w*)", re.IGNORECASE)


@dataclass(frozen=True)
class TopicMapItem:
    topic: str
    priority: str  # "HIGH" | "MEDIUM" | "LOW"
    candidate_status: str  # "STRONG" | "PARTIAL_RISK" | "GAP"
    evidence_fact_ids: tuple[str, ...]
    study_focus: str


@dataclass(frozen=True)
class StarStory:
    fact_id: str
    company: str
    role_title: str
    skill_tags: tuple[str, ...]
    situation: str
    task: str
    action: str
    result: str
    verification_level: str


@dataclass(frozen=True)
class MockInterviewQuestion:
    question_id: str
    category: str  # "technical" | "behavioral_star" | "gap_probe" | "system_design"
    topic: str
    question: str
    evaluation_rubric: tuple[str, ...]
    anchor_fact_ids: tuple[str, ...]


@dataclass(frozen=True)
class SalaryNegotiationBrief:
    vacancy_net_range: tuple[int | None, int | None]
    candidate_target_rub: int | None
    recommended_anchor_rub: int | None
    walkaway_floor_rub: int | None
    talking_points: tuple[str, ...]


@dataclass(frozen=True)
class InterviewPrepPack:
    vacancy_id: str
    vacancy_title: str
    employer_name: str
    topic_map: list[TopicMapItem]
    star_stories: list[StarStory]
    mock_questions: list[MockInterviewQuestion]
    five_minute_traps: list[str]
    salary_brief: SalaryNegotiationBrief
    questions_for_employer: list[str]


class InterviewPrepEngine:
    """Формирует пакет подготовки к интервью и оценивает тренировочные ответы кандидата."""

    def __init__(self, llm: LLMProviderPort | None = None) -> None:
        self._llm = llm
        self._selector = ResumeSlotSelector()

    def build_prep_pack(
        self,
        vacancy: Vacancy,
        profile: CandidateProfile,
        *,
        judge_report: JudgeReport | None = None,
        osint_dossier: EmployerOSINTDossier | None = None,
        red_flag_report: VacancyRedFlagReport | None = None,
        slot: ResumeSlot | None = None,
    ) -> InterviewPrepPack:
        chosen_slot = slot if slot is not None else self._selector.select(vacancy, profile).selected_slot
        if judge_report is None:
            llm = self._llm
            if llm is None:
                from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
                llm = LocalHeuristicLLMProvider()
            judge_report = MirrorHHJudge(llm, ApplicationPolicy()).evaluate(vacancy, chosen_slot, profile)

        # 1. Карта тем (Topic Map) и «ловушки первых 5 минут»
        topic_map: list[TopicMapItem] = []
        five_minute_traps: list[str] = []
        mock_questions: list[MockInterviewQuestion] = []

        for ev in judge_report.evaluations:
            if ev.verdict is Verdict.YES:
                status = "STRONG"
                focus = "Подготовить короткий пример с цифрами и личной ролью."
            elif ev.verdict is Verdict.PARTIALLY:
                status = "PARTIAL_RISK"
                focus = "Честно обозначить границы опыта и связать с ближайшим смежным кейсом."
                five_minute_traps.append(
                    f"PARTIAL_RISK [{ev.criterion_text}]: не преувеличивайте глубину — опирайтесь на реальные факты {', '.join(ev.cited_fact_ids) or 'профиля'}."
                )
            else:
                status = "GAP"
                focus = "Повторить базовую теорию и прямо ответить об отсутствии коммерческого опыта, показав план быстрого входа."
                if ev.is_mandatory:
                    five_minute_traps.append(
                        f"MANDATORY_GAP [{ev.criterion_text}]: высокий риск отсева в первые 5 минут — подготовьте честный мост из смежной практики."
                    )
            priority = "HIGH" if (ev.is_mandatory or ev.is_cutoff) else ("MEDIUM" if status != "STRONG" else "LOW")
            topic_map.append(
                TopicMapItem(
                    topic=ev.criterion_text,
                    priority=priority,
                    candidate_status=status,
                    evidence_fact_ids=ev.cited_fact_ids,
                    study_focus=focus,
                )
            )

            # Генерируем вопросы с рубрикой оценки
            if status in {"PARTIAL_RISK", "GAP"} and len(mock_questions) < 6:
                mock_questions.append(
                    MockInterviewQuestion(
                        question_id=f"q_gap_{len(mock_questions) + 1}",
                        category="gap_probe",
                        topic=ev.criterion_text,
                        question=f"Расскажите честно, какой у вас практический опыт с «{ev.criterion_text}» и где граница ваших знаний?",
                        evaluation_rubric=(
                            "Честно указана граница опыта (без выдумывания)",
                            "Приведён реальный смежный кейс из профиля",
                            "Обозначен конкретный шаг/срок закрытия пробела",
                        ),
                        anchor_fact_ids=ev.cited_fact_ids,
                    )
                )
            elif status == "STRONG" and len(mock_questions) < 8:
                mock_questions.append(
                    MockInterviewQuestion(
                        question_id=f"q_tech_{len(mock_questions) + 1}",
                        category="technical",
                        topic=ev.criterion_text,
                        question=f"Какие архитектурные решения и компромиссы вы принимали, работая с «{ev.criterion_text}»?",
                        evaluation_rubric=(
                            "Назван конкретный технический контекст и ограничение",
                            "Объяснён выбор решения и измеримый эффект",
                            "Показана личная зона ответственности",
                        ),
                        anchor_fact_ids=ev.cited_fact_ids,
                    )
                )

        # 2. STAR-истории строго из EvidenceFact кандидата
        variants = {v.variant_id: v for v in profile.experience_variants}
        star_stories: list[StarStory] = []
        for fact in profile.facts_for_slot(chosen_slot):
            if fact.category in {"education", "conditions"}:
                continue
            exp_var = variants.get(fact.experience_variant_id)
            company = exp_var.company if exp_var else "Собственный проект"
            role = exp_var.role_title if exp_var else chosen_slot.title
            star_stories.append(
                StarStory(
                    fact_id=fact.fact_id,
                    company=company,
                    role_title=role,
                    skill_tags=fact.skills,
                    situation=f"Контекст роли {role} в {company} (категория: {fact.category}).",
                    task=f"Требовалось решить практическую задачу по стеку: {', '.join(fact.skills) or fact.category}.",
                    action=fact.personal_role or fact.exact_claim,
                    result=fact.exact_claim,
                    verification_level=fact.verification_status.value,
                )
            )
            if len(mock_questions) < 10:
                mock_questions.append(
                    MockInterviewQuestion(
                        question_id=f"q_star_{len(mock_questions) + 1}",
                        category="behavioral_star",
                        topic=", ".join(fact.skills[:3]) or fact.category,
                        question=f"Расскажите по STAR о кейсе в {company}, где вы применили {', '.join(fact.skills[:2]) or fact.category}.",
                        evaluation_rubric=(
                            "Чётко обозначены контекст (S/T) и личное действие (A)",
                            "Есть измеримый результат (R) с цифрой или артефактом",
                            "Использованы сильные глаголы личного вклада",
                        ),
                        anchor_fact_ids=(fact.fact_id,),
                    )
                )

        # 3. Бриф по зарплатным переговорам (с учётом прогрессивного НДФЛ net)
        net_from = vacancy.salary.net_from() if vacancy.salary else None
        net_to = vacancy.salary.net_to() if vacancy.salary else None
        target_rub = chosen_slot.desired_salary_rub
        anchor_rub: int | None = None
        floor_rub: int | None = target_rub
        talking_points: list[str] = []
        if target_rub is not None and net_to is not None:
            anchor_rub = min(net_to, max(target_rub, int(round(net_to * 0.92, -3))))
            floor_rub = target_rub
            talking_points.append(
                f"Вилка вакансии net: {net_from or '?'}–{net_to} ₽; целевой ориентир: {target_rub} ₽; рекомендуемый якорь: {anchor_rub} ₽."
            )
        elif target_rub is not None:
            anchor_rub = int(round(target_rub * 1.12, -3))
            talking_points.append(
                f"Вилка не указана — называйте якорь {anchor_rub} ₽ net с готовностью обсудить грейд, премии и ДМС."
            )
        if vacancy.salary and vacancy.salary.gross:
            talking_points.append("Уточните расчёт net с учётом 5-ступенчатой прогрессивной шкалы НДФЛ (13–22%).")

        salary_brief = SalaryNegotiationBrief(
            vacancy_net_range=(net_from, net_to),
            candidate_target_rub=target_rub,
            recommended_anchor_rub=anchor_rub,
            walkaway_floor_rub=floor_rub,
            talking_points=tuple(talking_points),
        )

        # 4. Вопросы работодателю (OSINT + Red-Flag)
        questions_for_emp: list[str] = []
        if osint_dossier is not None:
            if osint_dossier.inferred_infra_stack:
                questions_for_emp.append(
                    f"В соседних вакансиях команды упоминаются {', '.join(osint_dossier.inferred_infra_stack[:4])} — используются ли они в этой роли?"
                )
            for constr in osint_dossier.hidden_constraints[:3]:
                questions_for_emp.append(f"Подтвердите, пожалуйста, актуальность условия: «{constr}».")
        if red_flag_report is not None:
            for rf in red_flag_report.findings:
                questions_for_emp.append(rf.question_to_ask)
        if not questions_for_emp:
            questions_for_emp.extend(
                [
                    "Какие 2–3 измеримых результата ожидаются от специалиста по итогам испытательного срока?",
                    "Как устроен процесс код-ревью, тестирования и релизов в команде?",
                ]
            )

        return InterviewPrepPack(
            vacancy_id=vacancy.vacancy_id,
            vacancy_title=vacancy.title,
            employer_name=vacancy.employer_name,
            topic_map=topic_map,
            star_stories=star_stories,
            mock_questions=mock_questions,
            five_minute_traps=five_minute_traps,
            salary_brief=salary_brief,
            questions_for_employer=questions_for_emp,
        )

    def evaluate_mock_answer(
        self,
        question: MockInterviewQuestion,
        answer_text: str,
        profile: CandidateProfile,
    ) -> dict[str, Any]:
        """Оценивает тренировочный ответ кандидата (0..10) без выдумывания шпаргалок."""
        text = answer_text.strip()
        if not text:
            return {
                "score_10": 0.0,
                "strengths": [],
                "gaps": ["Ответ пустой."],
                "ungrounded_skills": [],
            }

        cand_known_tokens: set[str] = set()
        for sk in profile.all_known_skills():
            cand_known_tokens.update(canonicalize_skill_phrase(sk))
        for f in profile.evidence_facts:
            cand_known_tokens.update(tokenize_tech(f.exact_claim))

        ans_tokens = set(tokenize_tech(text))
        ans_tech = ans_tokens & KNOWN_TECH_TERMS
        ungrounded = sorted(ans_tech - cand_known_tokens)

        topic_tokens = set(tokenize_tech(question.topic))
        topic_hit = bool(topic_tokens & ans_tokens) if topic_tokens else True
        has_strong_verb = bool(STRONG_VERB_RE.search(text))
        has_weak_only = bool(WEAK_VERB_RE.search(text)) and not has_strong_verb
        has_metric = bool(_METRIC_RE.search(text))
        has_result = bool(_STAR_RESULT_RE.search(text))
        word_count = len(text.split())

        score = 2.0
        strengths: list[str] = []
        gaps: list[str] = []

        if topic_hit:
            score += 2.0
            strengths.append("Ответ сфокусирован на теме вопроса.")
        else:
            gaps.append(f"Слабая привязка к теме «{question.topic}».")

        if has_strong_verb:
            score += 2.0
            strengths.append("Использованы глаголы личного действия.")
        elif has_weak_only:
            score -= 1.0
            gaps.append("Замените «участвовал/помогал» на конкретный личный глагол («спроектировал», «реализовал»).")
        else:
            gaps.append("Добавьте явный глагол личного вклада (часть A в STAR).")

        if has_metric:
            score += 2.0
            strengths.append("Приведены измеримые цифры/метрики.")
        else:
            gaps.append("Добавьте количественный ориентир (время, %, число сервисов, нагрузка).")

        if has_result:
            score += 1.5
            strengths.append("Описан результат или эффект (часть R в STAR).")
        else:
            gaps.append("Явно сформулируйте итог для команды или продукта.")

        if 20 <= word_count <= 220:
            score += 0.5
        elif word_count < 20:
            gaps.append("Слишком кратко — раскройте контекст и ваш шаг.")
        else:
            gaps.append("Ответ затянут (> 220 слов) — сократите до лаконичного STAR-формата.")

        if ungrounded:
            score -= 2.0
            gaps.append(f"Упомянуты навыки вне вашего профиля: {', '.join(ungrounded)} — проверьте честность тезиса.")

        return {
            "score_10": round(max(0.0, min(10.0, score)), 2),
            "strengths": strengths,
            "gaps": gaps,
            "ungrounded_skills": ungrounded,
        }
