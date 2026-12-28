"""План разговора на основе сохранённых вакансий, профиля и этапов отклика."""

from __future__ import annotations

from dataclasses import dataclass

from hh_agent.domain.models import ApplicationState, EmployerOSINTDossier, JudgeReport, Vacancy, Verdict

ROLE_NAMES = {"hr": "Рекрутер", "manager": "Руководитель", "technical": "Технический специалист", "ai": "Инженер ИИ-систем"}
_STAGE = {
    ApplicationState.AWAITING_APPROVAL: "Подготовлен черновик",
    ApplicationState.APPROVED: "Черновик одобрен",
    ApplicationState.SUBMITTED: "Вы отметили отправку",
    ApplicationState.VIEWED: "Отмечен просмотр",
    ApplicationState.INVITED: "Отмечено приглашение",
    ApplicationState.PAUSED_HUMAN_ACTION: "Нужно уточнение",
    ApplicationState.REJECTED: "Отмечен отказ",
    ApplicationState.WITHDRAWN: "Отклик отозван",
}
# Отдельные задачи для тренировки. Ни одна не является выводом об опыте кандидата.
ENGINEERING_CASES = (
    ("tools", "Вызов инструментов", "После тайм-аута API неизвестно, создан ли заказ. Как агент проверит состояние перед повтором?",
     "Дублирование операции", "Ключ идемпотентности или проверка статуса", "Тест потери ответа"),
    ("retrieval", "Контекст и RAG", "Инструкция из архива противоречит актуальной политике. Как выбрать источник и распознать отсутствие ответа?",
     "Версия и доступ к данным", "Ссылка на источник или отказ от ответа", "Проверка полноты поиска и точности цитат"),
    ("evals", "Проверка качества", "Новая версия лучше на демонстрации, но хуже на редких случаях. На каких данных примете решение о выпуске?",
     "Отложенные примеры", "Сравнение с базовой версией", "Порог регрессии и откат"),
    ("trace", "Трассировка и стоимость", "Запрос стал медленнее и дороже. Как найти лишний шаг, не сохраняя персональные данные?",
     "Идентификатор запроса и шаги", "Задержка, токены и тариф", "Проверка отсутствия чувствительных данных"),
    ("approval", "Действия с подтверждением", "Пользователь одобрил один документ, затем документ поменялся. Как предотвратить отправку другой версии?",
     "Проверка полномочий", "Привязка одобрения к версии", "Отказ при устаревшем согласии"),
    ("coding", "Разработка с агентами", "Два агента меняют один модуль. Как разделите работу и проверите совместимость перед слиянием?",
     "Владение файлами и контракт", "Изоляция изменений", "Общие тесты и ревью"),
)

_FOCUS = {
    "ai": ("Инженерия ИИ", "Какое решение в вашем проекте требует подтверждения и как это проверяется?",
           "Что случится при повторе действия или недоступности инструмента?"),
    "hr": ("Мотивация и условия", "Как эта работа связана с вашим опытом и чего вы ждёте от новой роли?",
           "Что важнее всего при выборе места и о каких условиях нужно договориться заранее?"),
    "manager": ("Ответственность за результат", "Расскажите о задаче с конфликтом приоритетов. Какое решение приняли лично вы?",
                "Где проходила граница вашей ответственности и что делали коллеги?"),
    "technical": ("Решение и ограничения", "Какие альтернативы вы сравнивали в последнем проекте и как проверили выбор?",
                  "При каких условиях пришлось бы пересмотреть решение?"),
}


@dataclass(frozen=True)
class Focus:
    topic: str
    source: str
    status: str
    question: str
    fact_ids: tuple[str, ...]


@dataclass(frozen=True)
class Hypothesis:
    basis: str
    question: str


@dataclass(frozen=True)
class InterviewBrief:
    role: str
    role_name: str
    history: tuple[str, ...]
    priorities: tuple[Focus, ...]
    hypotheses: tuple[Hypothesis, ...]
    objections: tuple[str, ...]
    agenda: tuple[str, ...]
    related_count: int


def role_focus(role: str) -> tuple[str, str, str]:
    if role not in _FOCUS:
        raise ValueError("Выберите роль из списка тренажёра.")
    return _FOCUS[role]


