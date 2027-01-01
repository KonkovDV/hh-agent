"""InterviewPrepEngine: карта тем, STAR-банк, мок-интервью с рубрикой и бриф по ЗП («Предсобес» + «К Собесу!»).

Принципиально НЕ реализует live-подсказки во время реального собеседования:
подготовка выполняется строго заранее и опирается на реальные `EvidenceFact`.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Final

from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationState,
    CandidateProfile,
    EmployerOSINTDossier,
    JudgeReport,
    ResumeSlot,
    Vacancy,
    Verdict,
    utc_now,
)
from hh_agent.domain.ports import LLMProviderPort
from hh_agent.safety.jcs_merkle import canonicalize_jcs, leaf_hash, merkle_root

from .interview_brief import ENGINEERING_CASES, InterviewBrief, build_brief, role_focus
from .local_heuristics import LocalHeuristicLLMProvider
from .mirror_judge import STRONG_VERB_RE, MirrorHHJudge
from .nlp_guard import extract_positive_tech_terms
from .radar_tools import VacancyRedFlagReport
from .scoring import PARSER_SYNONYM_MAP, PARSER_TECH_TERMS, ResumeSlotSelector, tokenize_tech

_METRIC_RE = re.compile(
    r"(?<![\w.,])\d{1,15}(?:[.,]\d{1,8})?[ \t\u00a0\u202f]{0,8}"
    r"(?:%|мс|ms|сек(?:унд(?:ы|у|а)?)?|ч|дн(?:я|ей)|раза?|x|х|млн|тыс|rps)(?!\w)", re.I,
)
_ACTION = re.compile(r"\b(?:выбрал[а]?|сравнил[а]?|проверил[а]?|измерил[а]?|решил[а]?|отказал[а]?сь)\b", re.I)
_TRADEOFF = re.compile(
    r"\b(?:но|зато|ценой|взамен|пришлось|ограничение)\b.{0,80}"
    r"(?:дороже|медленнее|дольше|сложнее|риск|памят|нагруз|сниз|отказ|увелич|затрат)", re.I,
)
_CHECK = re.compile(
    r"\b(?:сравнил[а]?|проверил[а]?|измерил[а]?|замерил[а]?|протестировал[а]?)\b.{0,90}"
    r"(?:план|тест|метрик|лог[аи]|время|график|запрос|стенд|замер|мониторинг|выборк|explain|профил)", re.I,
)
_STAR_RESULT_RE = re.compile(r"(результат|итог|сниз\w*|ускор\w*|увелич\w*|сократ\w*|сэконом\w*|запуст\w*|в\s+прод\w*)", re.IGNORECASE)


@dataclass(frozen=True)
class TopicMapItem:
    topic: str
    priority: str  # "HIGH" | "MEDIUM" | "LOW"
    candidate_status: str  # STRONG, PARTIAL_RISK, GAP, UNKNOWN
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
    resume_id: str
    vacancy_title: str
    employer_name: str
    topic_map: list[TopicMapItem]
    star_stories: list[StarStory]
    mock_questions: list[MockInterviewQuestion]
    five_minute_traps: list[str]
    salary_brief: SalaryNegotiationBrief
    questions_for_employer: list[str]
    brief: InterviewBrief
    revision: str


class InterviewPrepEngine:
    """Формирует пакет подготовки к интервью и оценивает тренировочные ответы кандидата."""

    def __init__(self, llm: LLMProviderPort | None = None) -> None:
        self._llm = llm if llm is not None else LocalHeuristicLLMProvider()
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
        interview_role: str = "technical",
        history: tuple[ApplicationState, ...] = (),
    ) -> InterviewPrepPack:
        goal, opener, objection = role_focus(interview_role)
        chosen_slot = slot if slot is not None else self._selector.select(vacancy, profile).selected_slot
        if judge_report is None:
            judge_report = MirrorHHJudge(self._llm, ApplicationPolicy()).evaluate(vacancy, chosen_slot, profile)

        if judge_report.resume_id != chosen_slot.resume_id:
            raise ValueError("Разбор не относится к выбранному резюме.")
        # 1. Карта тем (Topic Map) и «ловушки первых 5 минут»
        topic_map: list[TopicMapItem] = []
        five_minute_traps: list[str] = []
        mock_questions: list[MockInterviewQuestion] = [
            MockInterviewQuestion(
                f"opening_{interview_role}", "opening", goal, opener,
                ("Задача или цель", "Личное решение", "Результат", objection), (),
            )
        ]

        for ev in judge_report.evaluations:
            if ev.verdict is Verdict.YES:
                status = "STRONG"
                focus = "Подготовить пример личного решения и способ проверки результата."
            elif ev.verdict is Verdict.UNKNOWN:
                status = "UNKNOWN"
                focus = ev.reasoning
                five_minute_traps.append(focus)
            elif ev.verdict is Verdict.PARTIALLY:
                status = "PARTIAL_RISK"
                focus = "Честно обозначить границы опыта и связать с ближайшим смежным кейсом."
                five_minute_traps.append(
                    f"PARTIAL_RISK [{ev.criterion_text}]: не преувеличивайте глубину — опирайтесь на реальные факты {', '.join(ev.cited_fact_ids) or 'профиля'}."
                )
            else:
                status = "GAP"
                focus = "Подберите пример, если он есть. Уточните, чего вы пока не делали."
                if ev.is_mandatory:
                    five_minute_traps.append(
                        f"В резюме не нашлось подтверждения для «{ev.criterion_text}». Уточните свою роль."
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
            if status in {"PARTIAL_RISK", "GAP", "UNKNOWN"} and len(mock_questions) < 6:
                mock_questions.append(
                    MockInterviewQuestion(
                        question_id=f"q_gap_{len(mock_questions) + 1}",
                        category="gap_probe",
                        topic=ev.criterion_text,
                        question=focus if status == "UNKNOWN" else (
                            f"Какие задачи по теме «{ev.criterion_text}» вы решали самостоятельно, а какие пока нет?"
                        ),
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
                        category={"hr": "experience", "manager": "management"}.get(interview_role, "technical"),
                        topic=ev.criterion_text,
                        question={
                            "technical": f"Какие решения и компромиссы вы принимали, работая с «{ev.criterion_text}»?",
                            "ai": f"Как вы проверяли результат работы с «{ev.criterion_text}» и что делали при сбое?",
                            "hr": f"Как вы применяли «{ev.criterion_text}» и что это дало заказчику?",
                            "manager": f"Что в задаче «{ev.criterion_text}» зависело лично от вас и что сделала команда?",
                        }[interview_role],
                        evaluation_rubric=(
                            "Назван конкретный технический контекст и ограничение",
                            "Объяснён выбор решения и измеримый эффект",
                            "Показана личная зона ответственности",
                        ),
                        anchor_fact_ids=ev.cited_fact_ids,
                    )
                )

        if interview_role == "ai":
            exercises = [
                MockInterviewQuestion(f"case_{code}", "engineering_case", topic, task, tuple(rubric), ())
                for code, topic, task, *rubric in ENGINEERING_CASES
            ]
            mock_questions = exercises + mock_questions[:3]

        # 2. STAR-истории строго из EvidenceFact кандидата
        variants = {v.variant_id: v for v in profile.experience_variants}
        star_stories: list[StarStory] = []
        for fact in profile.facts_for_slot(chosen_slot):
            if fact.category in {"education", "conditions"}:
                continue
            exp_var = variants.get(fact.experience_variant_id)
            company = exp_var.company if exp_var else ""
            role = (exp_var.role_title if exp_var else "") or chosen_slot.title
            star_stories.append(
                StarStory(
                    fact_id=fact.fact_id,
                    company=company,
                    role_title=role,
                    skill_tags=fact.skills,
                    situation=" · ".join(filter(None, (role, company))),
                    task="Какую задачу нужно было решить?",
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
                        topic=", ".join(fact.skills[:3]) or role,
                        question=f"Разберите пример по теме «{', '.join(fact.skills[:2]) or role}». "
                                 "Какой была ситуация, что поручили вам, что вы сделали и что изменилось?",
                        evaluation_rubric=(
                            "Чётко обозначены контекст (S/T) и личное действие (A)",
                            "Результат можно проверить по наблюдению или артефакту",
                            "Использованы сильные глаголы личного вклада",
                        ),
                        anchor_fact_ids=(fact.fact_id,),
                    )
                )

        # 3. Бриф по зарплатным переговорам (с учётом прогрессивного НДФЛ net)
        rub = vacancy.salary if vacancy.salary and vacancy.salary.currency.upper() in {"RUR", "RUB"} else None
        net_from = rub.net_from() if rub else None
        net_to = rub.net_to() if rub else None
        target_rub = chosen_slot.desired_salary_rub
        anchor_rub: int | None = None
        floor_rub: int | None = target_rub
        talking_points: list[str] = []
        if target_rub is not None and net_to is not None and net_to < target_rub:
            talking_points.append("Верхняя граница ниже вашей цели. Уточните, возможен ли пересмотр диапазона.")
        elif target_rub is not None and net_to is not None:
            anchor_rub = min(net_to, max(target_rub, int(round(net_to * 0.92, -3))))
            floor_rub = target_rub
            talking_points.append(
                f"Вилка вакансии net: {net_from or '?'}–{net_to} ₽; целевой ориентир: {target_rub} ₽; рекомендуемый якорь: {anchor_rub} ₽."
            )
        elif vacancy.salary and not rub:
            talking_points.append("Уточните валюту и условия расчёта. Сравнение с рублёвой целью недоступно.")
        elif target_rub is not None:
            talking_points.append("Верхняя граница не указана. Уточните диапазон и состав вознаграждения.")
        if rub and rub.gross:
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

        brief = build_brief(vacancy, judge_report, interview_role, history, osint_dossier, questions_for_emp)
        revision = hashlib.sha256(json.dumps(
            [vacancy.vacancy_id, chosen_slot.resume_id, interview_role, [asdict(q) for q in mock_questions],
             [(f.fact_id, f.exact_claim, f.personal_role) for f in profile.facts_for_slot(chosen_slot)]],
            ensure_ascii=False, sort_keys=True,
        ).encode()).hexdigest()
        return InterviewPrepPack(
            vacancy_id=vacancy.vacancy_id,
            resume_id=chosen_slot.resume_id,
            vacancy_title=vacancy.title,
            employer_name=vacancy.employer_name,
            topic_map=topic_map,
            star_stories=star_stories,
            mock_questions=mock_questions,
            five_minute_traps=five_minute_traps,
            salary_brief=salary_brief,
            questions_for_employer=questions_for_emp,
            brief=brief,
            revision=revision,
        )

    def evaluate_mock_answer(
        self,
        question: MockInterviewQuestion,
        answer_text: str,
        profile: CandidateProfile,
        *,
        slot: ResumeSlot | None = None,
    ) -> dict[str, Any]:
        """Оценивает тренировочный ответ кандидата (0..10) без выдумывания шпаргалок."""
        text = answer_text.strip()
        if len(text) > 6000:
            raise ValueError("Сократите ответ до 6000 символов.")
        scoped_facts = profile.facts_for_slot(slot) if slot else profile.evidence_facts
        known = {
            term for fact in scoped_facts
            for term in extract_positive_tech_terms(fact.exact_claim, PARSER_TECH_TERMS, PARSER_SYNONYM_MAP)
        }
        new_skills = sorted(extract_positive_tech_terms(text, PARSER_TECH_TERMS, PARSER_SYNONYM_MAP) - known)
        topic = set(tokenize_tech(question.topic))
        topic_hit = bool(topic.intersection(tokenize_tech(text)))
        decision = bool(STRONG_VERB_RE.search(text) or _ACTION.search(text))
        metrics = list(dict.fromkeys(m[0] for m in _METRIC_RE.finditer(text)))
        signals: list[dict[str, Any]] = []

        def criterion(name: str, found: bool, probe: str) -> None:
            signals.append({"criterion": name, "found": found, "follow_up": probe})

        # У каждой категории своя шкала. Повтор слова, число и длина ответа не дают баллов.
        if question.category == "engineering_case":
            # Одинаковые слова о рисках и тестах сами по себе не раскрывают решение кейса.
            mechanisms = {
                "case_tools": (r"идемпотент|статус\w*\s+(?:заказ|операц)|ключ\w*\s+(?:запрос|повтор)|дедуплик",
                               "Как отличить потерянный ответ от заказа, который не был создан?"),
                "case_retrieval": (r"доступ|источник|верси\w*\s+(?:политик|документ|инструкц)|дат\w*\s+публикац",
                                   "Как выберете актуальную версию и проверите право её читать?"),
                "case_evals": (r"отложен|контрольн\w*\s+(?:набор|выборк)|базов\w*\s+верси|порог\w*\s+регресс",
                               "С какой версией и на каких независимых примерах сравниваете?"),
                "case_trace": (r"трасс|идентификатор\w*\s+запрос|токен|длительност\w*\s+шаг|маскир",
                               "Как свяжете время и стоимость шага с запросом без записи его текста?"),
                "case_approval": (r"верси\w*\s+(?:документ|заявк)|ревизи|х[еэ]ш|повторн\w*\s+(?:согла|одобр)",
                                  "Как привяжете согласие к конкретному содержимому?"),
                "case_coding": (r"ветк|worktree|контракт|границ\w*\s+модул|владени\w*\s+файл",
                                "Как разделите изменения и на чём проверите совместимость?"),
            }
            mechanism, probe = mechanisms[question.question_id]
            prompts = (
                ("Риск", r"сбой|ошиб|дубл|тайм|утеч|повтор|устар|потер|конфликт|дорог|противореч|регресси",
                 "Какой конкретный сбой вы ожидаете?"),
                ("Механизм", mechanism, probe),
                ("Проверка", r"(?:тест\w*|метрик\w*|замер\w*|эксперимент\w*|проверю|проверим|сравн\w*)\s+\w{3,}",
                 "На каком примере проверите решение и что будет считаться ошибкой?"),
                ("Действие при сбое", r"откат|останов|запрет|откаж|отклон|вручную|человек|не отправ|повторно не|блокир",
                 "Когда остановите выполнение или передадите решение человеку?"),
            )
            for name, pattern, follow_up in prompts:
                criterion(name, bool(re.search(pattern, text, re.I)), follow_up)
            # Термины из учебной ситуации не являются заявлениями о профессиональном опыте.
            new_skills = []
        elif question.category == "opening" and question.question_id == "opening_hr":
            criterion("Мотивация", bool(re.search(r"интерес|привлека|важно|хочу|мотив", text, re.I)),
                      "Что привлекло вас в этой работе?")
            criterion("Условия", bool(re.search(r"график|формат|услови|гибрид|удал[её]н|офис|доход", text, re.I)),
                      "О каких условиях нужно договориться заранее?")
            criterion("Связь с опытом", bool(re.search(r"опыт|работал|проект|решал", text, re.I)),
                      "Какой проект помогает объяснить ваш выбор?")
            criterion("Цель", bool(re.search(r"планирую|цель|разви|науч|осво", text, re.I)),
                      "Чему вы хотите научиться на этой позиции?")
        elif question.category == "gap_probe":
            criterion("Граница опыта", bool(re.search(r"\bне\s+\w+|нет опыта|только|пока|самостоятельно", text, re.I)),
                      "С чем вы пока не работали самостоятельно?")
            criterion("Конкретный пример", decision or topic_hit, "Какой близкий пример вы можете привести?")
            criterion("Следующий шаг", bool(re.search(r"изучу|попробую|планирую|проверю|уточню|освою", text, re.I)),
                      "Что вы сделаете первым, если получите такую задачу?")
        else:
            if question.category == "opening":
                topic_hit = bool(re.search(r"задач|проект|заказ|клиент|сервис|команд|огранич|запрос", text, re.I))
            criterion("Контекст", topic_hit, f"Какая конкретная задача связана с темой «{question.topic}»?")
            criterion("Личное действие", decision, "Какое решение приняли вы и что сделали коллеги?")
            criterion("Результат", bool(_STAR_RESULT_RE.search(text)), "Что изменилось для пользователя или команды?")
            if question.category == "technical" or question.question_id == "opening_technical":
                criterion("Цена решения", bool(_TRADEOFF.search(text)), "Чем пришлось пожертвовать и почему?")
            if question.question_id == "opening_manager" or question.category in {"behavioral_star", "management"}:
                criterion("Вклад команды", bool(re.search(r"коллег|команд|совместно|делегир|согласов", text, re.I)),
                          "Что сделали другие участники и как вы распределили работу?")
            criterion("Проверка результата", bool(_CHECK.search(text)),
                      "Каким наблюдением, тестом или сравнением вы проверили результат?")

        strengths = [str(x["criterion"]) for x in signals if x["found"]]
        gaps = [str(x["follow_up"]) for x in signals if not x["found"]]
        if new_skills:
            gaps.insert(0, f"В фактах резюме нет упоминания {', '.join(new_skills)}. Какой пример это поясняет?")
        if metrics:
            gaps.insert(0, "Что именно вы измеряли? Укажите источник чисел, период и базу сравнения.")
        if not text:
            gaps.insert(0, "Ответ пустой.")
        return {
            "score_10": round(10 * len(strengths) / len(signals), 2),
            "strengths": strengths, "gaps": gaps, "ungrounded_skills": new_skills,
            "signals": signals, "measurements_to_check": metrics,
            "follow_up": gaps[0] if gaps else "Как изменится решение, если изменится главное ограничение?",
            "next_step": "retry" if gaps else "next",
        }


# Стандартные параметры FSRS-6 (21 вес; w[20] — показатель затухания кривой забывания).
FSRS6_DEFAULT_WEIGHTS: Final[tuple[float, ...]] = (
    0.212,
    1.2931,
    2.3065,
    8.2956,
    6.4133,
    0.8334,
    3.0194,
    0.001,
    1.8722,
    0.1666,
    0.796,
    1.4835,
    0.0614,
    0.2629,
    1.6483,
    0.6014,
    1.8729,
    0.5425,
    0.0912,
    0.0658,
    0.1542,
)


@dataclass(frozen=True)
class FSRSCard:
    """Карточка интервального повторения FSRS-6, привязанная к реальному `EvidenceFact`."""

    card_id: str
    fact_id: str
    topic: str
    stability: float
    difficulty: float
    reps: int
    lapses: int
    last_review_at: datetime | None
    due_at: datetime


@dataclass(frozen=True)
class FSRSReviewEvent:
    """Детерминированная запись повторения с листом дерева Меркла."""

    event_id: str
    card_id: str
    fact_id: str
    rating: int
    elapsed_days: float
    retrievability: float
    stability_before: float
    stability_after: float
    difficulty_before: float
    difficulty_after: float
    scheduled_days: float
    reviewed_at: datetime
    leaf_sha256: str


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


class FSRS6Scheduler:
    """Детерминированный планировщик FSRS-6 без вызовов LLM.

    - R(t, S) = (1 + factor * t / S)^(-w[20]), factor = 0.9^(-1 / w[20]) - 1
    - I(r, S) = (S / factor) * (r^(-1 / w[20]) - 1)
    - D'' = w[7] * D_0(4) + (1 - w[7]) * D'
    """

    def __init__(
        self,
        *,
        weights: Sequence[float] = FSRS6_DEFAULT_WEIGHTS,
        requested_retention: float = 0.9,
        seed: int = 2026,
    ) -> None:
        w = tuple(float(x) for x in weights)
        if len(w) != 21:
            raise ValueError("FSRS6_WEIGHTS_LENGTH_MUST_BE_21")
        if w[20] <= 0.0:
            raise ValueError("FSRS6_DECAY_MUST_BE_POSITIVE")
        if not 0.5 <= requested_retention < 1.0:
            raise ValueError("FSRS6_INVALID_RETENTION")
        self.weights = w
        self.requested_retention = float(requested_retention)
        self.seed = int(seed)
        self.factor = (0.9 ** (-1.0 / w[20])) - 1.0
        self._events: list[FSRSReviewEvent] = []
        self._leaves: list[bytes] = []

    @property
    def events(self) -> tuple[FSRSReviewEvent, ...]:
        return tuple(self._events)

    def retrievability(self, elapsed_days: float, stability: float) -> float:
        if elapsed_days <= 0.0:
            return 1.0
        if stability <= 0.0:
            return 0.0
        return float((1.0 + self.factor * elapsed_days / stability) ** (-self.weights[20]))

    def next_interval(self, stability: float, *, retention: float | None = None) -> float:
        r = self.requested_retention if retention is None else float(retention)
        if not 0.5 <= r < 1.0:
            raise ValueError("FSRS6_INVALID_RETENTION")
        if stability <= 0.0:
            return 0.0
        return float((stability / self.factor) * ((r ** (-1.0 / self.weights[20])) - 1.0))

    def _init_stability(self, rating: int) -> float:
        return max(0.01, self.weights[rating - 1])

    def _init_difficulty(self, rating: int) -> float:
        w = self.weights
        return _clamp(w[4] - math.exp(w[5] * (rating - 1)) + 1.0, 1.0, 10.0)

    def _next_difficulty(self, current_d: float, rating: int) -> float:
        w = self.weights
        delta_d = -w[6] * (rating - 3)
        d_prime = current_d + delta_d * (10.0 - current_d) / 9.0
        d0_easy = self._init_difficulty(4)
        return _clamp(w[7] * d0_easy + (1.0 - w[7]) * d_prime, 1.0, 10.0)

    def _short_term_stability(self, current_s: float, rating: int) -> float:
        w = self.weights
        sinc = float(math.exp(w[17] * (rating - 3 + w[18])) * math.pow(current_s, -w[19]))
        if rating >= 3:
            sinc = max(1.0, sinc)
        return max(0.01, current_s * sinc)

    def _next_recall_stability(self, current_d: float, current_s: float, r: float, rating: int) -> float:
        w = self.weights
        hard_penalty = w[15] if rating == 2 else 1.0
        easy_bonus = w[16] if rating == 4 else 1.0
        gain = float(
            math.exp(w[8])
            * (11.0 - current_d)
            * math.pow(current_s, -w[9])
            * (math.exp(w[10] * (1.0 - r)) - 1.0)
            * hard_penalty
            * easy_bonus
        )
        return max(0.01, current_s * (1.0 + gain))

    def _next_forget_stability(self, current_d: float, current_s: float, r: float) -> float:
        w = self.weights
        s_new = float(w[11] * math.pow(current_d, -w[12]) * (math.pow(current_s + 1.0, w[13]) - 1.0) * math.exp(w[14] * (1.0 - r)))
        return max(0.01, min(current_s, s_new))

    def create_card(
        self,
        profile: CandidateProfile,
        fact_id: str,
        topic: str,
        *,
        card_id: str | None = None,
        now: datetime | None = None,
    ) -> FSRSCard:
        if fact_id not in {f.fact_id for f in profile.evidence_facts}:
            raise ValueError(f"UNKNOWN_EVIDENCE_FACT: {fact_id}")
        ref = now or utc_now()
        cid = card_id or f"fsrs_{hashlib.sha256(f'{self.seed}:{fact_id}:{topic}'.encode()).hexdigest()[:12]}"
        return FSRSCard(
            card_id=cid,
            fact_id=fact_id,
            topic=topic.strip() or fact_id,
            stability=0.0,
            difficulty=0.0,
            reps=0,
            lapses=0,
            last_review_at=None,
            due_at=ref,
        )

    def review(
        self,
        card: FSRSCard,
        rating: int,
        *,
        now: datetime,
        profile: CandidateProfile | None = None,
    ) -> tuple[FSRSCard, FSRSReviewEvent]:
        if type(rating) is not int or rating not in {1, 2, 3, 4}:
            raise ValueError("FSRS6_INVALID_RATING")
        if profile is not None and card.fact_id not in {f.fact_id for f in profile.evidence_facts}:
            raise ValueError(f"UNKNOWN_EVIDENCE_FACT: {card.fact_id}")

        s_before = card.stability
        d_before = card.difficulty
        if card.reps == 0 or card.last_review_at is None:
            elapsed_days = 0.0
            r_now = 1.0
            s_after = self._init_stability(rating)
            d_after = self._init_difficulty(rating)
            lapses = card.lapses + (1 if rating == 1 else 0)
        else:
            elapsed_days = max(0.0, (now - card.last_review_at).total_seconds() / 86400.0)
            r_now = self.retrievability(elapsed_days, s_before)
            d_after = self._next_difficulty(d_before, rating)
            if elapsed_days < 1e-6:
                s_after = self._short_term_stability(s_before, rating)
                lapses = card.lapses + (1 if rating == 1 else 0)
            elif rating == 1:
                s_after = self._next_forget_stability(d_before, s_before, r_now)
                lapses = card.lapses + 1
            else:
                s_after = self._next_recall_stability(d_before, s_before, r_now, rating)
                lapses = card.lapses

        scheduled_days = self.next_interval(s_after, retention=self.requested_retention)
        due_at = now + timedelta(days=scheduled_days)
        updated = replace(
            card,
            stability=round(s_after, 6),
            difficulty=round(d_after, 6),
            reps=card.reps + 1,
            lapses=lapses,
            last_review_at=now,
            due_at=due_at,
        )
        event_seq = len(self._events) + 1
        event_id = f"fsrs_ev_{event_seq:06d}"
        leaf_payload = {
            "event_id": event_id,
            "card_id": card.card_id,
            "fact_id": card.fact_id,
            "rating": rating,
            "elapsed_days": round(elapsed_days, 6),
            "retrievability": round(r_now, 6),
            "stability_after": round(s_after, 6),
            "difficulty_after": round(d_after, 6),
            "scheduled_days": round(scheduled_days, 6),
            "reviewed_at": now.isoformat(),
        }
        leaf_digest = leaf_hash(canonicalize_jcs(leaf_payload).encode("utf-8"))
        event = FSRSReviewEvent(
            event_id=event_id,
            card_id=card.card_id,
            fact_id=card.fact_id,
            rating=rating,
            elapsed_days=round(elapsed_days, 6),
            retrievability=round(r_now, 6),
            stability_before=round(s_before, 6),
            stability_after=round(s_after, 6),
            difficulty_before=round(d_before, 6),
            difficulty_after=round(d_after, 6),
            scheduled_days=round(scheduled_days, 6),
            reviewed_at=now,
            leaf_sha256=leaf_digest.hex(),
        )
        self._events.append(event)
        self._leaves.append(leaf_digest)
        return updated, event

    def audit_merkle_root(self) -> tuple[str, int]:
        return merkle_root(self._leaves).hex(), len(self._leaves)

    def due_cards(self, cards: Sequence[FSRSCard], *, now: datetime) -> list[FSRSCard]:
        due = [c for c in cards if c.due_at <= now]
        rng = random.Random(self.seed)
        tie_order = {c.card_id: rng.random() for c in sorted(due, key=lambda item: item.card_id)}
        due.sort(key=lambda c: (c.due_at, tie_order[c.card_id], c.card_id))
        return due
