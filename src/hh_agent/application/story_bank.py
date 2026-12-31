"""Накопительный банк STAR+R историй (career-ops Story Bank) без фабрикации фактов."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from hh_agent.domain.models import (
    ApplicationRecord,
    ApplicationState,
    CandidateProfile,
    EvidenceFact,
    VerificationLevel,
)

from .claim_verifier import ClaimVerifier
from .pii import PIIRedactor
from .scoring import tokenize_tech

_POST_SUBMIT_STATES = frozenset(
    {
        ApplicationState.SUBMITTED,
        ApplicationState.VIEWED,
        ApplicationState.CHAT_AI_FOLLOWUP,
        ApplicationState.INVITED,
    }
)


@dataclass(frozen=True)
class Story:
    story_id: str
    fact_ids: tuple[str, ...]
    star_components: dict[str, str]
    reflection: str
    sources: tuple[str, ...]
    usage_count: int = 0
    skills: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "story_id": self.story_id,
            "fact_ids": list(self.fact_ids),
            "star_components": dict(self.star_components),
            "reflection": self.reflection,
            "sources": list(self.sources),
            "usage_count": self.usage_count,
            "skills": list(self.skills),
        }


def _story_id(fact_ids: tuple[str, ...]) -> str:
    digest = hashlib.sha256("|".join(sorted(fact_ids)).encode("utf-8")).hexdigest()[:12]
    return f"story_{digest}"


def _build_star_components(facts: Sequence[EvidenceFact], reflection: str) -> dict[str, str]:
    primary = facts[0]
    action_parts = [f.exact_claim.strip() for f in facts if f.exact_claim.strip()]
    role_text = primary.personal_role.strip() or "Индивидуальный вклад в рамках указанного опыта"
    skill_text = ", ".join(dict.fromkeys(s for f in facts for s in f.skills if s.strip()))
    situation = f"Контекст ({primary.category}): {skill_text or role_text}."
    task = f"Личная роль: {role_text}."
    action = " ".join(action_parts)
    result = primary.exact_claim.strip()
    refl = reflection.strip() or "Указать вывод, ограничение решения и что изменили бы при повторе."
    return {
        "situation": situation,
        "task": task,
        "action": action,
        "result": result,
        "reflection": refl,
    }


def _scrub_pii(text: str, profile: CandidateProfile) -> str:
    cleaned = text
    for secret in (profile.full_name, profile.email, profile.phone, profile.telegram):
        if secret.strip():
            cleaned = cleaned.replace(secret.strip(), "[redacted]")
    return PIIRedactor(extra_names=(profile.full_name,) if profile.full_name else ()).redact(cleaned).text


class StoryBank:
    """Накапливает 5–10 мастер-историй из подтверждённых фактов отправленных откликов."""

    def __init__(self, stories: Sequence[Story] = ()) -> None:
        self.stories: list[Story] = list(stories)

    def add_story(
        self,
        profile: CandidateProfile,
        fact_ids: Sequence[str],
        *,
        reflection: str = "",
        require_verified: bool = True,
    ) -> Story:
        cleaned_ids = tuple(dict.fromkeys(fid.strip() for fid in fact_ids if fid.strip()))
        if not cleaned_ids:
            raise ValueError("EMPTY_FACT_IDS")
        fact_map = {f.fact_id: f for f in profile.evidence_facts}
        resolved: list[EvidenceFact] = []
        for fid in cleaned_ids:
            if fid not in fact_map:
                raise ValueError(f"UNKNOWN_FACT_ID:{fid}")
            resolved.append(fact_map[fid])
        if require_verified and all(f.verification_status is VerificationLevel.SELF_DECLARED for f in resolved):
            raise ValueError("SELF_DECLARED_FACT_REJECTED")

        sid = _story_id(cleaned_ids)
        for existing in self.stories:
            if existing.story_id == sid:
                return existing

        sources = tuple(sorted({f.verification_status.value for f in resolved}))
        skills = tuple(sorted({s for f in resolved for s in f.skills if s.strip()}))
        star = _build_star_components(resolved, reflection)
        story = Story(
            story_id=sid,
            fact_ids=cleaned_ids,
            star_components=star,
            reflection=star["reflection"],
            sources=sources,
            usage_count=0,
            skills=skills,
        )
        self.stories.append(story)
        return story

    def extract_from_applications(
        self,
        records: Sequence[ApplicationRecord],
        profile: CandidateProfile,
        *,
        require_verified: bool = False,
        max_stories: int = 10,
    ) -> list[Story]:
        """Извлекает истории из отправленных откликов (>= 1 история на каждые 3 SUBMITTED при наличии фактов)."""
        if max_stories < 1:
            raise ValueError("max_stories must be >= 1")
        submitted = [rec for rec in records if rec.state in _POST_SUBMIT_STATES]
        if not submitted or not profile.evidence_facts:
            return []

        eligible_facts = [
            f
            for f in profile.evidence_facts
            if (not require_verified or f.verification_status is not VerificationLevel.SELF_DECLARED)
        ]
        if not eligible_facts:
            return []

        target_min = min(max_stories, max(1, (len(submitted) + 2) // 3))
        added: list[Story] = []
        seen_ids = {s.story_id for s in self.stories}

        def _try_add(fids: tuple[str, ...]) -> None:
            sid = _story_id(fids)
            if sid in seen_ids or len(self.stories) >= max_stories:
                return
            story = self.add_story(profile, fids, require_verified=require_verified)
            seen_ids.add(story.story_id)
            added.append(story)

        # Сначала по слотам отправленных откликов, затем по отдельным фактам и парам.
        for rec in submitted:
            slot_facts: list[EvidenceFact] = []
            if rec.resume_id:
                try:
                    slot = profile.get_slot(rec.resume_id)
                    slot_facts = [
                        f
                        for f in profile.facts_for_slot(slot)
                        if (not require_verified or f.verification_status is not VerificationLevel.SELF_DECLARED)
                    ]
                except KeyError:
                    slot_facts = []
            pool = slot_facts or eligible_facts
            for fact in pool:
                _try_add((fact.fact_id,))
                if len(self.stories) >= max_stories:
                    return added

        if len(self.stories) < target_min:
            for fact in eligible_facts:
                _try_add((fact.fact_id,))
                if len(self.stories) >= max_stories:
                    break
        if len(self.stories) < target_min and len(eligible_facts) >= 2:
            for idx in range(len(eligible_facts)):
                for jdx in range(idx + 1, len(eligible_facts)):
                    _try_add((eligible_facts[idx].fact_id, eligible_facts[jdx].fact_id))
                    if len(self.stories) >= max(target_min, 0) or len(self.stories) >= max_stories:
                        return added
        return added

    def select_stories_for_question(self, question: str, n: int = 3) -> list[Story]:
        if n <= 0 or not self.stories:
            return []
        q_tokens = set(tokenize_tech(question))
        scored: list[tuple[int, int, str, Story]] = []
        for story in self.stories:
            body = " ".join(
                [
                    *story.skills,
                    story.star_components.get("situation", ""),
                    story.star_components.get("action", ""),
                    story.star_components.get("task", ""),
                ]
            )
            s_tokens = set(tokenize_tech(body))
            overlap = len(q_tokens & s_tokens) if q_tokens else 0
            scored.append((-overlap, story.usage_count, story.story_id, story))
        scored.sort(key=lambda row: (row[0], row[1], row[2]))
        return [row[3] for row in scored[:n]]

    def adapt_story(
        self,
        story: Story,
        question: str,
        profile: CandidateProfile,
        *,
        extra_text: str = "",
    ) -> dict[str, Any]:
        """Адаптирует историю под вопрос строго в пределах story.fact_ids (Zero-Fabrication)."""
        allowed_ids = set(story.fact_ids)
        story_facts = [f for f in profile.evidence_facts if f.fact_id in allowed_ids]
        if not story_facts or len(story_facts) != len(allowed_ids):
            raise ValueError("STORY_FACTS_MISSING_IN_PROFILE")

        base_body = " ".join(f.exact_claim.strip() for f in story_facts if f.exact_claim.strip())
        candidate_text = f"{base_body} {extra_text.strip()}".strip() if extra_text.strip() else base_body
        check = ClaimVerifier().verify(candidate_text, story_facts)
        if not check.passed:
            raise ValueError(f"STORY_ADAPTATION_UNGROUNDED:{','.join(check.issues)}")

        clean_draft = _scrub_pii(candidate_text, profile)
        clean_star = {k: _scrub_pii(v, profile) for k, v in story.star_components.items()}
        for idx, existing in enumerate(self.stories):
            if existing.story_id == story.story_id:
                self.stories[idx] = Story(
                    story_id=existing.story_id,
                    fact_ids=existing.fact_ids,
                    star_components=existing.star_components,
                    reflection=existing.reflection,
                    sources=existing.sources,
                    usage_count=existing.usage_count + 1,
                    skills=existing.skills,
                )
                break
        return {
            "story_id": story.story_id,
            "question": question.strip(),
            "fact_ids": list(story.fact_ids),
            "sources": list(story.sources),
            "star_components": clean_star,
            "reflection": clean_star.get("reflection", ""),
            "draft_text": clean_draft,
            "draft_only": True,
            "claim_verified": True,
            "zero_pii": True,
        }