def build_brief(
    vacancy: Vacancy, report: JudgeReport, role: str, history: tuple[ApplicationState, ...],
    dossier: EmployerOSINTDossier | None, questions: list[str],
) -> InterviewBrief:
    goal, opener, objection = role_focus(role)
    if report.vacancy_id != vacancy.vacancy_id or (dossier and (
        dossier.target_vacancy_id != vacancy.vacancy_id or dossier.employer_id != vacancy.employer_id
    )):
        raise ValueError("Сведения относятся к разным вакансиям.")
    stages = tuple(_STAGE[s] for s in history if s in _STAGE)[-5:]
    priorities: list[Focus] = []
    hypotheses: list[Hypothesis] = []
    objections = [objection]
    ranked = sorted(report.evaluations, key=lambda e: (
        not e.is_mandatory, e.verdict is Verdict.YES, not e.is_cutoff, e.criterion_id,
    ))
    for ev in ranked[:3]:
        status = {
            Verdict.UNKNOWN: "Нужно уточнить", Verdict.NO: "Нет подтверждения",
            Verdict.PARTIALLY: "Частичное совпадение", Verdict.YES: "Есть основание в профиле",
        }[ev.verdict]
        topic = ev.criterion_text
        if ev.verdict is Verdict.UNKNOWN:
            ask = ev.reasoning
        elif ev.verdict is not Verdict.YES:
            ask = f"Какой опыт соотносится с «{topic}» и где его границы?"
        elif role == "hr":
            ask = f"Как вы объясните свой опыт по теме «{topic}» без специальных терминов?"
        elif role == "manager":
            ask = f"Какое ваше решение по теме «{topic}» повлияло на команду или заказчика?"
        else:
            ask = f"Чем вы проверяли результат по теме «{topic}»?"
        priorities.append(Focus(topic, ev.vacancy_quote or topic, status, ask, ev.cited_fact_ids))
        if ev.verdict is not Verdict.YES:
            objections.append(ask)
        hypotheses.append(Hypothesis("Требование вакансии" if ev.is_mandatory else "Пожелание",
                                     f"В какой задаче первых месяцев понадобится «{topic}»?"))
    if not priorities:
        priorities.append(Focus(vacancy.title, "Название вакансии", "Требования не распознаны", opener, ()))

    siblings = len(dossier.sibling_titles) if dossier else 0
    if dossier and siblings:
        for skill in dossier.inferred_infra_stack[:2]:
            hypotheses.append(Hypothesis("Другие вакансии компании",
                                         f"Используют ли в этой команде {skill} или это относится к другому отделу?"))
    if not vacancy.salary:
        hypotheses.append(Hypothesis("Оплата не указана", "Какой диапазон оплаты предусмотрен и из чего состоит доход?"))
    if vacancy.has_test:
        hypotheses.append(Hypothesis("Указано тестовое задание", "Сколько времени займёт тест и как оценят результат?"))
    if ApplicationState.INVITED in history:
        hypotheses.append(Hypothesis("В истории есть приглашение", "Кто участвует во встрече и что подготовить заранее?"))
    for question in questions:
        if question not in {h.question for h in hypotheses}:
            hypotheses.append(Hypothesis("Вопрос для обсуждения", question))
    for question in ("Как измерят успех в первые три месяца?", "Как распределены полномочия внутри команды?",
                     "Что создаёт самые большие трудности на этой позиции?", "Как устроена обратная связь?",
                     "С кем придётся взаимодействовать чаще всего?", "Какие этапы останутся после этой встречи?",
                     "Какая задача будет первой?", "Почему открыта эта позиция?", "Когда ожидать обратную связь?",
                     "Что отличает хороший результат от достаточного?"):
        if len(hypotheses) >= 10:
            break
        if question not in {h.question for h in hypotheses}:
            hypotheses.append(Hypothesis("Уточнить на встрече", question))
    return InterviewBrief(
        role, ROLE_NAMES[role], stages, tuple(priorities), tuple(hypotheses[:10]), tuple(objections[:3]),
        (goal, opener, priorities[0].question, "Задать выбранные вопросы и договориться о следующем шаге."), siblings,
    )
