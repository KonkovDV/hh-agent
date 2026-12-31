"""Официальный адаптер api.hh.ru (OAuth 2.0, rate limit, остановка при 403/CAPTCHA)."""

from __future__ import annotations

import email.utils
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Final

from hh_agent import __version__
from hh_agent.domain.errors import (
    AuthRequiredError,
    HumanInterventionRequired,
    UncertainSubmissionError,
)
from hh_agent.domain.models import SearchQuerySpec, Vacancy

from .loaders import load_vacancies, vacancy_from_dict

HH_API_VACANCY_POLICY_DATE: Final[date] = date(2027, 2, 8)


def hh_api_access_advisory(
    *,
    as_of: date | datetime | None = None,
    has_oauth_token: bool = False,
) -> dict[str, Any]:
    """Справка по изменению правил чтения вакансий hh.ru с 08.02.2027 и альтернативным оффлайн-каналам."""
    if as_of is None:
        ref_date = datetime.now(UTC).date()
    elif isinstance(as_of, datetime):
        ref_date = as_of.date()
    else:
        ref_date = as_of
    days_left = (HH_API_VACANCY_POLICY_DATE - ref_date).days
    after_cutoff = ref_date >= HH_API_VACANCY_POLICY_DATE
    status = "after_policy_change" if after_cutoff else "approaching_policy_change"
    message = (
        "С 2027-02-08 чтение вакансий через api.hh.ru зависит от прав аккредитованного приложения и пользователя; "
        "токен приложения сам по себе не гарантирует доступ. Команда sync-live устаревает (deprecated): "
        "используйте VacancyInbox (data/private/vacancies), hh-agent import-career-feed или hh-agent express --vacancy-file."
    )
    return {
        "policy_effective_date": HH_API_VACANCY_POLICY_DATE.isoformat(),
        "as_of": ref_date.isoformat(),
        "days_until_cutoff": days_left,
        "after_cutoff": after_cutoff,
        "status": status,
        "has_oauth_token": bool(has_oauth_token),
        "deprecated_commands": ["sync-live"],
        "recommended_alternatives": [
            "VacancyInbox (data/private/vacancies)",
            "hh-agent import-career-feed",
            "hh-agent express --vacancy-file",
        ],
        "message": message,
    }

_WS_RE = re.compile(r"[ \t\r\f\v]+")
_NEWLINE_RE = re.compile(r"\n{3,}")


