"""Детерминированное объединение нескольких резюме в единый Master Fact Ledger (задача D2).

Сливает 2+ профиля кандидата без потери ролевых слотов, дедуплицирует `evidence_facts`,
объединяет совпадающие места работы `(company, role_title, start_date, end_date)` и явно
подсвечивает конфликты дат по одной и той же позиции вместо скрытого перезаписывания.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from hh_agent.domain.models import (
    CandidateProfile,
    EvidenceFact,
    ExperienceVariant,
    ResumeSlot,
    VerificationLevel,
    VerifiedSkill,
    utc_now,
)

from .pii import PIIRedactor

_VERIFICATION_RANK: dict[VerificationLevel, int] = {
    VerificationLevel.SELF_DECLARED: 0,
    VerificationLevel.GITHUB_PUBLIC: 1,
    VerificationLevel.HH_TEST: 2,
    VerificationLevel.GOSUSLUGI_SKILL: 3,
    VerificationLevel.ETK_VERIFIED: 4,
}


def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text or "").split())


def _norm_key(text: str) -> str:
    return _norm(text).casefold()


@dataclass(frozen=True)
class DateConflict:
    company: str
    role_title: str
    periods: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class MergeResult:
    merged_profile: CandidateProfile
    sources_count: int
    slots_before: int
    slots_after: int
    facts_before: int
    facts_after: int
    duplicates_merged: int
    variants_before: int
    variants_after: int
    date_conflicts: tuple[DateConflict, ...]

    def summary_dict(self, *, redact_pii: bool = True) -> dict[str, Any]:
        redactor = PIIRedactor([self.merged_profile.full_name]) if redact_pii else None

        def clean(val: str) -> str:
            return redactor.redact(val).text if redactor is not None else val

        return {
            "sources_count": self.sources_count,
            "slots_before": self.slots_before,
            "slots_after": self.slots_after,
            "slot_titles": [clean(s.title) for s in self.merged_profile.resume_slots],
            "facts_before": self.facts_before,
            "facts_after": self.facts_after,
            "duplicates_merged": self.duplicates_merged,
            "variants_before": self.variants_before,
            "variants_after": self.variants_after,
            "date_conflicts_count": len(self.date_conflicts),
            "date_conflicts": [
                {
                    "company": clean(dc.company),
                    "role_title": clean(dc.role_title),
                    "periods": [{"start": s, "end": e} for s, e in dc.periods],
                }
                for dc in self.date_conflicts
            ],
        }


def merge_candidate_profiles(
    profiles: Sequence[CandidateProfile],
    *,
    candidate_id: str | None = None,
    prefer_latest_contacts: bool = True,
    now: datetime | None = None,
) -> MergeResult:
    """Объединяет несколько профилей в единый `CandidateProfile` строго без фабрикации."""
    if not profiles:
        raise ValueError("Передайте хотя бы один профиль для объединения.")

    ref_now = now or utc_now()
    ordered = list(profiles)
    contact_order = list(reversed(ordered)) if prefer_latest_contacts else ordered

    def pick_str(attr: str) -> str:
        for p in contact_order:
            val = _norm(str(getattr(p, attr, "") or ""))
            if val:
                return val
        return ""

    chosen_id = _norm(candidate_id or "") or pick_str("candidate_id") or "cand_merged_001"
    full_name = pick_str("full_name")
    email = pick_str("email")
    phone = pick_str("phone")
    telegram = pick_str("telegram")
    city = pick_str("city") or "Москва"
    metro = pick_str("metro")
    education = pick_str("education")
    total_years = max((p.total_years_experience for p in ordered), default=0.0)
    gosuslugi = any(p.gosuslugi_verified for p in ordered)

    # 1. Верифицированные навыки: сохраняем наивысший статус подтверждения
    vskills_map: dict[str, VerifiedSkill] = {}
    for p in ordered:
        for vs in p.verified_skills:
            k = _norm_key(vs.skill)
            if not k:
                continue
            prev = vskills_map.get(k)
            if prev is None or _VERIFICATION_RANK.get(vs.source, 0) > _VERIFICATION_RANK.get(prev.source, 0):
                vskills_map[k] = VerifiedSkill(skill=_norm(vs.skill), source=vs.source)

    # 2. Опыт работы: склеиваем точные совпадения (company, role, start, end),
    # а при расхождении дат по одной паре (company, role) сохраняем оба варианта и фиксируем конфликт
    variants_before = sum(len(p.experience_variants) for p in ordered)
    variant_key_to_id: dict[tuple[str, str, str, str, bool], str] = {}
    old_var_to_new: dict[tuple[int, str], str] = {}
    merged_variants: list[ExperienceVariant] = []
    periods_by_company_role: dict[tuple[str, str], set[tuple[str, str]]] = {}
    display_company_role: dict[tuple[str, str], tuple[str, str]] = {}

    for p_idx, p in enumerate(ordered):
        for ev in p.experience_variants:
            comp_clean = _norm(ev.company)
            role_clean = _norm(ev.role_title)
            start_clean = _norm(ev.start_date)
            end_clean = _norm(ev.end_date or "")
            cr_key = (comp_clean.casefold(), role_clean.casefold())
            if comp_clean and role_clean:
                periods_by_company_role.setdefault(cr_key, set()).add((start_clean, end_clean))
                display_company_role.setdefault(cr_key, (comp_clean, role_clean))
            full_key = (
                comp_clean.casefold(),
                role_clean.casefold(),
                start_clean.casefold(),
                end_clean.casefold(),
                bool(ev.is_own_project),
            )
            existing_vid = variant_key_to_id.get(full_key)
            if existing_vid is None:
                existing_vid = f"exp_m_{len(merged_variants) + 1:02d}"
                variant_key_to_id[full_key] = existing_vid
                merged_variants.append(
                    ExperienceVariant(
                        variant_id=existing_vid,
                        company=comp_clean,
                        role_title=role_clean,
                        version_label=_norm(ev.version_label) or f"merged_{p_idx + 1}",
                        start_date=start_clean,
                        end_date=end_clean or None,
                        is_own_project=ev.is_own_project,
                    )
                )
            old_var_to_new[(p_idx, ev.variant_id)] = existing_vid

    if not merged_variants:
        fallback_vid = "exp_m_01"
        merged_variants.append(
            ExperienceVariant(
                variant_id=fallback_vid,
                company="",
                role_title=pick_str("full_name") or "Опыт кандидата",
                version_label="merged_default",
                start_date="",
                end_date=None,
                is_own_project=False,
            )
        )

    conflicts: list[DateConflict] = []
    for cr_key in sorted(periods_by_company_role):
        periods = sorted(periods_by_company_role[cr_key])
        if len(periods) > 1:
            comp_disp, role_disp = display_company_role[cr_key]
            conflicts.append(
                DateConflict(
                    company=comp_disp,
                    role_title=role_disp,
                    periods=tuple(periods),
                )
            )

    # 3. Master Fact Ledger: дедупликация по каноническому тексту `exact_claim`
    facts_before = sum(len(p.evidence_facts) for p in ordered)
    facts_by_claim: dict[str, EvidenceFact] = {}
    claim_order: list[str] = []

    for p_idx, p in enumerate(ordered):
        for fact in p.evidence_facts:
            claim_clean = _norm(fact.exact_claim)
            if not claim_clean:
                continue
            claim_key = claim_clean.casefold()
            mapped_vid = old_var_to_new.get(
                (p_idx, fact.experience_variant_id),
                merged_variants[0].variant_id,
            )
            prev_fact = facts_by_claim.get(claim_key)
            if prev_fact is None:
                claim_order.append(claim_key)
                facts_by_claim[claim_key] = EvidenceFact(
                    fact_id=f"fact_m_{len(claim_order):03d}",
                    experience_variant_id=mapped_vid,
                    category=_norm(fact.category) or "experience",
                    exact_claim=claim_clean,
                    personal_role=_norm(fact.personal_role),
                    skills=tuple(dict.fromkeys(_norm(s) for s in fact.skills if _norm(s))),
                    years_of_experience=fact.years_of_experience,
                    verification_status=fact.verification_status,
                )
            else:
                merged_skills = tuple(
                    dict.fromkeys([*prev_fact.skills, *(_norm(s) for s in fact.skills if _norm(s))])
                )
                better_verif = (
                    fact.verification_status
                    if _VERIFICATION_RANK.get(fact.verification_status, 0)
                    > _VERIFICATION_RANK.get(prev_fact.verification_status, 0)
                    else prev_fact.verification_status
                )
                role_val = prev_fact.personal_role or _norm(fact.personal_role)
                years_val = max(float(prev_fact.years_of_experience or 0.0), float(fact.years_of_experience or 0.0))
                facts_by_claim[claim_key] = EvidenceFact(
                    fact_id=prev_fact.fact_id,
                    experience_variant_id=prev_fact.experience_variant_id,
                    category=prev_fact.category,
                    exact_claim=prev_fact.exact_claim,
                    personal_role=role_val,
                    skills=merged_skills,
                    years_of_experience=years_val,
                    verification_status=better_verif,
                )

    merged_facts = tuple(facts_by_claim[k] for k in claim_order)
    duplicates_merged = max(0, facts_before - len(merged_facts))

    # 4. Слоты резюме: сохраняем отдельные ролевые слоты, объединяя одноимённые
    slots_before = sum(len(p.resume_slots) for p in ordered)
    slots_by_title: dict[tuple[str, str], ResumeSlot] = {}
    slot_order: list[tuple[str, str]] = []
    all_var_ids = tuple(v.variant_id for v in merged_variants)

    for p_idx, p in enumerate(ordered):
        for s in p.resume_slots:
            title_clean = _norm(s.title) or "Специалист"
            prof_clean = _norm(s.professional_role) or title_clean
            s_key = (title_clean.casefold(), prof_clean.casefold())
            mapped_vids = tuple(
                dict.fromkeys(
                    old_var_to_new.get((p_idx, vid), all_var_ids[0])
                    for vid in s.experience_variant_ids
                )
            ) or all_var_ids
            clean_skills = tuple(dict.fromkeys(_norm(k) for k in s.key_skills if _norm(k)))
            prev_slot = slots_by_title.get(s_key)
            if prev_slot is None:
                slot_order.append(s_key)
                slots_by_title[s_key] = ResumeSlot(
                    resume_id=f"slot_m_{len(slot_order):02d}",
                    title=title_clean,
                    professional_role=prof_clean,
                    visible_to_all=s.visible_to_all,
                    experience_variant_ids=mapped_vids,
                    key_skills=clean_skills,
                    work_format=s.work_format,
                    desired_salary_rub=s.desired_salary_rub,
                    updated_at=s.updated_at or ref_now,
                )
            else:
                united_vids = tuple(dict.fromkeys([*prev_slot.experience_variant_ids, *mapped_vids]))
                united_skills = tuple(dict.fromkeys([*prev_slot.key_skills, *clean_skills]))
                latest_dt = max(prev_slot.updated_at, s.updated_at)
                desired_sal = s.desired_salary_rub if prefer_latest_contacts and s.desired_salary_rub else (
                    prev_slot.desired_salary_rub or s.desired_salary_rub
                )
                slots_by_title[s_key] = ResumeSlot(
                    resume_id=prev_slot.resume_id,
                    title=prev_slot.title,
                    professional_role=prev_slot.professional_role,
                    visible_to_all=prev_slot.visible_to_all or s.visible_to_all,
                    experience_variant_ids=united_vids,
                    key_skills=united_skills,
                    work_format=prev_slot.work_format,
                    desired_salary_rub=desired_sal,
                    updated_at=latest_dt,
                )

    merged_slots = tuple(slots_by_title[k] for k in slot_order)
    merged_profile = CandidateProfile(
        candidate_id=chosen_id,
        full_name=full_name,
        email=email,
        phone=phone,
        telegram=telegram,
        city=city,
        metro=metro,
        education=education,
        total_years_experience=total_years,
        gosuslugi_verified=gosuslugi,
        verified_skills=tuple(vskills_map.values()),
        experience_variants=tuple(merged_variants),
        resume_slots=merged_slots,
        evidence_facts=merged_facts,
    )

    return MergeResult(
        merged_profile=merged_profile,
        sources_count=len(ordered),
        slots_before=slots_before,
        slots_after=len(merged_slots),
        facts_before=facts_before,
        facts_after=len(merged_facts),
        duplicates_merged=duplicates_merged,
        variants_before=variants_before,
        variants_after=len(merged_variants),
        date_conflicts=tuple(conflicts),
    )
