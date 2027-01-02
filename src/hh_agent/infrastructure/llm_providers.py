"""Клиент OpenAI-совместимых API и совместимый импорт локального обработчика."""

from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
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
from hh_agent.safety.url_guard import RU_LLM_ALLOWLIST_HOSTS, ensure_safe_url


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

# Тарифы ($ за 1M токенов: input, output, cached_input) и ограничения уровней мышления Gemini 4 Agents (Google Cloud 2026-12-01)
GEMINI4_MODEL_SPECS: dict[str, dict[str, Any]] = {
    "gemini-4-neon": {
        "role": "planner_verifier",
        "default_effort": "high",
        "allowed_efforts": frozenset({"low", "medium", "high", "xhigh"}),
        "input_usd_per_1m": 3.00,
        "output_usd_per_1m": 15.00,
        "cached_input_usd_per_1m": 0.15,
    },
    "gemini-4-hydrogen": {
        "role": "parallel_executor",
        "default_effort": "high",
        "allowed_efforts": frozenset({"low", "medium", "high", "xhigh"}),
        "input_usd_per_1m": 1.50,
        "output_usd_per_1m": 7.50,
        "cached_input_usd_per_1m": 0.075,
    },
    "gemini-4-carbon": {
        "role": "deep_executor",
        "default_effort": "medium",
        "allowed_efforts": frozenset({"low", "medium", "high"}),  # Carbon не поддерживает XHIGH (HTTP 400)
        "input_usd_per_1m": 4.00,
        "output_usd_per_1m": 20.00,
        "cached_input_usd_per_1m": 0.20,
    },
    "gemini-4-helium": {
        "role": "fast_executor",
        "default_effort": "medium",
        "allowed_efforts": frozenset({"low", "medium", "high", "xhigh"}),
        "input_usd_per_1m": 1.50,
        "output_usd_per_1m": 7.50,
        "cached_input_usd_per_1m": 0.075,
    },
}
GEMINI4_IMPLICIT_CACHE_MIN_TOKENS = 4096


def _canonical_model_id(model: str) -> str:
    cleaned = model.strip().lower()
    if cleaned.startswith("models/"):
        cleaned = cleaned[len("models/") :]
    return cleaned


def is_gemini4_model(model: str) -> bool:
    """Возвращает True для семейства моделей Gemini 4 (Neon / Hydrogen / Carbon / Helium)."""
    cid = _canonical_model_id(model)
    return cid.startswith("gemini-4-") or cid == "gemini-helium"


def normalize_gemini4_effort(model: str, effort: str | None) -> str | None:
    """Нормализует уровень мышления для Gemini 4 во избежание HTTP 400.

    - `minimal` и `none` на Gemini 4 возвращают HTTP 400 -> повышаются до `low`.
    - `gemini-4-carbon` не поддерживает `xhigh` -> понижается до `high`.
    """
    if effort is None:
        return None
    clean = effort.strip().lower()
    if not clean:
        return None
    if not is_gemini4_model(model):
        return clean
    if clean in {"none", "minimal"}:
        clean = "low"
    cid = _canonical_model_id(model)
    if cid.startswith("gemini-4-carbon") and clean == "xhigh":
        clean = "high"
    return clean


