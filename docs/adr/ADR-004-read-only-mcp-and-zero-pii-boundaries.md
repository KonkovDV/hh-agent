---
title: "ADR-004 — Граница read-only MCP, Zero-PII и защита Web UI / Telegram"
status: accepted
date: "2026-12-26"
last_updated: "2026-12-29"
---

# ADR-004: Граница read-only MCP, Zero-PII и защита Web UI / Telegram

[← Список ADR](README.md) · [Карта документов](../README.md)

## Контекст

В `v0.10.0`–`v1.0.0` к ядру подключены три интерактивные поверхности: внешний протокол Model Context Protocol (MCP `2025-11-25`), локальный Web Control Center и Telegram HITL-бот. Каждая поверхность создаёт свой класс угроз: утечка ПДн во внешний контекст LLM-агента, DNS-rebinding, CSRF/XSS в браузере и подделка одобрений в мессенджере.

## Решение

1. **Строго read-only MCP.** Все **28 инструментов** (с `v1.16.0`; `24` в `v1.2.0`–`v1.15.0`, изначально `21` в `v0.10.0`) в [`mcp_server.py`](../../src/hh_agent/interfaces/mcp_server.py) помечены `annotations.readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`. Ни один MCP-инструмент не отправляет отклики и не меняет внешнее состояние.
2. **Zero-PII ресурсы и A2A.** Все 6 статических ресурсов `hh-agent://...`, шаблон `hh-agent://slots/{resume_id}` и `GET /.well-known/agent.json` не содержат ФИО, email, телефонов или Telegram-хэндлов (`C-50`, `C-18`).
3. **Защита HTTP/Web-поверхности и `mcp-bridge`.**
   - `mcp_http.py` и `web_dashboard.py` проверяют заголовок `Host` (`421 Misdirected Request` против DNS-rebinding), заголовок `Origin` (`403`), обязательный `Mcp-Session-Id` (`404` при отсутствии/невалидности, `GET /mcp -> 405`, запрет batch-массивов `400`), таймаут чтения `15.0s` и **fail-closed** отказываются запускаться на не-loopback адресах (включая Docker `--host 0.0.0.0`) без Bearer-токена (`C-52`, `C-57`, `C-74`, `C-76`, `C-84`).
   - Web Control Center выставляет строгий CSP (`script-src 'self'`, без inline `<script>`), рендерит DOM только через `createElement` + `textContent` (без `innerHTML`), применяет `sanitize_http_header()` против HTTP Response Splitting, требует `X-HH-Agent-CSRF` и проверяет CSRF/Bearer через Unicode-safe `safe_equal_str()` (`C-75`, `C-133`).
   - `mcp_bridge.py` (`hh-agent mcp-bridge`) и [`agent_connect.py`](../../src/hh_agent/infrastructure/agent_connect.py) (`hh-agent connect-agents`) подключают Antigravity, OpenAI Codex CLI, Claude Desktop, Cursor и VS Code к живому `/mcp`, читая токен из `.env` в рантайме (поддерживается UTF-8 BOM) без хранения секретов в JSON/TOML-конфигах (`C-89`, `C-92`, `C-152`).
   - Клиентская страница GitHub Pages [`site/try.html`](../../site/try.html) изолирована политикой `connect-src 'none'`, запрещающей любые исходящие сетевые запросы (`C-159`).
4. **Изоляция Telegram HITL.** `TelegramNotifier` и `TelegramInteractiveBot` проверяют `TG_ADMIN_CHAT_ID` и `TG_ADMIN_USER_ID` (`from.id`), запрещают approval-кнопки и `/approve` в группах (`require_private=True`), проверяют одноразовый callback nonce через `safe_equal_str()`, защищают `getUpdates` через `_poll_lock` и не включают `bot_token` в сообщения об ошибках (`C-55`, `C-56`, `C-79`).

## Последствия

- Внешние ИИ-агенты безопасно используют аналитику, 8-Reader симулятор и канбан-сводку, не получая доступа к ПДн и праву отправки.
- Пользователь Docker Compose обязан явно задать `HH_AGENT_MCP_TOKEN` в `.env`.
- Подробный протокол приведён в [`12_MCP_AGENT_INTEGRATION.md`](../12_MCP_AGENT_INTEGRATION.md) и [`13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md`](../13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md).
