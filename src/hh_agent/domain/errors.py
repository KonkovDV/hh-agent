"""Типизированные доменные исключения hh-agent."""

from __future__ import annotations

from typing import Any


class HHAgentError(Exception):
    """Базовое исключение системы hh-agent."""


class IllegalStateTransitionError(HHAgentError):
    """Попытка недопустимого перехода в конечном автомате отклика."""

    def __init__(self, from_state: str, to_state: str, reason: str = "") -> None:
        self.from_state = from_state
        self.to_state = to_state
        self.reason = reason
        msg = f"Недопустимый переход FSM: {from_state} -> {to_state}"
        if reason:
            msg = f"{msg} ({reason})"
        super().__init__(msg)


class HumanInterventionRequired(HHAgentError):
    """Требуется явное действие человека (CAPTCHA, 403, тест работодателя, внешний URL)."""

    def __init__(
        self,
        reason: str,
        vacancy_id: str | None = None,
        action_url: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.reason = reason
        self.vacancy_id = vacancy_id
        self.action_url = action_url
        self.details = details or {}
        super().__init__(f"Требуется действие человека [{reason}] для вакансии {vacancy_id or '-'}")


class RateLimitExceededError(HHAgentError):
    """Превышен дневной/часовой бюджет или лимит RPS."""


class TruthGroundingError(HHAgentError):
    """Обнаружена попытка утверждать факт/навык вне EvidenceFact кандидата."""


class ProfileMutationWarningError(HHAgentError):
    """Риск кросс-мутации нескольких резюме в Едином профиле hh.ru."""


class ConfigValidationError(HHAgentError):
    """Ошибка конфигурации/политики (неизвестный ключ или недопустимый диапазон)."""


class UncertainSubmissionError(HHAgentError):
    """Неопределённый исход отправки (таймаут/обрыв после POST).

    Резервирует дневной слот, ставит Employer Cooldown, открывает CircuitBreaker
    и останавливает цикл — дубли отклика невозможны по построению.
    """

    def __init__(self, message: str = "Неопределённый исход POST-отклика", vacancy_id: str | None = None) -> None:
        self.vacancy_id = vacancy_id
        super().__init__(message)


class AlreadyRunningError(HHAgentError):
    """Другой экземпляр hh-agent уже удерживает lock-файл."""


class LLMParseError(HHAgentError):
    """Ответ LLM не содержит валидного ожидаемого JSON."""


class AuthRequiredError(HHAgentError):
    """Отсутствует или истёк OAuth-токен."""


class SecurityViolationError(HHAgentError):
    """Базовое нарушение безопасности (Path Traversal, SSRF, Injection, Tamper)."""


class UnsafeUrlError(SecurityViolationError):
    """Небезопасный или неразрешённый URL (SSRF / non-HTTPS / трансграничный LLM при ru_cloud_only)."""


class PromptInjectionDetectedError(SecurityViolationError):
    """Обнаружена попытка indirect prompt injection (OWASP LLM01)."""


class AuditChainTamperedError(SecurityViolationError):
    """Нарушена целостность SHA-256 хэш-цепочки журнала state_events."""


class DraftChangedError(HHAgentError):
    """Черновик или его источники требуют повторного просмотра."""


class MandateError(SecurityViolationError):
    """Ошибка подписанного мандата одобрения (подпись, срок, подмена письма или повтор nonce)."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)
