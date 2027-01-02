"""Адаптеры уведомлений и реальный Telegram HITL Bot API (чистый Python 3.12+ stdlib)."""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from hh_agent.application.pii import PIIRedactor, redact_public_fields
from hh_agent.application.scoring import PARSER_TECH_TERMS
from hh_agent.domain.errors import AlreadyRunningError
from hh_agent.domain.models import ApplicationRecord, ApplicationState, CandidateProfile, Vacancy
from hh_agent.safety.mandate_outbox import safe_equal_str

from .interview import saved_interview

log = logging.getLogger(__name__)

_MAX_TG_TEXT = 4000
_HH_URL_RE = re.compile(r"https?://(?:[a-z]+\.)?hh\.ru/vacancy/(\d+)", re.IGNORECASE)

TelegramApiCaller = Callable[[str, dict[str, Any]], dict[str, Any]]
_safe_equal_str = safe_equal_str


def _default_telegram_api_call(bot_token: str, method: str, payload: dict[str, Any]) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=35) as resp:
            raw = resp.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise RuntimeError(f"Telegram API {method} response exceeds 4 MiB limit")
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise RuntimeError(f"Telegram API {method} returned non-object JSON")
            return parsed
    except urllib.error.HTTPError as exc:
        body = exc.read(4096).decode("utf-8", errors="replace")
        # Никогда не включаем bot_token в текст ошибки
        raise RuntimeError(f"Telegram API {method} HTTP {exc.code}: {body[:200]}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"Telegram API {method} network error: {exc}") from exc


def _clip_tg(text: str) -> str:
    return text if len(text) <= _MAX_TG_TEXT else text[: _MAX_TG_TEXT - 3] + "..."


class ConsoleNotifier:
    """Превью в лог. Никогда не подтверждает отправку в терминале (защита от случайного 'да')."""

    @staticmethod
    def _format_card(vacancy: Vacancy, score: float | None, letter: str | None) -> str:
        redactor = PIIRedactor()
        safe_title = redactor.redact(vacancy.title).text
        safe_org = str(redact_public_fields({"v": vacancy.employer_name}, None)["v"])
        score_str = f"{score:.2f}" if score is not None else "-"
        lines = [
            f"[{score_str}] {safe_title} — {safe_org}",
            f"  url: {vacancy.hh_url}",
        ]
        if letter:
            lines.append(f"  letter_chars: {len(letter)}")
        return "\n".join(lines)

    def preview(self, vacancy: Vacancy, score: float | None, letter: str | None) -> None:
        log.info("preview\n%s", self._format_card(vacancy, score, letter))

    def request_approval(self, vacancy: Vacancy, score: float | None, letter: str | None) -> bool:
        log.info(
            "approval требуется в явном канале (console не подтверждает):\n%s",
            self._format_card(vacancy, score, letter),
        )
        return False

    def report(self, text: str) -> None:
        log.info("%s", text)


class TelegramNotifier:
    """Рабочий Telegram approval-канал (inline-кнопки с одноразовым nonce, проверка admin_chat_id)."""

    def __init__(
        self,
        bot_token: str,
        admin_chat_id: str,
        *,
        admin_user_id: str | None = None,
        api_caller: TelegramApiCaller | None = None,
        approval_timeout_sec: float = 120.0,
        poll_interval_sec: float = 1.5,
    ) -> None:
        if not bot_token.strip():
            raise ValueError("TG_BOT_TOKEN пуст")
        if not str(admin_chat_id).strip():
            raise ValueError("TG_ADMIN_CHAT_ID пуст")
        self._bot_token = bot_token.strip()
        self._admin_chat_id = str(admin_chat_id).strip()
        self._admin_user_id = (
            str(admin_user_id).strip()
            if admin_user_id is not None and str(admin_user_id).strip()
            else None
        )
        self._api_caller = api_caller
        self._approval_timeout_sec = approval_timeout_sec
        self._poll_interval_sec = poll_interval_sec
        self._last_update_id = 0
        self._poll_lock = threading.Lock()

    def _is_authorized_sender(
        self,
        chat: dict[str, Any],
        from_user: dict[str, Any] | None,
        *,
        require_private: bool = False,
    ) -> bool:
        chat_id = str(chat.get("id", ""))
        if chat_id != self._admin_chat_id:
            return False
        chat_type = str(chat.get("type") or "private").lower()
        if require_private and chat_type != "private":
            return False
        if self._admin_user_id is not None:
            return isinstance(from_user, dict) and str(from_user.get("id", "")) == self._admin_user_id
        if isinstance(from_user, dict) and from_user.get("id") is not None:
            return str(from_user.get("id")) == self._admin_chat_id
        return True

    def call_api(self, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = payload or {}
        if self._api_caller is not None:
            return self._api_caller(method, body)
        return _default_telegram_api_call(self._bot_token, method, body)

    def get_me(self) -> dict[str, Any]:
        return self.call_api("getMe", {})

    def _send_text(self, text: str, reply_markup: dict[str, Any] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": self._admin_chat_id,
            "text": _clip_tg(text),
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return self.call_api("sendMessage", payload)

    @staticmethod
    def format_card(vacancy: Vacancy, score: float | None, letter: str | None) -> str:
        score_str = f"{score:.2f}" if score is not None else "-"
        lines = [
            f"[{score_str}] {vacancy.title}",
            f"Компания: {vacancy.employer_name} ({vacancy.area}, {vacancy.work_format})",
            f"Ссылка: {vacancy.hh_url}",
        ]
        if letter:
            lines.append("")
            lines.append("Черновик письма:")
            lines.append(letter[:2400])
        return _clip_tg("\n".join(lines))

    def preview(self, vacancy: Vacancy, score: float | None, letter: str | None) -> None:
        self._send_text(self.format_card(vacancy, score, letter))

    def report(self, text: str) -> None:
        self._send_text(text)

    def request_approval(
        self,
        vacancy: Vacancy,
        score: float | None,
        letter: str | None,
        *,
        timeout_sec: float | None = None,
    ) -> bool:
        nonce = secrets.token_hex(8)
        approve_data = f"ok:{nonce}"
        reject_data = f"no:{nonce}"
        markup = {
            "inline_keyboard": [
                [
                    {"text": "✅ Одобрить", "callback_data": approve_data},
                    {"text": "❌ Пропустить", "callback_data": reject_data},
                ]
            ]
        }
        if not self._poll_lock.acquire(blocking=False):
            raise AlreadyRunningError(
                "Telegram getUpdates уже занят другим consumer-циклом (избегаем HTTP 409 Conflict)"
            )
        try:
            self._send_text(self.format_card(vacancy, score, letter), reply_markup=markup)

            deadline = time.monotonic() + (self._approval_timeout_sec if timeout_sec is None else timeout_sec)
            while True:
                resp = self.call_api(
                    "getUpdates",
                    {
                        "offset": self._last_update_id + 1 if self._last_update_id else 0,
                        "timeout": 0 if self._api_caller is not None else 15,
                        "allowed_updates": ["callback_query"],
                    },
                )
                updates = resp.get("result") or []
                for upd in updates:
                    uid = int(upd.get("update_id", 0))
                    if uid > self._last_update_id:
                        self._last_update_id = uid
                    cb = upd.get("callback_query")
                    if not isinstance(cb, dict):
                        continue
                    msg = cb.get("message") or {}
                    chat = msg.get("chat") or {}
                    data = str(cb.get("data") or "")
                    if not self._is_authorized_sender(chat, cb.get("from"), require_private=True):
                        continue
                    if _safe_equal_str(data, approve_data):
                        self.call_api("answerCallbackQuery", {"callback_query_id": cb.get("id"), "text": "Одобрено"})
                        return True
                    if _safe_equal_str(data, reject_data):
                        self.call_api("answerCallbackQuery", {"callback_query_id": cb.get("id"), "text": "Пропущено"})
                        return False

                if time.monotonic() >= deadline or self._api_caller is not None:
                    return False
                time.sleep(self._poll_interval_sec)
        finally:
            self._poll_lock.release()


class TelegramInteractiveBot:
    """Интерактивный long-polling бот для администратора (`admin_chat_id`).

    Поддерживает команды `/start`, `/help`, `/stats`, `/queue`, `/profile`,
    `/approve <id>`, `/sent <id>`, `/reject <id>` и пересылку постов вакансий / ссылок hh.ru.
    """

    def __init__(self, notifier: TelegramNotifier, hh_client: Any | None = None) -> None:
        self.notifier = notifier
        self.hh_client = hh_client

    def handle_update(
        self,
        update: dict[str, Any],
        *,
        pipeline: Any,
        repo: Any,
        profile: CandidateProfile,
    ) -> str | None:
        message = update.get("message")
        if not isinstance(message, dict):
            return None
        chat = message.get("chat") or {}
        from_user = message.get("from")
        if not self.notifier._is_authorized_sender(chat, from_user, require_private=False):
            return None

        text = str(message.get("text") or message.get("caption") or "").strip()
        if not text:
            return None

        if text.startswith(("/start", "/help")):
            return (
                "hh-agent HITL Bot активен.\n"
                "Команды: /stats, /queue, /profile, /prep <id> [hr|manager|technical|ai], /approve <id>, /sent <id>, /reject <id>.\n"
                "Или перешлите текст вакансии / ссылку https://hh.ru/vacancy/<id>."
            )
        if text.split()[0] == "/prep":
            if not from_user or chat.get("type") != "private" or not self.notifier._is_authorized_sender(chat, from_user, require_private=True):
                return None
            args = text.split()
            if len(args) not in {2, 3}:
                return "Формат команды /prep <id> [hr|manager|technical|ai]"
            try:
                pack = saved_interview(repo, profile, args[1], args[2] if len(args) == 3 else "technical")
            except (KeyError, ValueError):
                return "Проверьте идентификатор вакансии и роль собеседника."
            brief = pack.brief
            # В мессенджер не копируем исходные тексты, названия компаний, ответы и зарплату.
            topics = [p.topic.lower() for p in brief.priorities if p.topic.lower() in PARSER_TECH_TERMS]
            return "\n".join([
                f"Подготовка · {brief.role_name}", brief.agenda[1], brief.objections[0],
                f"Темы — {', '.join(topics)}" if topics else "Выберите пример своей работы.",
                "Обсудите задачи первых месяцев и следующий этап. Подробный разбор доступен в локальной панели.",
            ])
        if text.startswith("/stats"):
            stats = repo.get_funnel_stats()
            return f"Воронка hh-agent:\n{json.dumps(stats.get('by_state', {}), ensure_ascii=False, indent=2)}"
        if text.startswith("/queue"):
            items = [r for r in repo.list_applications() if r.state in {ApplicationState.AWAITING_APPROVAL, ApplicationState.APPROVED, ApplicationState.PAUSED_HUMAN_ACTION}]
            if not items:
                return "Очередь ревью пуста."
            lines = [
                f"- [{r.vacancy_id}] {r.state.value} · "
                + (f"{r.judge_score:.2f}" if r.judge_score is not None else "нет оценки")
                for r in items[:15]
            ]
            return "Очередь HITL:\n" + "\n".join(lines)
        if text.startswith("/profile"):
            slots = [f"- {s.resume_id}: {s.title} (visible={s.visible_to_all})" for s in profile.resume_slots]
            return f"Профиль {profile.city}, опыт {profile.total_years_experience:g} лет:\n" + "\n".join(slots)
        if text.startswith(("/approve ", "/sent ")):
            if not self.notifier._is_authorized_sender(chat, from_user, require_private=True):
                return "Команды /approve, /sent и /reject разрешены только в личном чате с администратором."
            vid = text.split(None, 1)[1].strip()
            try:
                if text.startswith("/sent "):
                    submitted = pipeline.confirm_submitted(vid)
                    return f"Отправка {vid} зафиксирована ({submitted.state.value})."
                pipeline.approve_draft(vid, profile=profile)
                return f"Черновик {vid} одобрен. После ручной отправки на hh.ru введите /sent {vid}."
            except Exception as exc:
                return f"Не удалось обновить {vid}: {exc}"
        if text.startswith("/reject "):
            if not self.notifier._is_authorized_sender(chat, from_user, require_private=True):
                return "Команды /approve, /sent и /reject разрешены только в личном чате с администратором."
            from hh_agent.domain.state_machine import ApplicationStateMachine

            vid = text.split(None, 1)[1].strip()
            rec: ApplicationRecord | None = repo.get_application(vid)
            if rec is None:
                return f"Запись {vid} не найдена."
            try:
                event = ApplicationStateMachine.transition(
                    rec,
                    ApplicationState.WITHDRAWN,
                    "TELEGRAM_ADMIN_REJECT",
                )
                repo.commit_transition_atomic(rec, event)
                return f"Отклик {vid} переведён в WITHDRAWN."
            except Exception as exc:
                return f"Ошибка отклонения {vid}: {exc}"

        # Ссылка hh.ru или пересланный пост вакансии из Telegram
        from hh_agent.application.hh_engine_twin import HH8ReaderDigitalTwin
        from hh_agent.application.radar_tools import TelegramVacancyParser, VacancyRedFlagDetector

        hh_match = _HH_URL_RE.search(text)
        vacancy: Vacancy | None = None
        if hh_match and self.hh_client is not None:
            try:
                vacancy = self.hh_client.fetch_vacancy_detail(hh_match.group(1))
            except Exception as exc:
                return f"Не удалось загрузить вакансию {hh_match.group(1)} из api.hh.ru: {exc}"
        if vacancy is None:
            parsed = TelegramVacancyParser().parse_raw_post(text, channel="@telegram_forward")
            vacancy = parsed.vacancy

        rf = VacancyRedFlagDetector().analyze(vacancy)
        res = pipeline.process_vacancy(vacancy, profile)
        twin = HH8ReaderDigitalTwin().evaluate(vacancy, profile)
        return (
            f"Обработана: {vacancy.title} ({vacancy.employer_name})\n"
            f"Статус: {res.state.value} ({res.reason})\n"
            f"Tier1={res.tier1_score or 0:.2f} | Judge={res.judge_score or 0:.2f} | RedFlags={rf.risk_level}\n"
            f"8-Reader combined={twin.combined_survival_prob * 100:.1f}% | weakest={twin.weakest_link}"
        )

    def run_polling(
        self,
        *,
        pipeline: Any,
        repo: Any,
        profile: CandidateProfile,
        poll_interval_sec: float = 2.0,
        max_polls: int | None = None,
    ) -> int:
        if not self.notifier._poll_lock.acquire(blocking=False):
            raise AlreadyRunningError(
                "Telegram getUpdates уже занят другим consumer-циклом (избегаем HTTP 409 Conflict)"
            )
        offset = 0
        polls = 0
        try:
            while max_polls is None or polls < max_polls:
                polls += 1
                try:
                    resp = self.notifier.call_api(
                        "getUpdates",
                        {"offset": offset, "timeout": 15, "allowed_updates": ["message"]},
                    )
                except RuntimeError as exc:
                    log.warning("Telegram polling error: %s", exc)
                    if max_polls is None:
                        time.sleep(max(2.0, poll_interval_sec))
                    continue
                for upd in resp.get("result") or []:
                    uid = int(upd.get("update_id", 0))
                    if uid >= offset:
                        offset = uid + 1
                    reply = self.handle_update(upd, pipeline=pipeline, repo=repo, profile=profile)
                    if reply:
                        self.notifier.report(reply)
                if max_polls is None and poll_interval_sec > 0:
                    time.sleep(poll_interval_sec)
            return polls
        finally:
            self.notifier._poll_lock.release()