class _HHHtmlStripper(HTMLParser):
    """Линейно очищает HTML описания hh.ru, сохраняя переносы строк и сущности вроде `&lt;b&gt;`."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append("\n" if tag.lower() == "br" else " ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append("\n" if tag.lower() == "br" else " ")

    def handle_endtag(self, tag: str) -> None:
        self.parts.append("\n" if tag.lower() in {"p", "li", "br"} else " ")

    def handle_data(self, data: str) -> None:
        if data:
            self.parts.append(data)

_HH_WORK_FORMAT_MAP: dict[str, str] = {
    "REMOTE": "remote",
    "HYBRID": "hybrid",
    "ON_SITE": "office",
    "FIELD_WORK": "field",
}
_HH_SCHEDULE_MAP: dict[str, str] = {
    "remote": "remote",
    "fullday": "office",
    "shift": "office",
    "flexible": "office",
    "flyinflyout": "field",
}

_HH_403_TAXONOMY: dict[str, tuple[str, str]] = {
    "captcha_required": (
        "HH_API_CAPTCHA_REQUIRED",
        "hh.ru запросил проверку CAPTCHA — откройте сайт вручную в браузере.",
    ),
    "test_required": (
        "HH_API_TEST_REQUIRED",
        "Для отклика на вакансию требуется тест работодателя — пройдите тест вручную на hh.ru.",
    ),
    "already_applied": (
        "HH_API_ALREADY_APPLIED",
        "Отклик по этой связке резюме и вакансии уже существует на hh.ru.",
    ),
    "resume_visibility_conflict": (
        "HH_API_RESUME_VISIBILITY_CONFLICT",
        "Анонимная вакансия несовместима с резюме в режиме «белый список» — измените видимость или откликнитесь вручную.",
    ),
    "in_a_row_limit": (
        "HH_API_IN_A_ROW_LIMIT",
        "Достигнут лимит подряд идущих сообщений в переписке — дождитесь ответа работодателя.",
    ),
    "overall_limit": (
        "HH_API_LIMIT_EXCEEDED",
        "Превышен общий лимит сообщений на hh.ru — сделайте паузу.",
    ),
    "limit_exceeded": (
        "HH_API_LIMIT_EXCEEDED",
        "Превышен лимит откликов или приглашений на hh.ru — сделайте паузу.",
    ),
    "no_invitation": (
        "HH_API_NO_INVITATION",
        "Переписка недоступна до получения приглашения работодателя.",
    ),
    "invalid_vacancy": (
        "HH_API_INVALID_VACANCY",
        "Вакансия скрыта или перенесена в архив на hh.ru.",
    ),
    "unavailable_for_archived": (
        "HH_API_INVALID_VACANCY",
        "Операция недоступна для архивной вакансии.",
    ),
    "resume_not_found": (
        "HH_API_RESUME_NOT_FOUND",
        "Резюме скрыто, удалено или не найдено на hh.ru.",
    ),
    "edit_forbidden": (
        "HH_API_EDIT_FORBIDDEN",
        "Редактирование сообщения запрещено правилами API hh.ru.",
    ),
    "api_access_payment": (
        "HH_API_PAYMENT_REQUIRED",
        "Метод требует платного тарифа или услуги на стороне hh.ru.",
    ),
    "action_must_be_payed": (
        "HH_API_PAYMENT_REQUIRED",
        "Действие доступно только при наличии оплаченной услуги на hh.ru.",
    ),
    "not_enough_purchased_services": (
        "HH_API_PAYMENT_REQUIRED",
        "Недостаточно оплаченных услуг доступа на аккаунте hh.ru.",
    ),
    "application_denied": (
        "HH_API_APPLICATION_DENIED",
        "Отклик запрещён правилами вакансии или аккаунта — проверьте карточку вручную на hh.ru.",
    ),
}


def classify_hh_api_error(status_code: int, body: str) -> dict[str, Any]:
    """Разбирает структурированный ответ ошибок `api.hh.ru` (`hhru/api/docs/errors.md`).

    Все ошибки 403/CAPTCHA/бизнес-ограничений строго не ретраятся (fail-closed).
    """
    error_type = ""
    error_value = ""
    captcha_url: str | None = None
    try:
        parsed = json.loads(body)
    except (TypeError, ValueError):
        parsed = None

    if isinstance(parsed, dict):
        errors = parsed.get("errors")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            first = errors[0]
            error_type = str(first.get("type") or "").strip().lower()
            error_value = str(first.get("value") or "").strip().lower()
            raw_cap = first.get("captcha_url")
            if isinstance(raw_cap, str) and raw_cap.strip():
                captcha_url = raw_cap.strip()

    low_body = body.lower()
    if "captcha_required" in (error_type, error_value) or "captcha_required" in low_body:
        code, guidance = _HH_403_TAXONOMY["captcha_required"]
        return {
            "status_code": status_code,
            "code": code,
            "error_type": error_type or "captcha_required",
            "error_value": error_value or "captcha_required",
            "captcha_url": captcha_url,
            "retryable": False,
            "human_guidance": guidance,
        }

    for key in (error_value, error_type):
        if key and key in _HH_403_TAXONOMY:
            code, guidance = _HH_403_TAXONOMY[key]
            return {
                "status_code": status_code,
                "code": code,
                "error_type": error_type,
                "error_value": error_value,
                "captcha_url": captcha_url,
                "retryable": False,
                "human_guidance": guidance,
            }

    if status_code == 403:
        return {
            "status_code": status_code,
            "code": "HH_API_FORBIDDEN",
            "error_type": error_type or "forbidden",
            "error_value": error_value,
            "captcha_url": captcha_url,
            "retryable": False,
            "human_guidance": (
                "Доступ к методу ограничен hh.ru (соискательский API с 12.2025, неавторизованный поиск с 04.2026) — "
                "используйте ручную вставку текста/файла и ручной отклик."
            ),
        }

    retryable = status_code in {429, 500, 502, 503, 504}
    return {
        "status_code": status_code,
        "code": f"HH_API_HTTP_{status_code}",
        "error_type": error_type,
        "error_value": error_value,
        "captcha_url": captcha_url,
        "retryable": retryable,
        "human_guidance": "Временная ошибка сети/API hh.ru." if retryable else "Проверьте параметры запроса.",
    }


def strip_hh_html(raw: str | None) -> str:
    """Очищает HTML (`<highlighttext>`, `<p>`, `<li>`, `<br>`) и декодирует сущности (сохраняет `&lt;b&gt;`)."""
    if not raw:
        return ""
    parser = _HHHtmlStripper()
    parser.feed(raw)
    parser.close()
    text = "".join(parser.parts)
    text = "\n".join(_WS_RE.sub(" ", line).strip() for line in text.splitlines())
    return _NEWLINE_RE.sub("\n\n", text).strip()


def _parse_retry_after(value: str | None) -> float | None:
    """Парсит заголовок `Retry-After` (секунды или RFC 7231 HTTP-date)."""
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        return min(30.0, max(0.5, float(raw)))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        delta = (dt - datetime.now(UTC)).total_seconds()
        return min(30.0, max(0.5, delta))
    except (TypeError, ValueError):
        return None


def normalize_hh_work_format(item: dict[str, Any]) -> str:
    """Нормализует формат работы из схемы hh.ru 2025–2026 (`work_format`) с fallback на `schedule.id`."""
    wf_list = item.get("work_format")
    if isinstance(wf_list, list):
        ids = {
            str(entry.get("id", "")).upper()
            for entry in wf_list
            if isinstance(entry, dict)
        }
        for preferred in ("REMOTE", "HYBRID", "ON_SITE", "FIELD_WORK"):
            if preferred in ids:
                return _HH_WORK_FORMAT_MAP[preferred]
    sched_id = str((item.get("schedule") or {}).get("id") or "").lower()
    return _HH_SCHEDULE_MAP.get(sched_id, "office")


@dataclass
class TokenData:
    access_token: str
    refresh_token: str | None = None
    expires_at: float = 0.0


class TokenStore:
    """Хранилище OAuth 2.0 токенов (chmod 600 на POSIX; в логи токены не пишутся)."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path).expanduser()

    def load(self) -> TokenData | None:
        if not self._path.exists():
            return None
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        return TokenData(**raw)

    def save(self, token: TokenData) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(token), ensure_ascii=False)
        if os.name != "nt":
            fd = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
        else:
            self._path.write_text(payload, encoding="utf-8")