def resolve_task_route(
    task_type: str,
    *,
    base_model: str,
    base_effort: str | None = None,
    executor_model: str | None = None,
    planner_model: str | None = None,
    deep_model: str | None = None,
) -> tuple[str, str | None]:
    """Подбирает (model, reasoning_effort) по роли задачи для экономии токенов и квоты.

    - `classification` / `criterion_eval`: быстрый исполнитель (`gemini-4-hydrogen` при базе Neon/Carbon) + `low`.
    - `chat_reply` / `tool_turn`: быстрый исполнитель + `medium`.
    - `plan_verify`: планировщик (`gemini-4-neon`) + `high`.
    - `deep_analysis`: глубокий исполнитель (`gemini-4-carbon`) + `medium` (или `high`, но не `xhigh`).
    """
    cid = _canonical_model_id(base_model)
    gemini4 = is_gemini4_model(base_model)
    auto_exec = (
        executor_model.strip()
        if executor_model and executor_model.strip()
        else ("gemini-4-hydrogen" if cid in {"gemini-4-neon", "gemini-4-carbon"} else base_model)
    )
    auto_plan = (
        planner_model.strip()
        if planner_model and planner_model.strip()
        else ("gemini-4-neon" if gemini4 and cid in {"gemini-4-hydrogen", "gemini-4-carbon"} else base_model)
    )
    auto_deep = (
        deep_model.strip()
        if deep_model and deep_model.strip()
        else ("gemini-4-carbon" if gemini4 and cid in {"gemini-4-neon", "gemini-4-hydrogen"} else base_model)
    )

    t = task_type.strip().lower()
    target_effort: str | None
    if t in {"classification", "criterion_eval", "extraction", "routing"}:
        target_model = auto_exec if gemini4 else (executor_model.strip() if executor_model and executor_model.strip() else base_model)
        target_effort = "low" if (gemini4 or base_effort is None) else base_effort
    elif t in {"chat_reply", "tool_turn", "drafting"}:
        target_model = auto_exec if gemini4 else (executor_model.strip() if executor_model and executor_model.strip() else base_model)
        target_effort = "medium" if (gemini4 and base_effort is None) else (base_effort or ("medium" if gemini4 else None))
    elif t in {"plan_verify", "planning", "verification"}:
        target_model = auto_plan
        target_effort = base_effort or ("high" if is_gemini4_model(target_model) else None)
    elif t in {"deep_analysis", "deep_task"}:
        target_model = auto_deep
        target_effort = base_effort or ("medium" if is_gemini4_model(target_model) else None)
    else:
        target_model = base_model
        target_effort = base_effort

    return target_model, normalize_gemini4_effort(target_model, target_effort)


def estimate_prefix_cache_eligible(system_prompt: str, static_prefix: str) -> bool:
    """Оценивает, достигает ли общий префикс порога Implicit Prefix Caching Gemini 4 (>= 4096 токенов)."""
    approx_tokens = (len(system_prompt) + len(static_prefix)) // 3
    return approx_tokens >= GEMINI4_IMPLICIT_CACHE_MIN_TOKENS


