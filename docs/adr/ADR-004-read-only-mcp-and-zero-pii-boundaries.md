---
title: "ADR-004 — Граница read-only MCP, Zero-PII и защита Web UI / Telegram"
status: accepted
date: "2026-12-26"
last_updated: "2026-12-26"
---

# ADR-004: Граница read-only MCP, Zero-PII и защита Web UI / Telegram

[← Список ADR](README.md) · [Карта документов](../README.md)

## Контекст

В `v0.10.0`–`v1.0.0` к ядру подключены три интерактивные поверхности: внешний протокол Model Context Protocol (MCP `2025-11-25`), локальный Web Control Center и Telegram HITL-бот. Каждая поверхность создаёт свой класс угроз: утечка ПДн во внешний контекст LLM-агента, DNS-rebinding, CSRF/XSS в браузере и подделка одобрений в мессенджере.

## Решение

1. **Строго read-only MCP.** Все 21 инструмент в [`mcp_server.py`](../../src/hh_agent/interfaces/mcp_server.py) помечены `annotations.readOnlyHint=true`, `destructiveHint=false`, `idempotentHint=true`, `openWorldHint=false`. Ни один MCP-инструмент не отправляет отклики и не меняет внешнее состояние.
2. **Zero-PII ресурсы и A2A.** Все 6 статических ресурсов `hh-agent://...`, шаблон `hh-agent://slots/{resume_id}` и `GET /.well-known/agent.json` не содержат ФИО, email, телефонов или Telegram-хэндлов (`C-50`, `C-18`).
3. **Защита HTTP/Web-поверхности.**
   - `mcp_http.py` и `web_dashboard.py` проверяют заголовок `Origin` (anti-DNS-rebinding) и **fail-closed** отказываются запускаться на не-loopback адресах (включая Docker `--host 0.0.0.0`) без Bearer-токена (`C-52`, `C-57`).
   - Web Control Center выставляет строгий CSP (`script-src 'self'`, без inline `<script>`), рендерит DOM только через `createElement` + `textContent` (без `innerHTML`) и требует `X-HH-Agent-CSRF` (`hmac.compare_digest`) на всех `POST /api/*`.
4. **Изоляция Telegram HITL.** `TelegramNotifier` и `TelegramInteractiveBot` игнорируют любые обновления вне `TG_ADMIN_CHAT_ID`, проверяют одноразовый callback nonce через `hmac.compare_digest` и не включают `bot_token` в сообщения об ошибках (`C-55`, `C-56`).

## Последствия

- Внешние ИИ-агенты безопасно используют аналитику, 8-Reader симулятор и канбан-сводку, не получая доступа к ПДн и праву отправки.
- Пользователь Docker Compose обязан явно задать `HH_AGENT_MCP_TOKEN` в `.env`.
- Подробный протокол приведён в [`12_MCP_AGENT_INTEGRATION.md`](../12_MCP_AGENT_INTEGRATION.md) и [`13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md`](../13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md).
