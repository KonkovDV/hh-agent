"""Адаптеры уведомлений и подтверждений (ConsoleNotifier и TelegramNotifier stub)."""

from __future__ import annotations

import logging

from hh_agent.domain.models import Vacancy

log = logging.getLogger(__name__)

_TELEGRAM_STUB = (
    "TelegramNotifier — stub скелета. План: long-polling getUpdates, inline-кнопка "
    "подтверждения, проверка chat_id == admin_chat_id, одноразовый permit-токен "
    "и таймаут ожидания -> AWAITING_APPROVAL."
)


class ConsoleNotifier:
    """Превью в лог. Никогда не подтверждает отправку в терминале (защита от случайного 'да')."""

    @staticmethod
    def _format_card(vacancy: Vacancy, score: float | None, letter: str | None) -> str:
        score_str = f"{score:.2f}" if score is not None else "-"
        lines = [
            f"[{score_str}] {vacancy.title} — {vacancy.employer_name}",
            f"  url: {vacancy.hh_url}",
        ]
        if letter:
            lines.append(f"  letter_chars: {len(letter)}")
        return "\n".join(lines)

    def preview(self, vacancy: Vacancy, score: float | None, letter: str | None) -> None:
        log.info("preview\n%s", self._format_card(vacancy, score, letter))

    def request_approval(self, vacancy: Vacancy, score: float | None, letter: str | None) -> bool:
        log.info("approval требуется в явном канале (console не подтверждает):\n%s", self._format_card(vacancy, score, letter))
        return False

    def report(self, text: str) -> None:
        log.info("%s", text)


class TelegramNotifier:
    """Заготовка Telegram approval-канала (не отправляет запросы в сеть)."""

    def __init__(self, bot_token: str, admin_chat_id: str) -> None:
        self._bot_token = bot_token
        self._admin_chat_id = admin_chat_id

    def preview(self, vacancy: Vacancy, score: float | None, letter: str | None) -> None:
        _ = (vacancy, score, letter)
        raise NotImplementedError(_TELEGRAM_STUB)

    def request_approval(self, vacancy: Vacancy, score: float | None, letter: str | None) -> bool:
        _ = (vacancy, score, letter)
        raise NotImplementedError(_TELEGRAM_STUB)

    def report(self, text: str) -> None:
        _ = text
        raise NotImplementedError(_TELEGRAM_STUB)