def require_token(store: TokenStore, now: float | None = None) -> TokenData:
    ts = time.time() if now is None else now
    token = store.load()
    if token is None or (token.expires_at > 0 and token.expires_at <= ts):
        raise AuthRequiredError("Отсутствует или истёк OAuth-токен hh.ru")
    return token


class TokenBucketRateLimiter:
    """Потокобезопасный Token Bucket с безопасным джиттером (сон выполняется вне lock)."""

    def __init__(self, rps: float = 1.0, burst: int = 2, jitter_seconds: float = 0.15) -> None:
        self.rps = max(0.05, rps)
        self.capacity = max(1, burst)
        self.tokens = float(self.capacity)
        self.jitter_seconds = max(0.0, jitter_seconds)
        self._last_refill = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        wait = 0.0
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_refill
            self.tokens = min(float(self.capacity), self.tokens + elapsed * self.rps)
            self._last_refill = now
            if self.tokens < 1.0:
                deficit = 1.0 - self.tokens
                wait = deficit / self.rps
                if self.jitter_seconds > 0:
                    wait += random.uniform(0.0, self.jitter_seconds)
                # Резервируем слот впереди, чтобы параллельные потоки не пробили RPS
                self.tokens -= 1.0
            else:
                self.tokens -= 1.0
        if wait > 0.0:
            time.sleep(wait)


