"""Zero-Fabrication STAR / CAR коуч формулировок опыта и личной роли (задача D3, SOTA 2026).

Оценивает каждый `EvidenceFact` профиля по 4 детерминированным осям структуры CAR/STAR:
1. Личное действие (`personal_action`) против пассивных обязанностей и размытого «участвовал / мы».
2. Контекст и масштаб (`context_or_scope`): система, нагрузка, команда, процесс, таблица, поток.
3. Проверяемый результат или артефакт (`grounded_outcome`) с защитой от «голых процентов» без базы.
4. Способ достижения / инструмент (`method_or_tradeoff`).

Формирует вопросы для уточнения человеком строго без фабрикации чисел или переписывания фактов.
"""

from __future__ import annotations

import re
from typing import Any

from hh_agent.domain.models import CandidateProfile, EvidenceFact, Vacancy

from .mirror_judge import STRONG_VERB_RE, WEAK_VERB_RE
from .requirements import extract_requirements
from .scoring import canonicalize_skill_phrase, tokenize_tech

_PASSIVE_DUTY_RE = re.compile(
    r"\b(?:занималс[яь]|осуществлял\w*|отвечал\w*\s+за|выполнял\w*\s+поручени\w*|"
    r"работа\s+с\s+документами|поддержка\s+процессов|обязанности)\b",
    re.IGNORECASE,
)
_TEAM_BLUR_RE = re.compile(
    r"\b(?:мы\s+\w+|в\s+составе\s+команды|вместе\s+с\s+командой|принимал\w*\s+участие|участвовал\w*)\b",
    re.IGNORECASE,
)
_CONTEXT_SCOPE_RE = re.compile(
    r"(?:\b(?:сервис\w*|систем\w*|платформ\w*|пайплайн\w*|отдел\w*|команд\w*|таблиц\w*|баз\w*\s+данных|"
    r"клиент\w*|заказ\w*|отчёт\w*|отчет\w*|интеграци\w*|микросервис\w*|склад\w*|договор\w*|проект\w*)\b"
    r"|\b\d+\s*(?:rps|чел\w*|клиент\w*|сервис\w*|заяв\w*|млн|тыс)\b)",
    re.IGNORECASE,
)
_GROUNDED_METRIC_RE = re.compile(
    r"(?:\b\d+(?:[.,]\d+)?\s*(?:мс|ms|сек|мин|ч|дн\w*|недел\w*|месяц\w*|раз\w*|rps|гб|мб|млн|тыс|₽|руб\w*)"
    r"|(?:с\s+\d+(?:[.,]\d+)?\s*до\s+\d+(?:[.,]\d+)?)"
    r"|(?:на\s+\d{1,2}(?:[.,]\d+)?\s*%\s*(?:за\s+сч[её]т|благодаря|после|при\s+помощи)))",
    re.IGNORECASE,
)
_NAKED_PCT_RE = re.compile(r"\b\d{1,3}(?:[.,]\d+)?\s*%")
_METHOD_RE = re.compile(
    r"(?:\b(?:за\s+сч[её]т|с\s+помощью|через|используя|внедрив|переведя|на\s+базе|средствами|по\s+результатам)\b)",
    re.IGNORECASE,
)
_SHIPPED_ARTIFACT_RE = re.compile(
    r"\b(?:разработал\w*|спроектировал\w*|внедрил\w*|запустил\w*|автоматизировал\w*|"
    r"реализовал\w*|построил\w*|заключил\w*|согласовал\w*|подготовил\w*|"
    r"улучшил\w*|ускорил\w*|сократил\w*|оптимизировал\w*)\b",
    re.IGNORECASE,
)


