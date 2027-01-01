"""EmployerOSINTEngine: законный OSINT по соседним вакансиям работодателя и ИНН ФНС.

Методика обобщает анализ группы связанных вакансий одного работодателя:
- анализ соседних ролей того же `employer_id` раскрывает реальный инфра-стек и скрытые ограничения;
- различает `GHOST_RISK` («кадровый резерв» / одиночная мёртвая вакансия) и
  `CHRONIC_NICHE_DEFICIT` (растущий найм с редкими навыками);
- проверяет контрольную сумму ИНН оффлайн по алгоритму ФНС.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from hh_agent.domain.inn import inn_is_valid
from hh_agent.domain.models import (
    EmployerOSINTDossier,
    GhostJobStatus,
    Vacancy,
    VacancyTier,
    utc_now,
)

from .nlp_guard import extract_positive_tech_terms
from .scoring import PARSER_SYNONYM_MAP, PARSER_TECH_TERMS

# Расширенный словарь инфраструктурных маркеров для OSINT по соседним вакансиям
_INFRA_TERMS: frozenset[str] = PARSER_TECH_TERMS | frozenset(
    {"apptainer", "singularity", "harbor", "vault", "elasticsearch", "victoriametrics", "grafana", "prometheus", "dagster", "s3"}
)

_HIDDEN_CONSTRAINT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("российское гражданство", re.compile(r"российск\w*\s+гражданств\w*|гражданств\w*\s+рф", re.IGNORECASE)),
    ("без второго гражданства / ВНЖ", re.compile(r"без\s+второго\s+гражданств|внж", re.IGNORECASE)),
    ("закрытый контур", re.compile(r"закрыт\w*\s+контур|без\s+интернет", re.IGNORECASE)),
    ("бронь от мобилизации", re.compile(r"бронь\s+от\s+мобилизац", re.IGNORECASE)),
    ("испытательный срок", re.compile(r"испытательн\w*\s+срок", re.IGNORECASE)),
    ("чат только после приглашения", re.compile(r"чат\w*\s+только\s+после\s+приглаш", re.IGNORECASE)),
    ("неполные резюме не принимаются", re.compile(r"неполн\w*\s+резюме\s+не\s+принима", re.IGNORECASE)),
)

_GHOST_MARKERS: tuple[str, ...] = (
    "кадровый резерв",
    "в базу резюме",
    "набор в пул",
    "резерв кандидатов",
    "потенциальные проекты",
)

_NICHE_DEFICIT_SKILLS: frozenset[str] = frozenset(
    {"cwl", "wgs", "rna-seq", "slurm", "apptainer", "singularity", "rust", "c++", "htslib", "samtools", "bcftools"}
)

_HOLDING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sber", re.compile(r"\b(сбер|sber|sbertech|сбертех|сбербанк)\b", re.IGNORECASE)),
    ("yandex", re.compile(r"\b(яндекс|yandex)\b", re.IGNORECASE)),
    ("vk", re.compile(r"\b(vk|вконтакте|вк\b|mail\.ru)", re.IGNORECASE)),
    ("tbank", re.compile(r"\b(т-банк|тинькофф|t-bank|tinkoff)\b", re.IGNORECASE)),
    ("mts", re.compile(r"\b(мтс|mts|mts\s*digital)\b", re.IGNORECASE)),
    ("ozon", re.compile(r"\b(ozon|озон)\b", re.IGNORECASE)),
    ("gazprombank", re.compile(r"\b(газпромбанк|гпб|gpb)\b", re.IGNORECASE)),
    ("rosatom", re.compile(r"\b(росатом|гринатом|greenatom|rosatom)\b", re.IGNORECASE)),
    ("fmba", re.compile(r"\b(фмба|цсп\s+фмба)\b", re.IGNORECASE)),
    ("biomed_demo", re.compile(r"\bбиомед\s+пример\b", re.IGNORECASE)),
)

# Потенциально дискриминационные маркеры (ТК РФ ст. 3, ст. 64; КоАП РФ ст. 13.11.1)
_TK_RF_RISK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AGE_RESTRICTION", re.compile(r"\b(?:до|не\s+старше|возраст\s+до)\s*(?:2\d|3\d|4\d)\s*(?:лет|года)\b|молод\w+\s+команд\w*\s+до\s+\d+", re.IGNORECASE)),
    ("GENDER_RESTRICTION", re.compile(r"\b(?:только\s+(?:мужчин|женщин|парн|девуш)|пол\s*[:\-]\s*(?:муж|жен))\w*", re.IGNORECASE)),
    ("MARITAL_OR_FAMILY_RESTRICTION", re.compile(r"\b(?:без\s+детей|не\s+замужем|семейн\w+\s+положени\w*)\b", re.IGNORECASE)),
)
_STATE_SECRET_EXEMPTION_RE = re.compile(r"(гостайн|5485-1|допуск\s+(?:фсб|1|2|3)\s*форм|опк|режимн\w+\s+предприят)", re.IGNORECASE)

_AI_JD_DOMAIN_CLUSTERS: dict[str, frozenset[str]] = {
    "backend": frozenset({"python", "fastapi", "django", "flask", "go", "java", "spring", "c#", "dotnet", "php", "laravel", "ruby", "nodejs", "rust", "c++"}),
    "frontend": frozenset({"javascript", "typescript", "react", "vue", "angular", "next.js", "html", "css"}),
    "mobile": frozenset({"swift", "kotlin", "flutter", "android", "ios"}),
    "devops": frozenset({"docker", "kubernetes", "terraform", "ansible", "ci/cd", "gitlab", "github", "jenkins", "linux", "prometheus", "grafana", "helm"}),
    "data_ml": frozenset({"pytorch", "tensorflow", "scikit-learn", "pandas", "numpy", "spark", "airflow", "clickhouse", "dbt", "mlflow", "llm", "nlp"}),
    "databases": frozenset({"postgresql", "mysql", "mongodb", "redis", "kafka", "rabbitmq", "elasticsearch", "oracle", "mssql"}),
    "qa": frozenset({"pytest", "jmeter", "postman", "allure", "cypress", "testng"}),
    "bioinfo": frozenset({"wgs", "rna-seq", "cwl", "slurm", "samtools", "bcftools", "htslib"}),
    "erp_1c": frozenset({"1с", "1c", "битрикс", "bitrix"}),
}
_ARCHITECT_TITLE_RE = re.compile(r"\b(architect|архитектор|cto|principal|staff)\b", re.IGNORECASE)
_GOSUSLUGI_EMPLOYER_RE = re.compile(r"идентифицирован\w*\s+через\s+госуслуг", re.IGNORECASE)


def detect_ai_inflated_vacancy(vacancy: Vacancy) -> dict[str, Any]:
    """Advisory-детектор «ИИ-раздутых» автосгенерированных вакансий (Habr 12.2026).

    Выявляет описания с избыточным набором технологий из разнородных доменов,
    чтобы кандидат фокусировался на 3–5 ключевых требованиях вместо самоотсева.
    """
    text = f"{vacancy.title}\n{' '.join(vacancy.key_skills)}\n{vacancy.description}"
    pos_terms = extract_positive_tech_terms(text, _INFRA_TERMS, PARSER_SYNONYM_MAP)
    for sk in vacancy.key_skills:
        low_sk = sk.strip().lower()
        if low_sk in _INFRA_TERMS:
            pos_terms.add(low_sk)

    domains_hit: list[str] = []
    for domain_name, vocab in _AI_JD_DOMAIN_CLUSTERS.items():
        if pos_terms & vocab:
            domains_hit.append(domain_name)

    is_architect = bool(_ARCHITECT_TITLE_RE.search(vacancy.title))
    tech_count = len(pos_terms)
    inflated = (tech_count >= 18) or (not is_architect and tech_count >= 12 and len(domains_hit) >= 4)

    title_terms = sorted(extract_positive_tech_terms(vacancy.title, _INFRA_TERMS, PARSER_SYNONYM_MAP))
    if inflated:
        hint = (
            f"Вакансия содержит {tech_count} технологий из {len(domains_hit)} доменов "
            f"({', '.join(domains_hit)}) — вероятна ИИ-автогенерация текста. "
            "Ориентируйтесь на 3–5 ключевых требований из заголовка и первых абзацев."
        )
    else:
        hint = "Объём стека в описании выглядит сфокусированным."

    return {
        "ai_inflated": inflated,
        "tech_count": tech_count,
        "domains_hit": domains_hit,
        "core_title_terms": title_terms,
        "advisory_hint": hint,
    }


class EmployerGroupResolver:
    """Склеивает дочерние юрлица крупных IT-холдингов РФ в общий ключ cooldown для ATS."""

    def resolve_holding(self, employer_id: str, employer_name: str) -> str:
        name = (employer_name or "").strip()
        for slug, rx in _HOLDING_PATTERNS:
            if rx.search(name):
                return f"holding:{slug}"
        return employer_id


def detect_tk_rf_risk_signals(text: str) -> list[str]:
    """Advisory-проверка JD на риски дискриминационных формулировок (ТК РФ ст. 3/64).

    Отличает законные требования гостайны/ОПК (Закон РФ № 5485-1) от дискриминационных ограничений.
    """
    signals: list[str] = []
    for code, rx in _TK_RF_RISK_PATTERNS:
        if rx.search(text):
            signals.append(f"TK_RF_ADVISORY:{code}")
    if _STATE_SECRET_EXEMPTION_RE.search(text):
        signals.append("LEGAL_CLEARANCE_NOTICE:LAW_5485_1")
    return signals


class EmployerOSINTEngine:
    """Строит досье работодателя из открытых соседних вакансий и проверки ИНН."""

    def analyze(
        self,
        target: Vacancy,
        all_vacancies: list[Vacancy],
        *,
        inn: str | None = None,
        now: datetime | None = None,
        stale_days: int = 30,
    ) -> EmployerOSINTDossier:
        ref = now or utc_now()
        emp_vacancies = [v for v in all_vacancies if v.employer_id == target.employer_id]
        if all(v.vacancy_id != target.vacancy_id for v in emp_vacancies):
            emp_vacancies.append(target)

        siblings = [v for v in emp_vacancies if v.vacancy_id != target.vacancy_id]
        sibling_titles = tuple(v.title for v in siblings)

        # 1. Инфра-стек из соседних вакансий (отсутствующий явно в целевой!)
        target_text = f"{target.title}\n{' '.join(target.key_skills)}\n{target.description}"
        target_terms = extract_positive_tech_terms(target_text, _INFRA_TERMS, PARSER_SYNONYM_MAP)

        sibling_terms: set[str] = set()
        constraints_found: list[str] = []
        for v in siblings:
            v_text = f"{v.title}\n{' '.join(v.key_skills)}\n{v.description}"
            sibling_terms.update(extract_positive_tech_terms(v_text, _INFRA_TERMS, PARSER_SYNONYM_MAP))
            for label, rx in _HIDDEN_CONSTRAINT_PATTERNS:
                if rx.search(v_text) and label not in constraints_found:
                    constraints_found.append(label)
        # Также проверяем скрытые условия в самой целевой вакансии
        for label, rx in _HIDDEN_CONSTRAINT_PATTERNS:
            if rx.search(target_text) and label not in constraints_found:
                constraints_found.append(label)

        inferred_infra = tuple(sorted(sibling_terms - target_terms))

        # 2. Прозрачность зарплат
        with_salary = sum(1 for v in emp_vacancies if v.salary is not None)
        salary_ratio = round(with_salary / max(1, len(emp_vacancies)), 4)

        # 3. Классификация GHOST_RISK vs CHRONIC_NICHE_DEFICIT vs ACTIVE_FRESH
        age_days = max(0.0, (ref - target.published_at).total_seconds() / 86400.0)
        lower_target = target_text.lower()
        has_reserve_marker = any(m in lower_target for m in _GHOST_MARKERS)
        is_niche = bool((target_terms | sibling_terms) & _NICHE_DEFICIT_SKILLS)

        ghost_reasons: list[str] = []
        if has_reserve_marker:
            ghost_status = GhostJobStatus.GHOST_RISK
            ghost_reasons.append("RESERVE_POOL_MARKER")
            if age_days > stale_days:
                ghost_reasons.append(f"STALE_AGE_{age_days:.0f}D")
        elif age_days > stale_days:
            if len(emp_vacancies) >= 2 or is_niche:
                ghost_status = GhostJobStatus.CHRONIC_NICHE_DEFICIT
                ghost_reasons.append(f"OLD_BUT_ACTIVE_HIRING (open={len(emp_vacancies)}, niche={is_niche})")
            else:
                ghost_status = GhostJobStatus.GHOST_RISK
                ghost_reasons.append(f"STALE_SINGLE_VACANCY_{age_days:.0f}D")
        else:
            ghost_status = GhostJobStatus.ACTIVE_FRESH

        # 4. ИНН (алгоритм ФНС, без сети) и 2026-признак доверенного работодателя (Госуслуги/trusted)
        inn_valid = inn_is_valid(inn) if inn is not None else None
        ai_jd = detect_ai_inflated_vacancy(target)
        ai_inflated = bool(ai_jd["ai_inflated"])
        emp_trusted = target.employer_trusted
        if emp_trusted is None and _GOSUSLUGI_EMPLOYER_RE.search(lower_target):
            emp_trusted = True

        # 5. Интегральный health score и expected value -> Tier S / A / B / C
        health = 0.45
        health += 0.25 * salary_ratio
        if len(emp_vacancies) >= 2:
            health += 0.15
        if inn_valid is True:
            health += 0.10
        elif inn_valid is False:
            health -= 0.20
        if emp_trusted is True:
            health += 0.04
        if ghost_status is GhostJobStatus.GHOST_RISK:
            health -= 0.35
        elif ghost_status is GhostJobStatus.CHRONIC_NICHE_DEFICIT:
            health += 0.05
        health = round(min(1.0, max(0.0, health)), 4)

        ev = health
        if target.has_test:
            ev += 0.08  # тест отсеивает спам-ботов -> ниже конкуренция для качественного кандидата
        ev = round(min(1.0, max(0.0, ev)), 4)

        if ghost_status is GhostJobStatus.GHOST_RISK:
            tier = VacancyTier.TIER_C_SKIP
        elif (ghost_status is GhostJobStatus.CHRONIC_NICHE_DEFICIT and ev >= 0.70) or (ev >= 0.88 and target.has_test):
            tier = VacancyTier.TIER_S_SNIPER
        elif ev >= 0.65:
            tier = VacancyTier.TIER_A_PRECISION
        elif ev >= 0.45:
            tier = VacancyTier.TIER_B_EXPLORE
        else:
            tier = VacancyTier.TIER_C_SKIP

        infra_hint = ", ".join(inferred_infra[:8]) if inferred_infra else "дополнительный стек не выявлен"
        constr_hint = ", ".join(constraints_found) if constraints_found else "не выявлены"
        brief = (
            f"Тир: {tier.value} | Статус: {ghost_status.value} | Открытых ролей: {len(emp_vacancies)}. "
            f"Скрытый стек из соседних вакансий: {infra_hint}. "
            f"Условия/ограничения: {constr_hint}. "
            f"Прозрачность ЗП: {salary_ratio * 100:.0f}%."
        )

        return EmployerOSINTDossier(
            employer_id=target.employer_id,
            employer_name=target.employer_name,
            target_vacancy_id=target.vacancy_id,
            open_vacancies_count=len(emp_vacancies),
            sibling_titles=sibling_titles,
            inferred_infra_stack=inferred_infra,
            hidden_constraints=tuple(constraints_found),
            salary_transparency_ratio=salary_ratio,
            ghost_status=ghost_status,
            ghost_reasons=tuple(ghost_reasons),
            inn_valid=inn_valid,
            employer_health_score=health,
            recommended_tier=tier,
            expected_value_score=ev,
            sniper_brief=brief,
            employer_trusted=emp_trusted,
            ai_inflated_jd=ai_inflated,
        )
