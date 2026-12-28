"""Клиент OpenAI-совместимых API и совместимый импорт локального обработчика."""

from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from typing import Any

from hh_agent.application.cover_letter import generate_cover_letter as render_local_letter
from hh_agent.application.local_heuristics import LocalHeuristicLLMProvider as LocalHeuristicLLMProvider
from hh_agent.application.pii import PIIRedactor
from hh_agent.application.qualifications import check_qualification
from hh_agent.domain.errors import LLMParseError
from hh_agent.domain.models import (
    CandidateProfile,
    CriterionEvaluation,
    EvidenceFact,
    ResumeSlot,
    Vacancy,
    VacancyRequirement,
    Verdict,
)
from hh_agent.safety.url_guard import ensure_safe_url


def extract_json_object(raw: str, required_keys: tuple[str, ...] = ()) -> dict[str, Any]:
    """Терпимо извлекает первый валидный JSON-объект из прозы или markdown-блоков LLM."""
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(raw):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(raw[idx:])
        except ValueError:
            continue
        if isinstance(obj, dict) and all(k in obj for k in required_keys):
            return obj
    raise LLMParseError("В ответе LLM отсутствует валидный JSON-объект с нужными ключами")


_VALID_REASONING_EFFORTS: frozenset[str] = frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})


class OpenAICompatibleLLMProvider:
    """Адаптер для OpenAI / OpenRouter / Ollama / vLLM с обязательным PIIRedactor (152-ФЗ)."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        redactor: PIIRedactor | None = None,
        timeout: int = 30,
        max_retries: int = 2,
        allow_private_url: bool = True,
        ru_cloud_only: bool = True,
        cache_repo: Any | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        self.base_url = ensure_safe_url(
            base_url,
            require_https=not allow_private_url,
            allow_private=allow_private_url,
            ru_cloud_only=ru_cloud_only,
            resolve_dns=False,
        )
        self.api_key = api_key
        self.model = model
        self.redactor = redactor or PIIRedactor()
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self.allow_private_url = allow_private_url
        self.ru_cloud_only = ru_cloud_only
        self.cache_repo = cache_repo
        clean_effort = reasoning_effort.strip().lower() if reasoning_effort and reasoning_effort.strip() else None
        if clean_effort is not None and clean_effort not in _VALID_REASONING_EFFORTS:
            raise ValueError(
                f"Недопустимое значение reasoning_effort={reasoning_effort!r}; "
                f"ожидается одно из {sorted(_VALID_REASONING_EFFORTS)}"
            )
        self.reasoning_effort = clean_effort
        self._fallback = LocalHeuristicLLMProvider()

    def _chat(self, system_prompt: str, user_prompt: str, known_names: Sequence[str] = ()) -> str:
        # Повторная проверка перед запросом (защита от DNS rebinding)
        safe_base = ensure_safe_url(
            self.base_url,
            require_https=not self.allow_private_url,
            allow_private=self.allow_private_url,
            ru_cloud_only=self.ru_cloud_only,
            resolve_dns=True,
        )
        safe = self.redactor.redact(user_prompt, known_names=list(known_names))

        # Правило hh.ru: «лучший запрос к LLM — не отправленный» (content-hash cache)
        cache_model = f"{self.model}:{self.reasoning_effort}" if self.reasoning_effort else self.model
        cache_key = hashlib.sha256(
            f"{cache_model}|{system_prompt}|{safe.text}".encode()
        ).hexdigest()
        if self.cache_repo is not None:
            cached = self.cache_repo.llm_cache_get(cache_key)
            if cached is not None:
                return self.redactor.restore(cached, safe.mapping)
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": safe.text},
            ],
        }
        if self.reasoning_effort is not None:
            payload["reasoning_effort"] = self.reasoning_effort
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body_bytes = json.dumps(payload).encode("utf-8")

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                f"{safe_base}/chat/completions",
                data=body_bytes,
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                content = data["choices"][0]["message"]["content"]
                if self.cache_repo is not None:
                    self.cache_repo.llm_cache_set(cache_key, self.model, content)
                return self.redactor.restore(content, safe.mapping)
            except (urllib.error.URLError, TimeoutError, KeyError, IndexError, json.JSONDecodeError) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 8))
        raise LLMParseError(f"LLM недоступен после {self.max_retries + 1} попыток: {type(last_exc).__name__}")

    def extract_requirements(self, vacancy: Vacancy) -> list[VacancyRequirement]:
        return self._fallback.extract_requirements(vacancy)

    def evaluate_criterion(
        self,
        requirement: VacancyRequirement,
        facts: list[EvidenceFact],
        slot: ResumeSlot,
        profile: CandidateProfile,
    ) -> CriterionEvaluation:
        """При ошибке разбора ответа модели применяет локальные правила."""
        checked = check_qualification(requirement, facts, slot, profile)
        if checked is not None:
            return checked
        facts_block = "\n".join(f"- [{f.fact_id}] {f.exact_claim}" for f in facts[:12])
        sys_p = (
            'Оцени критерий строго по фактам ниже. Верни только JSON: '
            '{"verdict":"yes|partially|no","fact_id":"...","verbatim_quote":"...","reasoning":"..."}.'
        )
        try:
            raw = self._chat(sys_p, f"Критерий: {requirement.text}\nФакты:\n{facts_block}", known_names=[profile.full_name])
            parsed = extract_json_object(raw, required_keys=("verdict",))
            verdict = Verdict(str(parsed["verdict"]).lower())
            fid = str(parsed.get("fact_id") or "")
            return CriterionEvaluation(
                criterion_id=requirement.criterion_id,
                criterion_text=requirement.text,
                is_mandatory=requirement.is_mandatory,
                is_cutoff=requirement.is_cutoff,
                verdict=verdict,
                source="resume",
                cited_fact_ids=(fid,) if fid else (),
                verbatim_quote=str(parsed.get("verbatim_quote") or ""),
                reasoning=str(parsed.get("reasoning") or ""),
            )
        except Exception:
            return self._fallback.evaluate_criterion(requirement, facts, slot, profile)

    generate_cover_letter = staticmethod(render_local_letter)

    def generate_chat_reply(self, question: str, relevant_facts: list[EvidenceFact]) -> str:
        sys_p = (
            "Ответь кратко (1–3 предложения) только по фактам ниже. "
            "Не выдумывай опыт, не используй слова 'это/там/см. выше'."
        )
        facts_block = "\n".join(f"- {f.exact_claim} (роль: {f.personal_role})" for f in relevant_facts)
        return self._chat(sys_p, f"Вопрос: {question}\nФакты:\n{facts_block}")