class FixtureVacancySource:
    """Читает вакансии из локального JSON-файла (оффлайн-режим и тесты)."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def fetch_vacancies(self, query: SearchQuerySpec | None = None) -> list[Vacancy]:
        _ = query
        return load_vacancies(self.path)


class OfficialHHApiClient:
    """Клиент исключительно для документированного OAuth 2.0 API https://api.hh.ru.

    При получении 403 / captcha_required немедленно выбрасывает HumanInterventionRequired
    для ручного действия пользователя.
    """

    BASE_URL = "https://api.hh.ru"

    def __init__(
        self,
        access_token: str | None,
        hh_user_agent: str = f"hh-agent/{__version__} (contact: local-user@example.invalid)",
        rate_limiter: TokenBucketRateLimiter | None = None,
        max_retries: int = 3,
        token_refresher: Callable[[], str | None] | None = None,
    ) -> None:
        self.access_token = access_token
        self.hh_user_agent = hh_user_agent
        self.rate_limiter = rate_limiter or TokenBucketRateLimiter(rps=1.0, burst=2)
        self.max_retries = max_retries
        self._token_refresher = token_refresher

    def _effective_token(self) -> str | None:
        if self._token_refresher is not None:
            refreshed = self._token_refresher()
            if refreshed:
                self.access_token = refreshed
        return self.access_token

    def _request_json(
        self,
        path: str,
        params: dict[str, str | int] | None = None,
        method: str = "GET",
    ) -> dict[str, Any]:
        url = f"{self.BASE_URL}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"

        headers = {
            "Accept": "application/json",
            "HH-User-Agent": self.hh_user_agent,
        }
        token = self._effective_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        last_err: Exception | None = None
        for attempt in range(self.max_retries):
            self.rate_limiter.acquire()
            req = urllib.request.Request(url, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    if not isinstance(payload, dict):
                        raise ValueError("Ожидался JSON-объект от api.hh.ru")
                    return payload
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                classified = classify_hh_api_error(exc.code, body)
                if exc.code == 403 or classified["code"] == "HH_API_CAPTCHA_REQUIRED":
                    raise HumanInterventionRequired(
                        reason=f"HH_API_FORBIDDEN_OR_CAPTCHA:{classified['code']} (HTTP {exc.code})",
                        action_url="https://hh.ru",
                        details={
                            "error_code": classified["code"],
                            "error_type": classified["error_type"],
                            "error_value": classified["error_value"],
                            "human_guidance": classified["human_guidance"],
                            "body_preview": body[:300],
                        },
                    ) from exc
                if exc.code in {429, 500, 502, 503, 504} and attempt < self.max_retries - 1:
                    wait = min(16.0, (2 ** attempt) + random.uniform(0.1, 0.5))
                    if exc.code == 429 and exc.headers is not None:
                        parsed_ra = _parse_retry_after(exc.headers.get("Retry-After"))
                        if parsed_ra is not None:
                            wait = parsed_ra
                    time.sleep(wait)
                    last_err = exc
                    continue
                raise RuntimeError(f"HH API HTTP {exc.code}: {body[:300]}") from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                if method.upper() == "POST":
                    raise UncertainSubmissionError(f"Сетевой обрыв после POST {path}: {exc}") from exc
                last_err = exc
                if attempt < self.max_retries - 1:
                    time.sleep(min(8.0, 2 ** attempt))
                    continue
                raise RuntimeError(f"HH API network error: {exc}") from exc
        raise RuntimeError(f"HH API request failed after retries: {last_err}")

    def fetch_vacancies(self, query: SearchQuerySpec | None = None) -> list[Vacancy]:
        if query is None:
            return []
        params: dict[str, str | int] = {
            "text": query.text,
            "page": query.page,
            "per_page": min(100, query.per_page),
        }
        if query.area:
            params["area"] = query.area
        if query.date_from:
            params["date_from"] = query.date_from.isoformat()
        if query.date_to:
            params["date_to"] = query.date_to.isoformat()
        if query.salary_from is not None:
            params["salary"] = query.salary_from
        if query.only_with_salary:
            params["only_with_salary"] = "true"

        payload = self._request_json("/vacancies", params=params)
        vacancies: list[Vacancy] = []
        for item in payload.get("items", []):
            snippet = item.get("snippet") or {}
            req_part = strip_hh_html(snippet.get("requirement"))
            resp_part = strip_hh_html(snippet.get("responsibility"))
            full_desc = "\n".join(p for p in (req_part, resp_part) if p)
            mapped = {
                "vacancy_id": item["id"],
                "employer_id": (item.get("employer") or {}).get("id", "unknown"),
                "employer_name": (item.get("employer") or {}).get("name", "Unknown"),
                "title": strip_hh_html(item.get("name", "")),
                "area": (item.get("area") or {}).get("name", ""),
                "work_format": normalize_hh_work_format(item),
                "professional_role": (
                    (item.get("professional_roles") or [{}])[0].get("name", "")
                ),
                "key_skills": [s.get("name", "") for s in item.get("key_skills", [])],
                "description": full_desc,
                "published_at": item.get("published_at"),
                "salary": item.get("salary"),
                "has_test": bool(item.get("has_test", False)),
                "response_url": item.get("response_url"),
                "response_letter_required": bool(item.get("response_letter_required", False)),
                "archived": bool(item.get("archived", False)),
                "employer_trusted": (item.get("employer") or {}).get("trusted"),
                "employer_accredited_it": (item.get("employer") or {}).get("accredited_it_employer"),
            }
            vacancies.append(vacancy_from_dict(mapped))
        return vacancies

    def fetch_vacancy_detail(self, vacancy_id: str) -> Vacancy:
        """2-стадийная гидратация: запрашивает полную карточку `GET /vacancies/{id}`."""
        item = self._request_json(f"/vacancies/{urllib.parse.quote(vacancy_id, safe='')}")
        mapped = {
            "vacancy_id": item["id"],
            "employer_id": (item.get("employer") or {}).get("id", "unknown"),
            "employer_name": (item.get("employer") or {}).get("name", "Unknown"),
            "title": strip_hh_html(item.get("name", "")),
            "area": (item.get("area") or {}).get("name", ""),
            "work_format": normalize_hh_work_format(item),
            "professional_role": (
                (item.get("professional_roles") or [{}])[0].get("name", "")
            ),
            "key_skills": [s.get("name", "") for s in item.get("key_skills", [])],
            "description": strip_hh_html(item.get("description", "")),
            "published_at": item.get("published_at"),
            "salary": item.get("salary"),
            "has_test": bool(item.get("has_test", False)),
            "response_url": item.get("response_url"),
            "response_letter_required": bool(item.get("response_letter_required", False)),
            "archived": bool(item.get("archived", False)),
            "employer_trusted": (item.get("employer") or {}).get("trusted"),
            "employer_accredited_it": (item.get("employer") or {}).get("accredited_it_employer"),
        }
        return vacancy_from_dict(mapped)

    def fetch_vacancies_hydrated(
        self,
        query: SearchQuerySpec,
        *,
        detail_limit: int = 12,
        pre_filter: Callable[[Vacancy], bool] | None = None,
    ) -> list[Vacancy]:
        """2-стадийная загрузка: поиск + догрузка полных карточек `GET /vacancies/{id}`."""
        items = self.fetch_vacancies(query)
        hydrated: list[Vacancy] = []
        fetched_details = 0
        for vac in items:
            should_hydrate = fetched_details < detail_limit and (pre_filter is None or pre_filter(vac))
            if should_hydrate:
                try:
                    hydrated.append(self.fetch_vacancy_detail(vac.vacancy_id))
                    fetched_details += 1
                    continue
                except HumanInterventionRequired:
                    raise
                except RuntimeError:
                    # При временной ошибке на одной карточке сохраняем сниппет 1-й стадии
                    pass
            hydrated.append(vac)
        return hydrated

    def submit_negotiation(
        self,
        vacancy_id: str,
        resume_id: str,
        message: str = "",
    ) -> dict[str, Any]:
        """Отправляет отклик через официальный документированный OAuth 2.0 метод `POST /negotiations`.

        Никаких ретраев при `403`/бизнес-ошибках; при сетевом обрыве поднимает `UncertainSubmissionError`.
        """
        token = self._effective_token()
        if not token:
            raise AuthRequiredError("Для POST /negotiations требуется действующий OAuth-токен hh.ru")

        self.rate_limiter.acquire()
        form_data: dict[str, str] = {
            "vacancy_id": vacancy_id,
            "resume_id": resume_id,
        }
        if message.strip():
            form_data["message"] = message.strip()
        encoded = urllib.parse.urlencode(form_data).encode("utf-8")
        req = urllib.request.Request(
            f"{self.BASE_URL}/negotiations",
            data=encoded,
            method="POST",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
                "HH-User-Agent": self.hh_user_agent,
                "Authorization": f"Bearer {token}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                status = int(getattr(resp, "status", 201))
                return {
                    "submitted": True,
                    "status": status,
                    "vacancy_id": vacancy_id,
                    "resume_id": resume_id,
                }
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            classified = classify_hh_api_error(exc.code, body)
            if exc.code == 403 or classified["code"] in {
                "HH_API_CAPTCHA_REQUIRED",
                "HH_API_TEST_REQUIRED",
                "HH_API_ALREADY_APPLIED",
                "HH_API_RESUME_VISIBILITY_CONFLICT",
                "HH_API_LIMIT_EXCEEDED",
                "HH_API_APPLICATION_DENIED",
                "HH_API_PAYMENT_REQUIRED",
                "HH_API_INVALID_VACANCY",
                "HH_API_RESUME_NOT_FOUND",
            }:
                raise HumanInterventionRequired(
                    reason=f"HH_API_FORBIDDEN_OR_CAPTCHA:{classified['code']} (HTTP {exc.code})",
                    vacancy_id=vacancy_id,
                    action_url=f"https://hh.ru/vacancy/{vacancy_id}",
                    details={
                        "error_code": classified["code"],
                        "error_type": classified["error_type"],
                        "error_value": classified["error_value"],
                        "human_guidance": classified["human_guidance"],
                        "body_preview": body[:300],
                    },
                ) from exc
            raise RuntimeError(f"HH API POST /negotiations HTTP {exc.code}: {body[:300]}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise UncertainSubmissionError(
                f"Сетевой обрыв после POST /negotiations ({vacancy_id}): {exc}"
            ) from exc

    def health_check(self) -> dict[str, Any]:
        """Лёгкая проверка доступности публичного API `api.hh.ru`."""
        try:
            payload = self._request_json("/vacancies", params={"text": "python", "per_page": 1})
            return {"ok": True, "status": "reachable", "found": int(payload.get("found", 0))}
        except HumanInterventionRequired as exc:
            return {"ok": False, "status": "challenge_or_forbidden", "error": str(exc)}
        except RuntimeError as exc:
            return {"ok": False, "status": "unreachable", "error": str(exc)}
