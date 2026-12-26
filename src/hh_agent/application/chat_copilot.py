"""EmployerChatCoPilot: быстрый и честный ответ на вопросы ИИ-помощника hh.ru в чате."""

from __future__ import annotations

import re
from typing import Any

from hh_agent.domain.models import CandidateProfile, ChatDraftReply, ChatQuestion, EvidenceFact
from hh_agent.domain.ports import LLMProviderPort

from .claim_verifier import ClaimVerifier, OutputLeakGuard
from .scoring import canonicalize_skill_phrase, tokenize_tech

SENSITIVE_TOPIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("SALARY_NEGOTIATION", re.compile(r"\b(зарплат|оклад|вилк|деньги|доход|net|gross|ожидания по зп)\w*", re.IGNORECASE)),
    ("START_DATE", re.compile(r"\b(когда.*выйт|дата выхода|уведомлен|отработк)\w*", re.IGNORECASE)),
    ("LEGAL_OR_TEST", re.compile(r"\b(гражданств|договор|самозан|ип\b|тестовое|полиграф|военный билет)\w*", re.IGNORECASE)),
    ("SCHEDULE_NEGOTIATION", re.compile(r"\b(переезд|релокац|командировк|ночные смены|переработк)\w*", re.IGNORECASE)),
)


class EmployerChatCoPilot:
    """Формирует цитируемые ответы из Fact Graph либо эскалирует человеку.

    Поддерживает базу разъяснений (паттерн KonkovDV/Svod), независимую верификацию
    пересказов `ClaimVerifier` и фильтр утечек `OutputLeakGuard` (KonkovDV/Poruchenie).
    """

    def __init__(
        self,
        llm: LLMProviderPort,
        min_fact_overlap: int = 1,
        *,
        clarification_repo: Any | None = None,
        claim_verifier: ClaimVerifier | None = None,
        leak_guard: OutputLeakGuard | None = None,
    ) -> None:
        self.llm = llm
        self.min_fact_overlap = min_fact_overlap
        self.clarification_repo = clarification_repo
        self.claim_verifier = claim_verifier
        self.leak_guard = leak_guard

    def draft_reply(self, question: ChatQuestion, profile: CandidateProfile) -> ChatDraftReply:
        for reason, pattern in SENSITIVE_TOPIC_PATTERNS:
            if pattern.search(question.text):
                return ChatDraftReply(
                    reply_text="",
                    cited_fact_ids=[],
                    needs_human_escalation=True,
                    escalation_reason=f"SENSITIVE_TOPIC:{reason}",
                    sla_minutes=60,
                )

        q_tokens = set(tokenize_tech(question.text))
        scored: list[tuple[int, float, EvidenceFact]] = []
        for fact in profile.evidence_facts:
            f_tokens = set(tokenize_tech(f"{fact.exact_claim} {fact.personal_role}"))
            for skill in fact.skills:
                f_tokens.update(canonicalize_skill_phrase(skill))
            overlap = q_tokens & f_tokens
            if overlap:
                score = len(overlap) / max(1, len(q_tokens))
                scored.append((len(overlap), score, fact))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        relevant = [item[2] for item in scored[:2] if item[0] >= self.min_fact_overlap]

        if not relevant:
            # Svod self-enriching loop: если кандидат уже разъяснил вопрос раньше, используем сохранённый ответ.
            if self.clarification_repo is not None:
                found = self.clarification_repo.find_clarification(question.text)
                if found is not None:
                    cid, ans = found
                    reply_text = ans
                    if self.leak_guard is not None:
                        guard_res = self.leak_guard.inspect(reply_text)
                        if not guard_res.clean:
                            reply_text = guard_res.sanitized_text
                    return ChatDraftReply(
                        reply_text=reply_text,
                        cited_fact_ids=[f"clarification:{cid}"],
                        needs_human_escalation=False,
                        escalation_reason=None,
                        sla_minutes=15,
                    )
            return ChatDraftReply(
                reply_text="",
                cited_fact_ids=[],
                needs_human_escalation=True,
                escalation_reason="NO_VERIFIED_FACT_FOUND",
                sla_minutes=30,
            )

        reply = self.llm.generate_chat_reply(question.text, relevant)
        if self.claim_verifier is not None:
            checked = self.claim_verifier.verify(reply, relevant)
            reply = checked.safe_text
        if self.leak_guard is not None:
            guarded = self.leak_guard.inspect(reply)
            if not guarded.clean:
                reply = guarded.sanitized_text
        return ChatDraftReply(
            reply_text=reply,
            cited_fact_ids=[f.fact_id for f in relevant],
            needs_human_escalation=False,
            escalation_reason=None,
            sla_minutes=15,
        )
