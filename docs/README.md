---
title: "Карта документации hh-agent"
status: active
version: "1.0.0"
last_updated: "2026-12-26"
tags: [hh-agent, documentation, diataxis, architecture, mcp]
---

# Карта документации `hh-agent`

[README (RU)](../README.md) · [README (EN)](../README.en.md) · [Реестр утверждений](../CLAIMS_REGISTRY.md) · [Границы](../LIMITS.md) · [ADR](adr/README.md)

Если есть три минуты, начните с [`../README.md`](../README.md), [`../CLAIMS_REGISTRY.md`](../CLAIMS_REGISTRY.md) и [`../LIMITS.md`](../LIMITS.md). Ниже вся документация сгруппирована по ролям, по схеме [Diátaxis](https://diataxis.fr/) и по типовым вопросам.

## По роли

| Кто читает | С чего начать | Дальше |
|---|---|---|
| Кандидат | [Быстрый старт в README](../README.md#быстрый-старт) | [Живой рабочий режим (13)](13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md), [8 читателей (11)](11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md), [«К Собесу!» / ATS (10)](10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md) |
| Разработчик | [ARCHITECTURE.md](../ARCHITECTURE.md), [Архитектура (02)](02_ARCHITECTURE_AND_SCHEMAS.md) | [Алгоритмы (03)](03_ALGORITHMS_AND_LOGIC.md), [14 закрытых швов (09)](09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md), [CONTRIBUTING](../CONTRIBUTING.md), [AGENTS](../AGENTS.md) |
| Безопасность и комплаенс (ИБ / 152-ФЗ) | [SECURITY](../SECURITY.md), [ADR-001](adr/ADR-001-verdict-ownership-and-notary-off-equals-on.md) | [Red-Team и Murder Board (05)](05_AUDIT_REDTEAM_MURDER_BOARD.md), [ADR-002](adr/ADR-002-hitl-dual-guard-and-signed-mandates.md), [LIMITS](../LIMITS.md) |
| Внешний ИИ-агент / MCP-интегратор | [Интеграция MCP (12)](12_MCP_AGENT_INTEGRATION.md), [Antigravity + Codex CLI (19)](19_DUAL_AGENT_ANTIGRAVITY_CODEX_AND_SOTA_BENCHMARKS_V160.md) | [ADR-004](adr/ADR-004-read-only-mcp-and-zero-pii-boundaries.md), [Конфиги MCP](../examples/mcp/), [A2A / W3C VC 2.0 (06)](06_OSINT_SOTA_2027_MASTERPLAN.md) |
| Исследователь / ML-инженер | [Исследование hh.ru (01)](01_RESEARCH_AND_HH_ENGINE.md) | [Precision-First математика (07)](07_PRECISION_FIRST_STRATEGY_2026_2028.md), [OSINT & RRF/PAVA/Bandit (06)](06_OSINT_SOTA_2027_MASTERPLAN.md), [Цифровой двойник (11)](11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md) |
| Исполнитель / AI-агент | [AGENTS.md](../AGENTS.md) | [Реестр утверждений](../CLAIMS_REGISTRY.md), [ADR](adr/README.md), [CHANGELOG](../CHANGELOG.md) |

## По типу (Diátaxis)

| Тип | Зачем | Документы |
|---|---|---|
| **Начать (Tutorial)** | запустить локально и увидеть результат | [Быстрый старт (RU)](../README.md#быстрый-старт), [Quick start (EN)](../README.en.md#quick-start), [GitHub Pages](https://konkovdv.github.io/hh-agent/) |
| **Сделать (How-to)** | решить конкретную задачу | [Runbook за 3 минуты (13)](13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md), [Подключение MCP-клиентов (12)](12_MCP_AGENT_INTEGRATION.md), [CONTRIBUTING](../CONTRIBUTING.md), [SUPPORT](../SUPPORT.md) |
| **Справочник (Reference)** | найти точный контракт, флаг или утверждение | [CLI и `.env` в README](../README.md#быстрый-старт), [CLAIMS_REGISTRY](../CLAIMS_REGISTRY.md), [LIMITS](../LIMITS.md), [SECURITY](../SECURITY.md), [CHANGELOG](../CHANGELOG.md), [BANNED_CLAIMS](../BANNED_CLAIMS.txt) |
| **Объяснение (Explanation)** | понять, почему архитектура устроена именно так | [ADR](adr/README.md), [01 Движок hh.ru](01_RESEARCH_AND_HH_ENGINE.md), [02 Архитектура](02_ARCHITECTURE_AND_SCHEMAS.md), [03 Алгоритмы](03_ALGORITHMS_AND_LOGIC.md), [04 Дорожная карта](04_MVP_ROADMAP_2027_2028.md), [05 Red-Team](05_AUDIT_REDTEAM_MURDER_BOARD.md), [06 OSINT/SOTA 2027](06_OSINT_SOTA_2027_MASTERPLAN.md), [07 Precision-First](07_PRECISION_FIRST_STRATEGY_2026_2028.md), [08 Порты KonkovDV](08_KONKOVDV_SOTA_INTEGRATION.md), [09 14 швов](09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md), [10 Product Radar](10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md), [11 8-Reader Twin](11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md) |

## По вопросу

| Вопрос | Где ответ |
|---|---|
| Как запустить проект одной командой? | [README → Быстрый старт](../README.md#быстрый-старт), [`start.ps1`](../start.ps1), [`start.sh`](../start.sh) |
| Почему LLM не принимает решение об отправке? | [ADR-001](adr/ADR-001-verdict-ownership-and-notary-off-equals-on.md), [`safety/notary.py`](../src/hh_agent/safety/notary.py) |
| Как работает защита от автоспама и подмены писем? | [ADR-002](adr/ADR-002-hitl-dual-guard-and-signed-mandates.md), [`safety/mandate_outbox.py`](../src/hh_agent/safety/mandate_outbox.py) |
| Почему в проекте ноль обязательных зависимостей? | [ADR-003](adr/ADR-003-zero-runtime-deps-and-zero-fabrication.md), [`pyproject.toml`](../pyproject.toml) |
| Как подключить Claude Desktop, Cursor, VS Code, Antigravity или Codex? | [12_MCP_AGENT_INTEGRATION.md](12_MCP_AGENT_INTEGRATION.md), [`examples/mcp/`](../examples/mcp/) |
| Что защищает Web Control Center и Telegram HITL-бот? | [ADR-004](adr/ADR-004-read-only-mcp-and-zero-pii-boundaries.md), [13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md](13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md), [SECURITY](../SECURITY.md) |
| Какие 8 механизмов читают резюме в `hh.ru`? | [01_RESEARCH_AND_HH_ENGINE.md](01_RESEARCH_AND_HH_ENGINE.md), [11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md](11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md) |
| Почему выбраны 10–25 точечных откликов в день, а не 200? | [07_PRECISION_FIRST_STRATEGY_2026_2028.md](07_PRECISION_FIRST_STRATEGY_2026_2028.md) |
| Откуда пришли JCS/Merkle, Mandate/Outbox, Recourse, SARIF и in-toto? | [08_KONKOVDV_SOTA_INTEGRATION.md](08_KONKOVDV_SOTA_INTEGRATION.md) |
| Как закрыты ACID, Zero-PII, crypto-shredding и отложенный фидбэк бандита? | [09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md](09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md) |
| Какие цифры подтверждены тестами, а что не заявляется? | [CLAIMS_REGISTRY.md](../CLAIMS_REGISTRY.md), [LIMITS.md](../LIMITS.md) |
| Как цитировать проект или сообщить об уязвимости? | [CITATION.cff](../CITATION.cff), [SECURITY.md](../SECURITY.md), [SUPPORT.md](../SUPPORT.md) |

## Хронология документов (`01`–`13`)

| № | Документ | Версия | Основной фокус |
|---|---|---|---|
| 01 | [01_RESEARCH_AND_HH_ENGINE.md](01_RESEARCH_AND_HH_ENGINE.md) | `v0.1.0` | 8 читателей `hh.ru`, 10 рубрик судьи, 18 слайдов «Глубокого поиска», опенсорс-обзор |
| 02 | [02_ARCHITECTURE_AND_SCHEMAS.md](02_ARCHITECTURE_AND_SCHEMAS.md) | `v0.1.0` | Гексагональные слои, 16-состоятельный FSM, SQLite/PostgreSQL схемы |
| 03 | [03_ALGORITHMS_AND_LOGIC.md](03_ALGORITHMS_AND_LOGIC.md) | `v0.1.0` | Формулы, псевдокод и краевые случаи конвейера |
| 04 | [04_MVP_ROADMAP_2027_2028.md](04_MVP_ROADMAP_2027_2028.md) | `v0.1.0` | Дорожная карта 2026–2028, экономика токенов, матрица рисков |
| 05 | [05_AUDIT_REDTEAM_MURDER_BOARD.md](05_AUDIT_REDTEAM_MURDER_BOARD.md) | `v0.3.0` | 6-ролевой аудит, триаж P0/P1/P2, Murder Board, SSRF/OWASP/152-ФЗ |
| 06 | [06_OSINT_SOTA_2027_MASTERPLAN.md](06_OSINT_SOTA_2027_MASTERPLAN.md) | `v0.4.0` | OSINT работодателя, ИНН ФНС, BM25+RRF, PAVA, Thompson Sampling, A2A/VC 2.0 |
| 07 | [07_PRECISION_FIRST_STRATEGY_2026_2028.md](07_PRECISION_FIRST_STRATEGY_2026_2028.md) | `v0.5.0` | Математика precision-first стратегии, 4 режима, симулятор и диагностика воронки |
| 08 | [08_KONKOVDV_SOTA_INTEGRATION.md](08_KONKOVDV_SOTA_INTEGRATION.md) | `v0.6.0` | 8 SOTA-механизмов из `KonkovDV/*` (JCS/Merkle, Notary, Mandate, Recourse, SARIF, in-toto) |
| 09 | [09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md](09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md) | `v0.7.0` | 14 закрытых швов (ACID, crypto-shredding, Discounted TS, Conformal, холдинги) |
| 10 | [10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md](10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md) | `v0.8.0` | Разбор «К Собесу!» и Product Radar: ATS-адаптация, подготовка, TG-парсер, канбан |
| 11 | [11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md](11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md) | `v0.9.0` | 5 структурных законов `hh.ru`, мультипликативная выживаемость, `HH8ReaderDigitalTwin` |
| 12 | [12_MCP_AGENT_INTEGRATION.md](12_MCP_AGENT_INTEGRATION.md) | `v0.10.0` / `v1.4.1` | MCP `2025-11-25`: 24 read-only инструмента (21 в `v0.10.0`), 6 Zero-PII ресурсов, 4 промпта, stdio/HTTP/`mcp-bridge` |
| 13 | [13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md](13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md) | `v1.0.0` | Web Control Center, Telegram HITL, `api.hh.ru` live sync, сравнение конкурентов, runbook |
| 14 | [14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md](14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md) | `v1.1.0` | 4-контурная Personal Career OS, 6-вкладочный UI, Bearer-разблокировка, Docker-стек |
| 15 | [15_FSP_TALENT_GITHUB_AND_PRODUCT_RADAR_SOTA.md](15_FSP_TALENT_GITHUB_AND_PRODUCT_RADAR_SOTA.md) | `v1.2.0` | SOTA из `FSP Talent`, GitHub и Product Radar: `SKILL_IMPLIES`, `career_gap`, пульс рынка, A–F, LaTeX/JSON Resume, 24 MCP |
| 16 | [16_EXTERNAL_SECURITY_AUDIT_HARDENING_V130.md](16_EXTERNAL_SECURITY_AUDIT_HARDENING_V130.md) | `v1.3.0` | Закрытие всех пунктов внешнего аудита: `Host`/DNS-rebinding, обязательные мандаты, двухшаговый HITL, нотариус, Telegram authz, MCP `2025-11-25` |
| 17 | [17_LIVE_HH_RU_DEPLOYMENT_AND_OLLAMA_V140.md](17_LIVE_HH_RU_DEPLOYMENT_AND_OLLAMA_V140.md) | `v1.4.0` | Живой мост `hh-agent mcp-bridge`, локальная Ollama в Docker (`host.docker.internal`), уточнённый аудитор профиля, `employer_name` и Zero-PII подпись |
| 18 | [18_AUDIT_FIXES_AND_STRICT_TYPING_V150.md](18_AUDIT_FIXES_AND_STRICT_TYPING_V150.md) | `v1.5.0` | Исправления `A-01`–`A-05`/`S-01`–`S-10`, миграция SQLite v2, `profile_rules.py`, 7-доменная таксономия JSON, `mypy --strict` + `py.typed` |
| 19 | [19_DUAL_AGENT_ANTIGRAVITY_CODEX_AND_SOTA_BENCHMARKS_V160.md](19_DUAL_AGENT_ANTIGRAVITY_CODEX_AND_SOTA_BENCHMARKS_V160.md) | `v1.6.0` | Двухагентный контур Antigravity + ChatGPT Codex CLI (`codex-live`), `sandbox_multidomain.json`, property/mock-HTTP/contract тесты, CI coverage gate и `release.yml` |
| — | [GLOSSARY.md](GLOSSARY.md) | `v1.6.0` | Словарь ключевых терминов `hh-agent` простыми словами |

## Архитектурные решения (`docs/adr/`)

| ADR | Решение | Статус |
|---|---|---|
| [ADR-001](adr/ADR-001-verdict-ownership-and-notary-off-equals-on.md) | Владение вердиктом и независимый нотариус (`OFF == ON`) | `accepted` |
| [ADR-002](adr/ADR-002-hitl-dual-guard-and-signed-mandates.md) | HITL по умолчанию, двойной guard и HMAC-мандаты с `outbox` | `accepted` |
| [ADR-003](adr/ADR-003-zero-runtime-deps-and-zero-fabrication.md) | Нулевые runtime-зависимости и политика Zero-Fabrication | `accepted` |
| [ADR-004](adr/ADR-004-read-only-mcp-and-zero-pii-boundaries.md) | Граница read-only MCP, Zero-PII и защита Web UI / Telegram | `accepted` |
