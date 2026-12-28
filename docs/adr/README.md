---
title: "Архитектурные решения (ADR)"
status: active
version: "1.12.0"
last_updated: "2026-12-29"
---

# Архитектурные решения (`docs/adr/`)

[← Карта документов](../README.md) · [README](../../README.md)

Короткие записи ключевых инженерных решений `hh-agent` (Architecture Decision Records). Каждое решение привязано к конкретным модулям и автоматическим проверкам в [`CLAIMS_REGISTRY.md`](../../CLAIMS_REGISTRY.md).

| ID | Решение | Ключевой модуль / проверка | Статус |
|---|---|---|---|
| [ADR-001](ADR-001-verdict-ownership-and-notary-off-equals-on.md) | Владение вердиктом и независимый нотариус (`OFF == ON`) | `safety/notary.py`, `tests/test_architecture_boundaries.py` | `accepted` |
| [ADR-002](ADR-002-hitl-dual-guard-and-signed-mandates.md) | HITL по умолчанию, двойной guard и подписанные мандаты | `safety/mandate_outbox.py`, `pipeline.py` | `accepted` |
| [ADR-003](ADR-003-zero-runtime-deps-and-zero-fabrication.md) | Чистый Python 3.12+ stdlib и Zero-Fabrication | `pyproject.toml`, `claim_verifier.py`, `resume_adapter.py` | `accepted` |
| [ADR-004](ADR-004-read-only-mcp-and-zero-pii-boundaries.md) | Read-only MCP, Zero-PII и защита Web UI / Telegram | `mcp_server.py`, `mcp_http.py`, `web_dashboard.py`, `notifiers.py` | `accepted` |
| [ADR-005](ADR-005-three-tier-launch-express-and-quota-routing.md) | Трёхуровневый запуск, 1-проходный Express и роутинг квот Gemini 4 | `express.py`, `llm_providers.py`, `site/try.html`, `deploy/docker-compose.https.yml` | `accepted` |
