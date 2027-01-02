"""Официальный OAuth 2.0 клиент для api.hh.ru (Authorization Code + автообновление refresh_token)."""

from __future__ import annotations

import hmac
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hh_agent import __version__

from .hh_api_adapter import TokenData, TokenStore

HH_OAUTH_AUTHORIZE_URL = "https://hh.ru/oauth/authorize"
HH_OAUTH_TOKEN_URL = "https://api.hh.ru/token"
DEFAULT_HH_TOKEN_PATH = Path("outputs/hh_oauth_token.json")


@dataclass(frozen=True)
class HHOAuthConfig:
    client_id: str = ""
    client_secret: str = ""
    redirect_uri: str = "http://127.0.0.1:8787/api/hh/oauth/callback"
    token_path: Path = DEFAULT_HH_TOKEN_PATH
    user_agent: str = f"hh-agent/{__version__} (contact: local-user@example.invalid)"

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id.strip() and self.client_secret.strip())


class HHOAuthClient:
    """Управляет официальным OAuth 2.0 циклом hh.ru на чистом Python stdlib.

    Секреты (client_secret, access_token, refresh_token) не логируются и не возвращаются в status().
    """

    def __init__(self, config: HHOAuthConfig, *, timeout_sec: float = 20.0) -> None:
        self.config = config
        self.timeout_sec = timeout_sec
        self.store = TokenStore(config.token_path)

    @staticmethod
    def issue_state() -> str:
        return secrets.token_urlsafe(24)

    @staticmethod
    def verify_state(expected: str, received: str) -> bool:
        if not expected or not received:
            return False
        return hmac.compare_digest(
            expected.encode("utf-8", "surrogatepass"),
            received.encode("utf-8", "surrogatepass"),
        )

    def build_authorize_url(self, state: str) -> str:
        if not self.config.client_id.strip():
            raise ValueError("Не задан HH_CLIENT_ID для официального OAuth 2.0 hh.ru")
        params = {
            "response_type": "code",
            "client_id": self.config.client_id.strip(),
            "redirect_uri": self.config.redirect_uri.strip(),
            "state": state,
        }
        return f"{HH_OAUTH_AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"

    def _post_token_form(self, form: dict[str, str], *, now: float | None = None) -> TokenData:
        if not self.config.is_configured:
            raise ValueError("Не заданы HH_CLIENT_ID и HH_CLIENT_SECRET для обмена токена hh.ru")
        encoded = urllib.parse.urlencode(form).encode("utf-8")
        req = urllib.request.Request(
            HH_OAUTH_TOKEN_URL,
            data=encoded,
            method="POST",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "HH-User-Agent": self.config.user_agent,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                raw = resp.read(4 * 1024 * 1024 + 1)
                if len(raw) > 4 * 1024 * 1024:
                    raise RuntimeError("Ответ OAuth hh.ru превышает лимит 4 МиБ")
                payload = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read(4096).decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"OAuth hh.ru HTTP {exc.code}: {body}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"Сетевая ошибка OAuth hh.ru: {exc}") from exc

        if not isinstance(payload, dict) or not str(payload.get("access_token") or "").strip():
            raise RuntimeError("Ответ OAuth hh.ru не содержит access_token")

        ts = time.time() if now is None else now
        expires_in_raw = payload.get("expires_in", 0)
        try:
            expires_in = float(expires_in_raw)
        except (TypeError, ValueError):
            expires_in = 0.0
        expires_at = (ts + expires_in) if expires_in > 0 else 0.0
        token = TokenData(
            access_token=str(payload["access_token"]).strip(),
            refresh_token=(
                str(payload["refresh_token"]).strip()
                if payload.get("refresh_token")
                else None
            ),
            expires_at=expires_at,
        )
        self.store.save(token)
        return token

    def exchange_code(self, code: str, *, now: float | None = None) -> TokenData:
        cleaned = code.strip()
        if not cleaned:
            raise ValueError("Отсутствует OAuth authorization code")
        return self._post_token_form(
            {
                "grant_type": "authorization_code",
                "client_id": self.config.client_id.strip(),
                "client_secret": self.config.client_secret.strip(),
                "redirect_uri": self.config.redirect_uri.strip(),
                "code": cleaned,
            },
            now=now,
        )

    def refresh_access_token(self, refresh_token: str, *, now: float | None = None) -> TokenData:
        cleaned = refresh_token.strip()
        if not cleaned:
            raise ValueError("Отсутствует refresh_token")
        return self._post_token_form(
            {
                "grant_type": "refresh_token",
                "client_id": self.config.client_id.strip(),
                "client_secret": self.config.client_secret.strip(),
                "refresh_token": cleaned,
            },
            now=now,
        )

    def get_valid_access_token(
        self,
        *,
        env_token: str | None = None,
        now: float | None = None,
        skew_seconds: float = 120.0,
    ) -> tuple[str | None, str]:
        """Возвращает (access_token, source), автоматически обновляя истёкший OAuth-токен."""
        ts = time.time() if now is None else now
        stored = self.store.load()
        if stored is not None and stored.access_token:
            if stored.expires_at <= 0 or stored.expires_at > (ts + skew_seconds):
                return stored.access_token, "oauth_store"
            if stored.refresh_token and self.config.is_configured:
                refreshed = self.refresh_access_token(stored.refresh_token, now=ts)
                return refreshed.access_token, "oauth_refreshed"
        if env_token and env_token.strip():
            return env_token.strip(), "env_token"
        return None, "none"

    def status(self, *, env_token: str | None = None, now: float | None = None) -> dict[str, Any]:
        """Возвращает Zero-Secret статус подключения официального OAuth 2.0 hh.ru."""
        ts = time.time() if now is None else now
        stored = self.store.load()
        expires_in_sec: int | None = None
        source = "none"
        connected = False
        has_refresh = False
        if stored is not None and stored.access_token:
            has_refresh = bool(stored.refresh_token)
            if stored.expires_at > 0:
                expires_in_sec = int(round(stored.expires_at - ts))
            if stored.expires_at <= 0 or stored.expires_at > ts:
                connected = True
                source = "oauth_store"
            elif has_refresh and self.config.is_configured:
                connected = True
                source = "oauth_refresh_ready"
        elif env_token and env_token.strip():
            connected = True
            source = "env_token"

        return {
            "oauth_configured": self.config.is_configured,
            "connected": connected,
            "source": source,
            "has_refresh_token": has_refresh,
            "expires_in_sec": expires_in_sec,
            "redirect_uri": self.config.redirect_uri,
            "token_file_exists": self.config.token_path.is_file(),
        }
