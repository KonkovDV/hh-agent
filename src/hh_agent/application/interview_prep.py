"""InterviewPrepEngine: карта тем, STAR-банк, мок-интервью с рубрикой и бриф по ЗП («Предсобес» + «К Собесу!»).

Принципиально НЕ реализует live-подсказки во время реального собеседования:
подготовка выполняется строго заранее и опирается на реальные `EvidenceFact`.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Any

from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationState,
    CandidateProfile,
    EmployerOSINTDossier,
    JudgeReport,
    ResumeSlot,
    Vacancy,
    Verdict,
)
from hh_agent.domain.ports import LLMProviderPort

from .interview_brief import ENGINEERING_CASES, InterviewBrief, build_brief, role_focus
from .local_heuristics import LocalHeuristicLLMProvider
from .mirror_judge import STRONG_VERB_RE, MirrorHHJudge
from .nlp_guard import extract_positive_tech_terms
from .radar_tools import VacancyRedFlagReport
from .scoring import KNOWN_TECH_TERMS, SYNONYM_MAP, ResumeSlotSelector, tokenize_tech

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
            for term in extract_positive_tech_terms(fact.exact_claim, KNOWN_TECH_TERMS, SYNONYM_MAP)
        }
        new_skills = sorted(extract_positive_tech_terms(text, KNOWN_TECH_TERMS, SYNONYM_MAP) - known)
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
