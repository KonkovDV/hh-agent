"""Официальный адаптер api.hh.ru (OAuth 2.0, rate limit, без обхода CAPTCHA/403)."""

from __future__ import annotations

import contextlib
import html
import json
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from hh_agent.domain.errors import (
    AuthRequiredError,
    HumanInterventionRequired,
    UncertainSubmissionError,
)
from hh_agent.domain.models import SearchQuerySpec, Vacancy

from .loaders import load_vacancies, vacancy_from_dict

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\f\v]+")
_NEWLINE_RE = re.compile(r"\n{3,}")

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


def strip_hh_html(raw: str | None) -> str:
    """Очищает HTML (`<highlighttext>`, `<p>`, `<li>`, `<br>`) и HTML-сущности из ответов api.hh.ru."""
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</li>", "\n", text)
    text = _TAG_RE.sub(" ", text)
    text = "\n".join(_WS_RE.sub(" ", line).strip() for line in text.splitlines())
    return _NEWLINE_RE.sub("\n\n", text).strip()


def normalize_hh_work_format(item: dict) -> str:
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
        self._path.write_text(json.dumps(asdict(token), ensure_ascii=False), encoding="utf-8")
        if os.name != "nt":
            os.chmod(self._path, 0o600)


def require_token(store: TokenStore, now: float | None = None) -> TokenData:
    ts = time.time() if now is None else now
    token = store.load()
    if token is None or (token.expires_at > 0 and token.expires_at <= ts):
        raise AuthRequiredError("Отсутствует или истёк OAuth-токен hh.ru")
    return token


class TokenBucketRateLimiter:
    """Простой потокобезопасный (single-process) Token Bucket с безопасным джиттером."""

    def __init__(self, rps: float = 1.0, burst: int = 2, jitter_seconds: float = 0.15) -> None:
        self.rps = max(0.05, rps)
        self.capacity = max(1, burst)
        self.tokens = float(self.capacity)
        self.jitter_seconds = max(0.0, jitter_seconds)
        self._last_refill = time.monotonic()

    def acquire(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_refill
        self.tokens = min(float(self.capacity), self.tokens + elapsed * self.rps)
        self._last_refill = now
        if self.tokens < 1.0:
            wait = (1.0 - self.tokens) / self.rps
            if self.jitter_seconds > 0:
                wait += random.uniform(0.0, self.jitter_seconds)
            time.sleep(wait)
            self.tokens = 0.0
            self._last_refill = time.monotonic()
        else:
            self.tokens -= 1.0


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
    (НИКАКОГО обхода защиты, подмены User-Agent или прокси-эвейжна).
    """

    BASE_URL = "https://api.hh.ru"

    def __init__(
        self,
        access_token: str | None,
        hh_user_agent: str = "hh-agent/1.2.0 (contact: local-user@example.invalid)",
        rate_limiter: TokenBucketRateLimiter | None = None,
        max_retries: int = 3,
    ) -> None:
        self.access_token = access_token
        self.hh_user_agent = hh_user_agent
        self.rate_limiter = rate_limiter or TokenBucketRateLimiter(rps=1.0, burst=2)
        self.max_retries = max_retries

    def _request_json(
        self,
        path: str,
        params: dict[str, str | int] | None = None,
        method: str = "GET",
    ) -> dict:
        url = f"{self.BASE_URL}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"

        headers = {
            "Accept": "application/json",
            "HH-User-Agent": self.hh_user_agent,
        }
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"

        last_err: Exception | None = None
        for attempt in range(self.max_retries):
            self.rate_limiter.acquire()
            req = urllib.request.Request(url, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                if exc.code == 403 or "captcha_required" in body.lower():
                    raise HumanInterventionRequired(
                        reason=f"HH_API_FORBIDDEN_OR_CAPTCHA (HTTP {exc.code})",
                        action_url="https://hh.ru",
                        details={"body_preview": body[:300]},
                    ) from exc
                if exc.code in {429, 500, 502, 503, 504} and attempt < self.max_retries - 1:
                    wait = min(16.0, (2 ** attempt) + random.uniform(0.1, 0.5))
                    if exc.code == 429 and exc.headers is not None:
                        ra = exc.headers.get("Retry-After")
                        if ra is not None:
                            with contextlib.suppress(ValueError):
                                wait = min(30.0, max(0.5, float(ra)))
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

    def health_check(self) -> dict[str, Any]:
        """Лёгкая проверка доступности публичного API `api.hh.ru`."""
        try:
            payload = self._request_json("/vacancies", params={"text": "python", "per_page": 1})
            return {"ok": True, "status": "reachable", "found": int(payload.get("found", 0))}
        except HumanInterventionRequired as exc:
            return {"ok": False, "status": "challenge_or_forbidden", "error": str(exc)}
        except RuntimeError as exc:
            return {"ok": False, "status": "unreachable", "error": str(exc)}