def classify_model_provenance(
    base_url: str | None,
    model: str,
    *,
    ru_cloud_only: bool = True,
) -> dict[str, Any]:
    """Классифицирует происхождение модели для прозрачного раскрытия (информационно, ориентир 243-ФЗ)."""
    clean_model = (model or "").strip() or "local_heuristic"
    if not base_url or not base_url.strip() or clean_model == "local_heuristic":
        return {
            "origin_tier": "local_heuristic",
            "is_local": True,
            "ru_cloud_allowlisted": True,
            "ru_cloud_only_enforced": bool(ru_cloud_only),
            "host": "local",
            "model": clean_model,
            "disclosure_note": (
                "Локальные детерминированные правила без передачи данных в сеть "
                "(не является юридической сертификацией 243-ФЗ)."
            ),
        }
    parsed = urllib.parse.urlsplit(base_url.strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if host in {"localhost", "127.0.0.1", "::1"}:
        tier = "local_loopback"
        is_local = True
        allowlisted = True
        note = "Локальный loopback-сервер модели на устройстве пользователя (не является юридической сертификацией 243-ФЗ)."
    elif host in RU_LLM_ALLOWLIST_HOSTS or any(host.endswith(f".{h}") for h in RU_LLM_ALLOWLIST_HOSTS):
        tier = "ru_cloud_allowlisted"
        is_local = False
        allowlisted = True
        note = "Облачный хост из российского allowlist (не является юридической сертификацией 243-ФЗ)."
    else:
        tier = "external_cloud"
        is_local = False
        allowlisted = False
        note = "Внешний облачный провайдер вне российского allowlist (передача после PIIRedactor; требуется оценка 152-ФЗ/243-ФЗ)."
    return {
        "origin_tier": tier,
        "is_local": is_local,
        "ru_cloud_allowlisted": allowlisted,
        "ru_cloud_only_enforced": bool(ru_cloud_only),
        "host": host or "unknown",
        "model": clean_model,
        "disclosure_note": note,
    }


def estimate_gemini4_cost_usd(
    model: str,
    *,
    prompt_tokens: int,
    completion_tokens: int,
    cached_tokens: int = 0,
) -> float:
    """Оценивает стоимость вызова по опубликованным тарифам Gemini 4 ($/1M токенов)."""
    spec = GEMINI4_MODEL_SPECS.get(_canonical_model_id(model))
    if spec is None:
        return 0.0
    uncached = max(0, prompt_tokens - max(0, cached_tokens))
    cached = max(0, min(prompt_tokens, cached_tokens))
    cost = (
        (uncached / 1_000_000.0) * float(spec["input_usd_per_1m"])
        + (cached / 1_000_000.0) * float(spec["cached_input_usd_per_1m"])
        + (max(0, completion_tokens) / 1_000_000.0) * float(spec["output_usd_per_1m"])
    )
    return round(cost, 6)


class OpenAICompatibleLLMProvider:
    """Адаптер для OpenAI / Gemini 4 / OpenRouter / Ollama / vLLM с обязательным PIIRedactor (152-ФЗ)."""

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
        executor_model: str | None = None,
        planner_model: str | None = None,
        deep_model: str | None = None,
        max_consecutive_failures: int = 2,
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
        self.executor_model = executor_model.strip() if executor_model and executor_model.strip() else None
        self.planner_model = planner_model.strip() if planner_model and planner_model.strip() else None
        self.deep_model = deep_model.strip() if deep_model and deep_model.strip() else None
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
        self.reasoning_effort = normalize_gemini4_effort(model, clean_effort)
        self.max_consecutive_failures = max(1, int(max_consecutive_failures))
        self._consecutive_failures = 0
        self._quota_guard_tripped = False
        self._stats: dict[str, Any] = {
            "calls_sent": 0,
            "cache_hits": 0,
            "fallback_hits": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cached_tokens": 0,
            "estimated_cost_usd": 0.0,
            "by_model": {},
        }
        self._fallback = LocalHeuristicLLMProvider()

    def reset_failure_streak(self) -> None:
        """Сбрасывает счётчик подряд идущих ошибок (например, при новом цикле или смене ключа)."""
        self._consecutive_failures = 0
        self._quota_guard_tripped = False

    def model_provenance(self) -> dict[str, Any]:
        """Возвращает обезличенные метаданные происхождения модели без ключей и пути запроса."""
        return classify_model_provenance(
            self.base_url,
            self.model,
            ru_cloud_only=self.ru_cloud_only,
        )

    def usage_summary(self) -> dict[str, Any]:
        """Возвращает Zero-PII сводку расхода токенов, кэш-попаданий и экономии квоты."""
        return {
            "calls_sent": int(self._stats["calls_sent"]),
            "cache_hits": int(self._stats["cache_hits"]),
            "fallback_hits": int(self._stats["fallback_hits"]),
            "consecutive_failures": self._consecutive_failures,
            "quota_guard_tripped": self._quota_guard_tripped,
            "prompt_tokens": int(self._stats["prompt_tokens"]),
            "completion_tokens": int(self._stats["completion_tokens"]),
            "cached_tokens": int(self._stats["cached_tokens"]),
            "estimated_cost_usd": round(float(self._stats["estimated_cost_usd"]), 6),
            "by_model": dict(self._stats["by_model"]),
            "model_provenance": self.model_provenance(),
        }

    def _chat(
        self,
        system_prompt: str,
        user_prompt: str,
        known_names: Sequence[str] = (),
        *,
        task_type: str = "default",
        expect_json: bool = False,
    ) -> str:
        if self._quota_guard_tripped:
            self._stats["fallback_hits"] = int(self._stats["fallback_hits"]) + 1
            raise LLMParseError("Сработал защитный стоп LLM после 2 подряд ошибок (экономия квоты)")

        # Повторная проверка перед запросом (защита от DNS rebinding)
        safe_base = ensure_safe_url(
            self.base_url,
            require_https=not self.allow_private_url,
            allow_private=self.allow_private_url,
            ru_cloud_only=self.ru_cloud_only,
            resolve_dns=True,
        )
        safe = self.redactor.redact(user_prompt, known_names=list(known_names))

        target_model, target_effort = resolve_task_route(
            task_type,
            base_model=self.model,
            base_effort=self.reasoning_effort,
            executor_model=self.executor_model,
            planner_model=self.planner_model,
            deep_model=self.deep_model,
        )

        # Правило hh.ru: «лучший запрос к LLM — не отправленный» (content-hash cache)
        cache_model = f"{target_model}:{target_effort}" if target_effort else target_model
        cache_key = hashlib.sha256(
            f"{cache_model}|{system_prompt}|{safe.text}".encode()
        ).hexdigest()
        if self.cache_repo is not None:
            cached = self.cache_repo.llm_cache_get(cache_key)
            if cached is not None:
                self._stats["cache_hits"] = int(self._stats["cache_hits"]) + 1
                return self.redactor.restore(cached, safe.mapping)

        payload: dict[str, Any] = {
            "model": target_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": safe.text},
            ],
        }
        # Gemini 4 (Neon/Hydrogen/Carbon/Helium): temperature не передаётся (игнорируется/отвергается); формат задаётся схемой
        if not is_gemini4_model(target_model):
            payload["temperature"] = 0.0
        if expect_json:
            payload["response_format"] = {"type": "json_object"}
        if target_effort is not None:
            payload["reasoning_effort"] = target_effort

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
                    raw = resp.read(8 * 1024 * 1024 + 1)
                    if len(raw) > 8 * 1024 * 1024:
                        raise RuntimeError("LLM response body exceeds 8 MiB limit")
                    data = json.loads(raw.decode("utf-8"))
                content = data["choices"][0]["message"]["content"]
                self._consecutive_failures = 0
                self._stats["calls_sent"] = int(self._stats["calls_sent"]) + 1
                by_model: dict[str, int] = self._stats["by_model"]
                by_model[target_model] = by_model.get(target_model, 0) + 1
                usage = data.get("usage")
                if isinstance(usage, dict):
                    p_tok = int(usage.get("prompt_tokens") or 0)
                    c_tok = int(usage.get("completion_tokens") or 0)
                    details = usage.get("prompt_tokens_details")
                    cached_tok = int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0
                    self._stats["prompt_tokens"] = int(self._stats["prompt_tokens"]) + p_tok
                    self._stats["completion_tokens"] = int(self._stats["completion_tokens"]) + c_tok
                    self._stats["cached_tokens"] = int(self._stats["cached_tokens"]) + cached_tok
                    self._stats["estimated_cost_usd"] = round(
                        float(self._stats["estimated_cost_usd"])
                        + estimate_gemini4_cost_usd(
                            target_model,
                            prompt_tokens=p_tok,
                            completion_tokens=c_tok,
                            cached_tokens=cached_tok,
                        ),
                        6,
                    )
                if self.cache_repo is not None:
                    self.cache_repo.llm_cache_set(cache_key, target_model, content)
                return self.redactor.restore(content, safe.mapping)
            except (urllib.error.URLError, TimeoutError, KeyError, IndexError, json.JSONDecodeError) as exc:
                last_exc = exc
                if isinstance(exc, urllib.error.HTTPError) and exc.code in {400, 401, 403}:
                    break  # не ретраим явные 4xx ошибки запроса/авторизации
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 8))

        self._consecutive_failures += 1
        if self._consecutive_failures >= self.max_consecutive_failures:
            self._quota_guard_tripped = True
        self._stats["fallback_hits"] = int(self._stats["fallback_hits"]) + 1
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
        # Статичный префикс (факты профиля) идёт ПЕРВЫМ, переменный критерий — В КОНЦЕ для Implicit Prefix Caching
        facts_block = "\n".join(f"- [{f.fact_id}] {f.exact_claim}" for f in facts[:12])
        sys_p = (
            'Оцени критерий строго по фактам профиля. Верни только JSON: '
            '{"verdict":"yes|partially|no","fact_id":"...","verbatim_quote":"...","reasoning":"..."}.'
        )
        try:
            raw = self._chat(
                sys_p,
                f"Факты профиля:\n{facts_block}\n\nКритерий: {requirement.text}",
                known_names=[profile.full_name],
                task_type="criterion_eval",
                expect_json=True,
            )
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
            "Ответь кратко (1–3 предложения) только по фактам профиля. "
            "Не выдумывай опыт, не используй слова 'это/там/см. выше'."
        )
        facts_block = "\n".join(f"- {f.exact_claim} (роль: {f.personal_role})" for f in relevant_facts)
        return self._chat(
            sys_p,
            f"Факты профиля:\n{facts_block}\n\nВопрос: {question}",
            task_type="chat_reply",
            expect_json=False,
        )
