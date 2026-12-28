"""Локальный разбор требований вакансии и поиск цитат в резюме."""

from __future__ import annotations

from hh_agent.domain.models import (
    CandidateProfile,
    CriterionEvaluation,
    EvidenceFact,
    ResumeSlot,
    VacancyRequirement,
    Verdict,
)

from .cover_letter import generate_cover_letter as render_local_letter
from .qualifications import check_qualification
from .requirements import extract_requirements
from .scoring import canonicalize_skill_phrase, tokenize_tech


class LocalHeuristicLLMProvider:
    """Разбор без сетевых запросов."""

    extract_requirements = staticmethod(extract_requirements)

    def evaluate_criterion(
        self,
        requirement: VacancyRequirement,
        facts: list[EvidenceFact],
        slot: ResumeSlot,
        profile: CandidateProfile,
    ) -> CriterionEvaluation:
        checked = check_qualification(requirement, facts, slot, profile)
        if checked is not None:
            return checked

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
