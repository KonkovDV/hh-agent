"""Планировщик свежести (4 ч / 42 дня) и аудитор Единого профиля hh.ru (авг. 2026)."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta, timezone

from hh_agent.domain.models import (
    CandidateProfile,
    ProfileAuditFinding,
    ResumeSlot,
    VerificationLevel,
    utc_now,
)
from hh_agent.domain.profile_rules import (
    find_metric_conflicts,
    find_missing_salary_slot_ids,
    find_timeline_conflicts,
    has_multi_role_title,
)

MSK_TZ = timezone(timedelta(hours=3))
WEAK_VERB_RE = re.compile(
    r"\b(участвовал[аи]?|помогал[аи]?|знаком[аы]?|присутствовал[аи]?|наблюдал[аи]?)\b",
    re.IGNORECASE,
)
_has_multi_role_title = has_multi_role_title


class ResumeFreshnessScheduler:
    """Контролирует окно платной выборки (42 дня) и интервал бесплатного поднятия (4 часа)."""

    BUMP_COOLDOWN_HOURS = 4
    SELECTION_WARNING_DAYS = 35
    SELECTION_EXPIRE_DAYS = 42

    def next_bump_time(self, slot: ResumeSlot, now: datetime | None = None) -> datetime:
        ref = now or utc_now()
        earliest = max(ref, slot.updated_at + timedelta(hours=self.BUMP_COOLDOWN_HOURS))
        msk_dt = earliest.astimezone(MSK_TZ)

        # Если будний день и попадаем в непиковое время — предлагаем ближайшее пиковое окно (09:30 / 14:00 МСК)
        if msk_dt.weekday() < 5:
            morning = msk_dt.replace(hour=9, minute=30, second=0, microsecond=0)
            afternoon = msk_dt.replace(hour=14, minute=0, second=0, microsecond=0)
            if msk_dt <= morning:
                return morning.astimezone(UTC)
            if morning <= msk_dt <= msk_dt.replace(hour=11, minute=30, second=0, microsecond=0):
                return earliest.astimezone(UTC)
            if msk_dt <= afternoon:
                return afternoon.astimezone(UTC)
            if afternoon <= msk_dt <= msk_dt.replace(hour=16, minute=0, second=0, microsecond=0):
                return earliest.astimezone(UTC)
            # После 16:00 МСК переносим на 09:30 следующего рабочего дня
            next_day = msk_dt + timedelta(days=1)
        else:
            next_day = msk_dt

        while next_day.weekday() >= 5:
            next_day += timedelta(days=1)
        return next_day.replace(hour=9, minute=30, second=0, microsecond=0).astimezone(UTC)

    def age_days(self, slot: ResumeSlot, now: datetime | None = None) -> float:
        ref = now or utc_now()
        return max(0.0, (ref - slot.updated_at).total_seconds() / 86400.0)


class UnifiedProfileAuditor:
    """Проверяет CandidateProfile на все красные флаги и риски движка hh.ru (конец 2026)."""

    def __init__(self, scheduler: ResumeFreshnessScheduler | None = None) -> None:
        self.scheduler = scheduler or ResumeFreshnessScheduler()

    def audit(
        self,
        profile: CandidateProfile,
        now: datetime | None = None,
    ) -> list[ProfileAuditFinding]:
        ref = now or utc_now()
        findings: list[ProfileAuditFinding] = []

        # 1. Свежесть резюме (окно 42 дня)
        for slot in profile.resume_slots:
            age = self.scheduler.age_days(slot, now=ref)
            if age >= self.scheduler.SELECTION_EXPIRE_DAYS:
                findings.append(
                    ProfileAuditFinding(
                        code="FRESHNESS_EXPIRED",
                        severity="critical",
                        target_id=slot.resume_id,
                        message=f"Резюме '{slot.title}' не обновлялось {age:.1f} дн. — выпало из платной выборки (42 дня).",
                        recommendation="Немедленно обновите резюме и настройте напоминание о поднятии раз в 4 часа.",
                    )
                )
            elif age >= self.scheduler.SELECTION_WARNING_DAYS:
                findings.append(
                    ProfileAuditFinding(
                        code="FRESHNESS_AT_RISK",
                        severity="warning",
                        target_id=slot.resume_id,
                        message=f"Резюме '{slot.title}' не обновлялось {age:.1f} дн. (приближается к лимиту 42 дня).",
                        recommendation="Поднимите резюме в ближайшем окне 09:30–11:30 или 14:00–16:00 МСК.",
                    )
                )

            # 2. Несколько ролей в одном заголовке резюме (скобки со стеком допускаются)
            if _has_multi_role_title(slot.title):
                findings.append(
                    ProfileAuditFinding(
                        code="MULTI_ROLE_TITLE",
                        severity="warning",
                        target_id=slot.resume_id,
                        message=f"В заголовке '{slot.title}' обнаружен разделитель нескольких ролей или перегруженное название.",
                        recommendation="Оставьте одну чёткую целевую должность (красный флаг рекрутера и слабое совпадение 1–2 словных запросов).",
                    )
                )

        # 2a. Отсутствие желаемой зарплаты снижает полноту резюме и отсекает фильтры работодателей
        missing_salary_ids = set(find_missing_salary_slot_ids(profile))
        for slot in profile.resume_slots:
            if slot.resume_id in missing_salary_ids:
                findings.append(
                    ProfileAuditFinding(
                        code="MISSING_DESIRED_SALARY",
                        severity="warning",
                        target_id=slot.resume_id,
                        message=f"В резюме '{slot.title}' не указана желаемая зарплата (снижается полнота карточки и попадание в фильтры).",
                        recommendation="Укажите реалистичный целевой уровень дохода (net), чтобы повысить полноту до 100% и конверсию показов.",
                    )
                )

            # 2b. Раздутый список навыков (> 25) размывает релевантность на hh.ru
            if len(slot.key_skills) > 25:
                findings.append(
                    ProfileAuditFinding(
                        code="SKILL_LIST_BLOAT",
                        severity="warning",
                        target_id=slot.resume_id,
                        message=f"В резюме '{slot.title}' указано {len(slot.key_skills)} навыков (> 25) — риск размытия профиля.",
                        recommendation="Оставьте 15–25 ключевых подтверждённых навыков, соответствующих целевой роли.",
                    )
                )

        # 2c. Конфликт дат работы в одной и той же компании между разными ExperienceVariant
        for company_key, vids in find_timeline_conflicts(profile).items():
            findings.append(
                ProfileAuditFinding(
                    code="CROSS_SLOT_TIMELINE_CONFLICT",
                    severity="warning",
                    target_id=company_key,
                    message=f"Расхождение дат работы в компании '{company_key}' между вариантами {vids}.",
                    recommendation="Выровняйте start_date/end_date между версиями опыта: разные даты в одной компании выглядят как флаг подделки в ATS.",
                )
            )

        # 3. Несколько ОТКРЫТЫХ резюме с разными professional_role
        open_roles: dict[str, list[str]] = defaultdict(list)
        for slot in profile.resume_slots:
            if slot.visible_to_all:
                open_roles[slot.professional_role.strip().lower()].append(slot.resume_id)
        if len(open_roles) > 1:
            findings.append(
                ProfileAuditFinding(
                    code="MULTIPLE_OPEN_DIVERSE_ROLES",
                    severity="critical",
                    target_id=profile.candidate_id,
                    message=f"Открыто несколько резюме на разные роли: {', '.join(sorted(open_roles.keys()))}.",
                    recommendation="Рекрутер видит все открытые резюме. Оставьте открытым одно основное, остальные переведите в доступ по ссылке.",
                )
            )

        # 4. Риск кросс-мутации ExperienceVariant в Едином профиле (август 2026)
        variant_roles: dict[str, set[str]] = defaultdict(set)
        variant_slots: dict[str, list[str]] = defaultdict(list)
        for slot in profile.resume_slots:
            role_key = slot.professional_role.strip().lower()
            for vid in slot.experience_variant_ids:
                variant_roles[vid].add(role_key)
                variant_slots[vid].append(slot.resume_id)
        for vid, roles in variant_roles.items():
            if len(roles) > 1:
                findings.append(
                    ProfileAuditFinding(
                        code="SHARED_EXPERIENCE_VARIANT",
                        severity="warning",
                        target_id=vid,
                        message=(
                            f"ExperienceVariant '{vid}' используется в резюме разных ролей "
                            f"({', '.join(variant_slots[vid])}). Правка должности мутирует все резюме."
                        ),
                        recommendation="Создайте отдельную версию ExperienceVariant в Едином профиле для каждой профессии.",
                    )
                )

        # 5. Слабые формулировки «участвовал/знаком» (рубрика classification LLM-судьи)
        for fact in profile.evidence_facts:
            combined = f"{fact.exact_claim} {fact.personal_role}"
            match = WEAK_VERB_RE.search(combined)
            if match:
                findings.append(
                    ProfileAuditFinding(
                        code="WEAK_VERB_CLASSIFICATION",
                        severity="warning",
                        target_id=fact.fact_id,
                        message=f"В факте '{fact.fact_id}' найден слабый глагол '{match.group(0)}'.",
                        recommendation="Замените на глагол личного действия ('спроектировал', 'настроил', 'собрал', 'написал') — иначе судья штрафует по рубрике classification.",
                    )
                )

        # 5b. Конфликт числовых метрик одной платформы/рейтинга в фактах профиля
        for label, (fact_ids, vals) in find_metric_conflicts(profile).items():
            findings.append(
                ProfileAuditFinding(
                    code="CROSS_SLOT_METRIC_CONFLICT",
                    severity="warning",
                    target_id=label,
                    message=(
                        f"Противоречивые значения метрики '{label}' в фактах "
                        f"{fact_ids}: {vals}."
                    ),
                    recommendation="Приведите счётчики и рейтинги к одному актуальному значению во всех резюме (рубрика consistency LLM-судьи).",
                )
            )

        # 6. Подтверждённые навыки (hh_test / gosuslugi_skill)
        verified_badges = [
            vs
            for vs in profile.verified_skills
            if vs.source in {VerificationLevel.HH_TEST, VerificationLevel.GOSUSLUGI_SKILL}
        ]
        if not verified_badges:
            findings.append(
                ProfileAuditFinding(
                    code="MISSING_VERIFIED_SKILLS",
                    severity="info",
                    target_id=profile.candidate_id,
                    message="Нет подтверждённых навыков через тесты hh.ru или платформу Минцифры на Госуслугах.",
                    recommendation="Пройдите бесплатные тесты Python/SQL/Linux, чтобы получить фильтруемую отметку 'Есть подтверждённые навыки'.",
                )
            )

        return findings
