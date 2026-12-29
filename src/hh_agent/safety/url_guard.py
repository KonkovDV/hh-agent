"""Проверка URL и DNS-ответов перед подключением к сервисам."""

from __future__ import annotations

import ipaddress
import socket
from typing import Final
from urllib.parse import urlsplit

from hh_agent.domain.errors import UnsafeUrlError

RU_LLM_ALLOWLIST_HOSTS: frozenset[str] = frozenset(
    {
        "ngw.devices.sberbank.ru",
        "gigachat.devices.sberbank.ru",
        "llm.api.cloud.yandex.net",
        "foundation-models.api.cloud.ru",
        "gpt.mwsapis.ru",
    }
)

_DOCKER_HOST_ALIAS: Final = "host.docker.internal"
_METADATA_ADDRESSES: Final = frozenset({
    ipaddress.ip_address("100.100.100.200"),  # Alibaba Cloud
    ipaddress.ip_address("fd00:ec2::254"),  # AWS EC2
})

_BLOCKED_HOSTS: frozenset[str] = frozenset(
    {
        "metadata.google.internal",
        "db",
        "api",
        "worker",
        "web",
        "proxy",
        "redis",
    }
)


_LOOPBACK_NAMES: Final[frozenset[str]] = frozenset({"localhost", "127.0.0.1", "::1"})


def is_loopback_host(host: str) -> bool:
    cleaned = host.strip().lower().strip("[]")
    if cleaned in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def _normalize_ip(addr: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    clean = addr.split("%", 1)[0]
    ip = ipaddress.ip_address(clean)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, allow_private: bool) -> bool:
    if ip.is_loopback:
        return not allow_private
    if ip in _METADATA_ADDRESSES or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        return True
    if ip.is_private:
        return not allow_private
    return False


def check_url_syntax(
    url: str,
    *,
    require_https: bool = True,
    allow_private: bool = False,
) -> str:
    raw = url.strip()
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise UnsafeUrlError(f"Недопустимая схема или отсутствует хост в URL: {raw[:80]}")
    if require_https and parts.scheme != "https" and not allow_private:
        raise UnsafeUrlError(f"Требуется HTTPS: {raw[:80]}")
    host = parts.hostname.lower().rstrip(".")
    is_docker_alias = allow_private and host == _DOCKER_HOST_ALIAS
    if not host or host in _BLOCKED_HOSTS or (host.endswith((".internal", ".localhost")) and not is_docker_alias):
        raise UnsafeUrlError(f"Запрещённый внутренний хост: {host}")
    if host == "localhost" and not allow_private:
        raise UnsafeUrlError("Обращение к localhost запрещено без allow_private=True")
    if host.endswith(".local") and not allow_private:
        raise UnsafeUrlError(f"Запрещённый .local хост: {host}")

    # Если хост указан как IP-литерал (включая IPv4-mapped IPv6)
    try:
        ip = _normalize_ip(host)
    except ValueError:
        return raw.rstrip("/")

    if _is_blocked_ip(ip, allow_private):
        raise UnsafeUrlError(f"Запрещённый IP-адрес: {ip}")
    if require_https and parts.scheme != "https" and not (allow_private and (ip.is_loopback or ip.is_private)):
        raise UnsafeUrlError(f"HTTP разрешён только для локального/частного адреса при allow_private=True: {raw[:80]}")
    return raw.rstrip("/")


def ensure_safe_url(
    url: str,
    *,
    require_https: bool = True,
    allow_private: bool = False,
    ru_cloud_only: bool = False,
    resolve_dns: bool = True,
) -> str:
    cleaned = check_url_syntax(url, require_https=require_https, allow_private=allow_private)
    parts = urlsplit(cleaned)
    host = (parts.hostname or "").lower().rstrip(".")

    is_local_allowed = False
    is_docker_alias = allow_private and host == _DOCKER_HOST_ALIAS
    if allow_private:
        if host == "localhost" or is_docker_alias:
            is_local_allowed = True
        else:
            try:
                ip = _normalize_ip(host)
                is_local_allowed = ip.is_loopback or ip.is_private
            except ValueError:
                is_local_allowed = False

    if ru_cloud_only and not is_local_allowed and host not in RU_LLM_ALLOWLIST_HOSTS:
        raise UnsafeUrlError(
            f"Трансграничный или неразрешённый LLM-хост '{host}' запрещён при ru_cloud_only=True (152-ФЗ ст. 12). "
            f"Разрешены: {', '.join(sorted(RU_LLM_ALLOWLIST_HOSTS))}"
        )

    if resolve_dns and is_docker_alias:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise UnsafeUrlError(f"Не удалось разрешить DNS для '{host}': {exc}") from exc
        if not infos:
            raise UnsafeUrlError(f"DNS-резолв '{host}' вернул пустой результат")
        for info in infos:
            ip = _normalize_ip(str(info[4][0]))
            if _is_blocked_ip(ip, allow_private=True) or not (ip.is_private or ip.is_loopback):
                raise UnsafeUrlError(
                    f"DNS-резолв '{host}' ведёт на небезопасный или публичный адрес: {ip}"
                )
    elif resolve_dns and not is_local_allowed:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise UnsafeUrlError(f"Не удалось разрешить DNS для '{host}': {exc}") from exc
        for info in infos:
            ip = _normalize_ip(str(info[4][0]))
            if _is_blocked_ip(ip, allow_private=False):
                raise UnsafeUrlError(f"DNS-резолв '{host}' ведёт на непубличный адрес: {ip}")

    return cleaned


def sanitize_external_action_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        return check_url_syntax(url, require_https=True, allow_private=False)
    except UnsafeUrlError:
        return None
