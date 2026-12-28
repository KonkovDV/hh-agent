"""Локальный разбор требований вакансии и поиск цитат в резюме."""

from __future__ import annotations

import re

from hh_agent.domain.models import (
    CandidateProfile,
    CriterionEvaluation,
    EvidenceFact,
    ResumeSlot,
    Vacancy,
    VacancyRequirement,
    Verdict,
)

from .cover_letter import generate_cover_letter as render_local_letter
from .mirror_judge import evaluate_tenure
from .nlp_guard import extract_positive_tech_terms
from .scoring import KNOWN_TECH_TERMS, SYNONYM_MAP, canonicalize_skill_phrase, tokenize_tech

YEARS_RE = re.compile(r"от\s*(\d+(?:[.,]\d+)?)\s*(?:лет|года|год)", re.IGNORECASE)


class LocalHeuristicLLMProvider:
    """Разбор без сетевых запросов."""

    def extract_requirements(self, vacancy: Vacancy) -> list[VacancyRequirement]:
        requirements: list[VacancyRequirement] = []
        desc = vacancy.description
        lower = desc.lower()

        # 1. Проверка жёсткого порога по стажу (cutoff)
        years_match = YEARS_RE.search(desc)
        if years_match:
            years = float(years_match.group(1).replace(",", "."))
            requirements.append(
                VacancyRequirement(
                    criterion_id="req_years",
                    text=f"Опыт работы от {years:g} лет",
                    is_mandatory=True,
                    is_cutoff=True,
                    min_years=years,
                )
            )

        # 2. Высшее образование (cutoff)
        if "высшее" in lower:
            requirements.append(
                VacancyRequirement(
                    criterion_id="req_edu",
                    text="Высшее техническое образование",
                    is_mandatory=True,
                    is_cutoff=True,
                )
            )

        # 3. Очный формат в другом городе (cutoff)
        if vacancy.work_format.lower() == "office" and vacancy.area:
            requirements.append(
                VacancyRequirement(
                    criterion_id="req_office_city",
                    text=f"Очный формат работы в городе {vacancy.area}",
                    is_mandatory=True,
                    is_cutoff=True,
                )
            )

        # 4. Делим описание на обязательную и желательную части
        desirable_text = ""
        mandatory_text = desc
        if "желательно:" in lower:
            idx = lower.index("желательно:")
            mandatory_text = desc[:idx]
            desirable_text = desc[idx:]

        mand_tokens = extract_positive_tech_terms(mandatory_text, KNOWN_TECH_TERMS, SYNONYM_MAP)
        des_tokens = extract_positive_tech_terms(desirable_text, KNOWN_TECH_TERMS, SYNONYM_MAP) - mand_tokens

        # Добавляем key_skills в обязательные, если они не попали в желательные
        skill_tokens_added: set[str] = set()
        for skill in vacancy.key_skills:
            st = canonicalize_skill_phrase(skill)
            tech = st & KNOWN_TECH_TERMS
            target = tech if tech else st
            if not target:
                continue
            key = ",".join(sorted(target))
            if key in skill_tokens_added:
                continue
            skill_tokens_added.add(key)
            is_des = bool(tech) and tech.issubset(des_tokens)
            requirements.append(
                VacancyRequirement(
                    criterion_id=f"req_skill_{len(requirements) + 1}",
                    text=skill,
                    is_mandatory=not is_des,
                    is_cutoff=False,
                    required_skills=tuple(sorted(target)),
                )
            )

        # Добавляем важные тех-навыки из описания, которых не было в key_skills
        existing_tech: set[str] = set()
        for req in requirements:
            existing_tech.update(req.required_skills)

        for tech_name in sorted(mand_tokens - existing_tech):
            requirements.append(
                VacancyRequirement(
                    criterion_id=f"req_mand_{tech_name}",
                    text=f"Практический опыт с {tech_name}",
                    is_mandatory=True,
                    is_cutoff=False,
                    required_skills=(tech_name,),
                )
            )
        for tech_name in sorted(des_tokens - existing_tech):
            requirements.append(
                VacancyRequirement(
                    criterion_id=f"req_des_{tech_name}",
                    text=f"Желателен опыт с {tech_name}",
                    is_mandatory=False,
                    is_cutoff=False,
                    required_skills=(tech_name,),
                )
            )

        return requirements

    def evaluate_criterion(
        self,
        requirement: VacancyRequirement,
        facts: list[EvidenceFact],
        slot: ResumeSlot,
        profile: CandidateProfile,
    ) -> CriterionEvaluation:
        _ = slot

        if requirement.min_years is not None:
            return evaluate_tenure(requirement, profile)

        # Порог по высшему образованию
        if "высшее" in requirement.text.lower():
            edu_fact = next((f for f in facts if "высшее" in f.exact_claim.lower()), None)
            if edu_fact:
                return CriterionEvaluation(
                    criterion_id=requirement.criterion_id,
                    criterion_text=requirement.text,
                    is_mandatory=requirement.is_mandatory,
                    is_cutoff=requirement.is_cutoff,
                    verdict=Verdict.YES,
                    source="resume",
                    cited_fact_ids=(edu_fact.fact_id,),
                    verbatim_quote=edu_fact.exact_claim,
                    reasoning="Высшее образование подтверждено текстом факта.",
                )

        # Порог по очному формату в городе
        if "очный формат" in requirement.text.lower():
            cond_fact = next((f for f in facts if f.category == "conditions"), None)
            city_ok = profile.city.strip().lower() in requirement.text.lower()
            if city_ok and cond_fact:
                return CriterionEvaluation(
                    criterion_id=requirement.criterion_id,
                    criterion_text=requirement.text,
                    is_mandatory=requirement.is_mandatory,
                    is_cutoff=requirement.is_cutoff,
                    verdict=Verdict.YES,
                    source="resume",
                    cited_fact_ids=(cond_fact.fact_id,),
                    verbatim_quote=cond_fact.exact_claim,
                    reasoning="Город и очный формат совпадают.",
                )
            return CriterionEvaluation(
                criterion_id=requirement.criterion_id,
                criterion_text=requirement.text,
                is_mandatory=requirement.is_mandatory,
                is_cutoff=requirement.is_cutoff,
                verdict=Verdict.NO,
                source="resume",
                cited_fact_ids=(),
                verbatim_quote="",
                reasoning="Город очной работы не совпадает с локацией кандидата.",
            )

        # Обычные технические требования и навыки (приоритет доменным фактам над образованием/условиями)
        req_tokens = set(requirement.required_skills) or canonicalize_skill_phrase(requirement.text)
        best_fact: EvidenceFact | None = None
        best_key: tuple[int, int, int] = (0, 0, 0)
        for fact in facts:
            claim_tokens = set(tokenize_tech(fact.exact_claim))
            meta_tokens = set(claim_tokens)
            for skill in fact.skills:
                meta_tokens.update(canonicalize_skill_phrase(skill))
            claim_hit = len(req_tokens & claim_tokens)
            meta_hit = len(req_tokens & meta_tokens)
            domain_priority = 1 if fact.category not in {"education", "conditions"} else 0
            key = (meta_hit, claim_hit, domain_priority)
            if meta_hit > 0 and key > best_key:
                best_key = key
                best_fact = fact

        best_overlap = best_key[0]
        if best_fact is None or best_overlap == 0:
            # Cross-slot fallback только для желательных критериев (честный PARTIALLY + Proactive Chat Kit)
            if not requirement.is_mandatory:
                cross = next(
                    (
                        f
                        for f in profile.evidence_facts
                        if req_tokens
                        & (set(tokenize_tech(f.exact_claim)) | {s.lower() for s in f.skills})
                    ),
                    None,
                )
                if cross is not None:
                    return CriterionEvaluation(
                        criterion_id=requirement.criterion_id,
                        criterion_text=requirement.text,
                        is_mandatory=requirement.is_mandatory,
                        is_cutoff=requirement.is_cutoff,
                        verdict=Verdict.PARTIALLY,
                        source="resume",
                        cited_fact_ids=(cross.fact_id,),
                        verbatim_quote=cross.exact_claim,
                        reasoning="Есть смежный опыт в другом резюме профиля (стоит уточнить в чате).",
                    )
            return CriterionEvaluation(
                criterion_id=requirement.criterion_id,
                criterion_text=requirement.text,
                is_mandatory=requirement.is_mandatory,
                is_cutoff=requirement.is_cutoff,
                verdict=Verdict.NO,
                source="resume",
                cited_fact_ids=(),
                verbatim_quote="",
                reasoning="Подтверждающий факт не найден в выбранном слоте резюме.",
            )

        # Если требование упоминает kubernetes и в факте есть ограничение "без самостоятельного" -> PARTIALLY
        lower_claim = best_fact.exact_claim.lower()
        partial = (
            best_overlap < len(req_tokens)
            or "без самостоятельного" in lower_claim
            or "тестовые сервисы" in lower_claim
        )
        verdict = Verdict.PARTIALLY if partial else Verdict.YES
        return CriterionEvaluation(
            criterion_id=requirement.criterion_id,
            criterion_text=requirement.text,
            is_mandatory=requirement.is_mandatory,
            is_cutoff=requirement.is_cutoff,
            verdict=verdict,
            source="resume",
            cited_fact_ids=(best_fact.fact_id,),
            verbatim_quote=best_fact.exact_claim,
            reasoning="Совпадение подтверждено дословной цитатой факта.",
        )

    generate_cover_letter = staticmethod(render_local_letter)

    def generate_chat_reply(self, question: str, relevant_facts: list[EvidenceFact]) -> str:
        _ = question
        parts = []
        for fact in relevant_facts[:2]:
            role = f" Личная роль: {fact.personal_role}" if fact.personal_role else ""
            parts.append(f"{fact.exact_claim}{role}")
        return " ".join(parts)