def audit_single_fact_star_car(fact: EvidenceFact, *, target_tokens: set[str] | None = None) -> dict[str, Any]:
    """Детерминированный разбор одного факта по модели CAR / STAR без выдумывания данных."""
    text = fact.exact_claim.strip()
    role_text = fact.personal_role.strip()
    combined = f"{text} {role_text}".strip()

    has_strong_verb = bool(STRONG_VERB_RE.search(combined) or _SHIPPED_ARTIFACT_RE.search(combined))
    has_team_blur = bool(_TEAM_BLUR_RE.search(text) or WEAK_VERB_RE.search(text)) and not bool(
        STRONG_VERB_RE.search(role_text)
    )
    has_passive = bool(_PASSIVE_DUTY_RE.search(text)) and not has_strong_verb

    has_personal_action = has_strong_verb and not has_team_blur and not has_passive
    has_context = bool(_CONTEXT_SCOPE_RE.search(text))
    has_grounded_metric = bool(_GROUNDED_METRIC_RE.search(text))
    has_naked_pct = bool(_NAKED_PCT_RE.search(text)) and not has_grounded_metric and not bool(_METHOD_RE.search(text))
    has_artifact = bool(_SHIPPED_ARTIFACT_RE.search(text)) and has_context
    has_outcome = has_grounded_metric or (has_artifact and not has_naked_pct)
    has_method = bool(_METHOD_RE.search(text)) or len(fact.skills) >= 2 or len(tokenize_tech(text)) >= 2

    axes_passed = sum((has_personal_action, has_context, has_outcome, has_method))
    score_10 = round(2.5 * axes_passed - (1.5 if has_naked_pct else 0.0), 2)
    score_10 = max(0.0, min(10.0, score_10))

    questions: list[str] = []
    if has_team_blur:
        tier = "BLURRED_PERSONAL_ROLE"
        questions.append("Что именно сделали лично вы в этой задаче (отдельно от общей работы команды)?")
    elif has_naked_pct:
        tier = "UNGROUNDED_METRIC_CONTEXT"
        questions.append("Уточните исходную точку, период и способ замера для указанного процента.")
    elif has_passive or not has_personal_action:
        tier = "PASSIVE_DUTY"
        questions.append("Замените описание процесса на конкретное завершённое действие (что создали, изменили или решили).")
    elif not has_outcome:
        tier = "NEEDS_OUTCOME"
        questions.append("Какой практический итог получила команда или бизнес (срок, объём, надёжность, артефакт)?")
    else:
        tier = "STRONG_CAR"

    if not has_method and len(questions) < 2:
        questions.append("За счёт какого решения, инструмента или компромисса удалось получить результат?")

    relevance_hits = 0
    if target_tokens:
        f_toks = set(tokenize_tech(combined))
        for sk in fact.skills:
            f_toks.update(canonicalize_skill_phrase(sk))
        relevance_hits = len(f_toks & target_tokens)

    return {
        "fact_id": fact.fact_id,
        "category": fact.category,
        "tier": tier,
        "score_10": score_10,
        "axes": {
            "personal_action": has_personal_action,
            "context_or_scope": has_context,
            "grounded_outcome": has_outcome,
            "method_or_tradeoff": has_method,
        },
        "naked_percentage_warning": has_naked_pct,
        "vacancy_skill_hits": relevance_hits,
        "clarifying_questions": questions,
    }


def audit_fact_ledger_star_car(
    profile: CandidateProfile,
    vacancy: Vacancy | None = None,
) -> dict[str, Any]:
    """Проверяет все факты опыта кандидата по CAR/STAR и выделяет топ-3 точки усиления."""
    target_tokens: set[str] = set()
    if vacancy is not None:
        for req in extract_requirements(vacancy):
            target_tokens.update(req.required_skills)

    experience_facts = [
        f for f in profile.evidence_facts if f.category not in {"education", "conditions"}
    ]
    audits = [audit_single_fact_star_car(f, target_tokens=target_tokens) for f in experience_facts]
    if not audits:
        return {
            "total_facts": 0,
            "strong_car_count": 0,
            "strong_car_ratio": 0.0,
            "average_score_10": 0.0,
            "tier_counts": {},
            "priority_questions": [],
            "facts": [],
        }

    tier_counts: dict[str, int] = {}
    for item in audits:
        t = str(item["tier"])
        tier_counts[t] = tier_counts.get(t, 0) + 1

    strong_count = tier_counts.get("STRONG_CAR", 0)
    avg_score = round(sum(float(a["score_10"]) for a in audits) / len(audits), 2)

    # Приоритет уточнений: релевантные целевой вакансии факты с размытой ролью или без итога
    needs_attention = [a for a in audits if a["tier"] != "STRONG_CAR"]
    needs_attention.sort(
        key=lambda a: (int(a["vacancy_skill_hits"]), -float(a["score_10"])),
        reverse=True,
    )
    priority_questions = [
        {
            "fact_id": a["fact_id"],
            "tier": a["tier"],
            "vacancy_skill_hits": a["vacancy_skill_hits"],
            "question": a["clarifying_questions"][0],
        }
        for a in needs_attention[:3]
        if a["clarifying_questions"]
    ]

    return {
        "total_facts": len(audits),
        "strong_car_count": strong_count,
        "strong_car_ratio": round(strong_count / len(audits), 4),
        "average_score_10": avg_score,
        "tier_counts": tier_counts,
        "priority_questions": priority_questions,
        "facts": audits,
    }
