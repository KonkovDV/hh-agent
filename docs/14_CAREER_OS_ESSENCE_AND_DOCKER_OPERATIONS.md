---
title: "14. Глубокая суть hh-agent: замкнутая Personal Career OS (v1.1.0) и работа в Docker"
doc_id: "14"
status: active
version: "1.1.0"
last_updated: "2026-12-26"
---

[← Карта документов](README.md) · [README](../README.md) · [← 13](13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md) · [15 →](15_FSP_TALENT_GITHUB_AND_PRODUCT_RADAR_SOTA.md)

# 14. Глубокая суть `hh-agent`: замкнутая Personal Career OS (`v1.1.0`) и работа в Docker

## 1. Почему «просто автооткликатель» мёртв в 2026–2028 годах

Большинство скриптов для поиска работы оптимизируют **неправильную метрику** — число кликов «Откликнуться» в сутки. Но на `hh.ru` конца 2026 года найм — это **двусторонний конвейер с жёсткими узкими местами**:

- У работодателя есть дешёвые фильтры, ML-сортировка откликов, 10-рубричный LLM-судья (59% поисков упираются в бюджет оценок), 5-волновый Глубокий поиск и рекрутер с 6–8 секундами на превью.
- У кандидата есть **конечное число** релевантных вакансий в день (`M_rel`), **конечное внимание** на подготовку к интервью и **высокая цена ошибки** (выгорание ATS-слотов у холдинга, потеря доверия при галлюцинациях в письме, риск блокировки).

Следовательно, смысл `hh-agent` — не «отправить больше писем», а **управлять четырьмя замкнутыми контурами личной карьерной операционной системы (Personal Career OS)**:

```mermaid
flowchart LR
    L1["1. Pull Visibility<br/>(8-Reader Twin, 42d, Atomicity)"] --> L2["2. Push Precision<br/>(OSINT, BM25+RRF, Portfolio Planner)"]
    L2 --> L3["3. Dialogue & Conversion<br/>(Anti-Slop, Chat Co-Pilot, Svod Loop, Prep Pack)"]
    L3 --> L4["4. Learning & Governance<br/>(Kanban Outcomes, Bandit, Notary OFF == ON, Merkle)"]
    L4 --> L1
```

| Контур | Главный вопрос кандидата | Механизмы `hh-agent v1.1.0` |
|---|---|---|
| **1. Pull Visibility** | «Почему рекрутеры вообще не находят моё резюме?» | `HH8ReaderDigitalTwin`, `ReverseDeepSearchSimulator` (5 волн), `CitationAtomicityAuditor`, `UnifiedProfileAuditor`, `ResumeFreshnessScheduler` |
| **2. Push Precision** | «Куда стоит вложить внимание сегодня, а что — ghost-ловушка?» | `EmployerOSINTEngine`, `EmployerGroupResolver`, `ReciprocalRankFusionRanker`, `PrecisionPortfolioPlanner`, `ActionableRecourseEngine` |
| **3. Dialogue & Conversion** | «Как быстро и честно пройти ИИ-чат и технический скрининг?» | `AntiSlopLinter`, `ClaimVerifier`, `EmployerChatCoPilot` + память `clarifications` (Svod loop), `ZeroFabricationResumeAdapter`, `InterviewPrepEngine` (строго до собеседования!) |
| **4. Learning & Governance** | «Как учиться на реальных ответах рынка без потери контроля и ПДн?» | Интерактивный `KanbanTrackerEngine`, `ThompsonSamplingRouter` (incremental + delayed censoring), `FunnelDiagnosticsEngine`, `safety/notary.py` (`OFF == ON`), `MandateAuthority` + Outbox, JCS/Merkle, SARIF 2.1.0 |

## 2. Что добавлено в `v1.1.0` (Web Control Center как единая Career OS)

В [`src/hh_agent/interfaces/web_dashboard.py`](../src/hh_agent/interfaces/web_dashboard.py) все четыре контура собраны в **6 защищённых вкладок** на чистом Python 3.12+ stdlib (строгий CSP без inline `<script>`, DOM без `innerHTML`, `X-HH-Agent-CSRF`, `Origin` guard, fail-closed Bearer для не-loopback хостов):

1. **Mission & Queue** — загрузка демо-кейсов (`POST /api/demo/seed`), суточный расчёт `PrecisionPortfolioPlanner` (`POST /api/plan-day`), SLA-напоминания и карточки HITL-ревью (копирование письма, ссылка `hh.ru`, `Approve` с `MandateAuthority`, `Twin + Recourse`, `Prep Pack`, `ATS HTML`, `Reject`).
2. **Kanban & Funnel** — живые KPI, 5 колонок канбана и **кнопки разрешённых FSM-переходов** прямо на карточке (`VIEWED`, `CHAT_AI_FOLLOWUP`, `INVITED`, `REJECTED`, `WITHDRAWN`), которые атомарно обновляют `state_events` и `ThompsonSamplingRouter`.
3. **Multi-Source Ingest** — 2-стадийный поиск `api.hh.ru` (требует `HH_ACCESS_TOKEN` после ограничений 04.2026), разбор постов Telegram (`POST /api/ingest/telegram`), **прямая вставка любой JD** с сайта компании или из почты (`POST /api/ingest/jd`), пакетный разбор (`POST /api/ingest/batch`) и демо-засев.
4. **Twin, ATS & Recourse** — выбор любой сохранённой вакансии, одновременный расчёт `HH8ReaderDigitalTwin` + `ZeroFabricationResumeAdapter` + `ActionableRecourseEngine` (`POST /api/recourse`) и открытие print-ready ATS HTML через авторизованный `Blob`.
5. **Interview Prep & Chat** — сборка полного `InterviewPrepPack` (`POST /api/prep/pack`), **тренировочная оценка ответов 0–10** (`POST /api/prep/evaluate`), черновик ответа для ИИ-чата и **управление памятью разъяснений Svod loop** (`GET/POST /api/clarifications`).
6. **Profile, Import & System** — **Zero-Fabrication импорт своего резюме** прямо из браузера (`POST /api/profile/preview`, затем `POST /api/profile/import` с `revision`, сохраняется в Docker volume `/home/hhagent/outputs/candidate_profile.local.json`), проверка `audit_chain_ok` / `state_event_consistency_ok` / Merkle root / рук бандита, аудит Единого профиля и выгрузка **OWASP-безопасного CSV** (`GET /api/export/csv`) и **OASIS SARIF 2.1.0** (`GET /api/export/sarif`).

### Разблокировка в браузере для Docker (`--host 0.0.0.0`)

Сервер внутри контейнера привязан к `0.0.0.0` (снаружи проброшен строго на `127.0.0.1:8787:8787`). По правилу fail-closed (`ADR-004`) без `HH_AGENT_MCP_TOKEN` он не запускается, а `/api/*` без заголовка `Authorization: Bearer <token>` возвращает `HTTP 401`. В браузере автоматически открывается панель ввода токена; значение хранится **только в `sessionStorage` вкладки**, а скачивание CSV/SARIF/ATS HTML выполняется через авторизованный `fetch()` + `Blob`.

## 3. Работа в Docker за 1 минуту

### Запуск

```powershell
# Windows PowerShell:
.\start-docker.ps1
# С Telegram HITL-ботом (при заполненных TG_BOT_TOKEN и TG_ADMIN_CHAT_ID в .env):
.\start-docker.ps1 -WithTelegram
```

```bash
# Linux / macOS:
./start-docker.sh
# С Telegram HITL-ботом:
./start-docker.sh --with-telegram
```

Скрипт:
1. Создаёт локальный `.env` (gitignored) из `.env.example`, если его ещё нет.
2. Автоматически генерирует случайный `HH_AGENT_MCP_TOKEN` (значение **не печатается** в консоль).
3. Собирает образ [`deploy/Dockerfile`](../deploy/Dockerfile) (с зафиксированным `@sha256:` digest, `HEALTHCHECK` на `/health` и непривилегированным пользователем `hhagent`) и запускает [`deploy/docker-compose.yml`](../deploy/docker-compose.yml) с `--wait`. Для пользовательского конфига укажите `HH_AGENT_CONFIG_FILE=../config/config.local.toml` в `.env`.

### Адреса

- Web Control Center (Career OS): `http://127.0.0.1:8787/`
- Health check (без секретов): `http://127.0.0.1:8787/health`
- Совмещённый MCP (Streamable HTTP, нужен `Authorization: Bearer <HH_AGENT_MCP_TOKEN>`): `http://127.0.0.1:8787/mcp`
- Zero-PII A2A Agent Card: `http://127.0.0.1:8787/.well-known/agent.json`

### Переход от демо-профиля к своему резюме за 60 секунд

1. Откройте `http://127.0.0.1:8787/` и вставьте значение `HH_AGENT_MCP_TOKEN` из `.env` в панель разблокировки.
2. Перейдите на вкладку **Profile, Import & System**, вставьте ваше резюме (hh.ru JSON или Markdown/TXT) и нажмите **«Импортировать без фабрикации»** — профиль сохранится в Docker volume `hh-agent-state` (`/home/hhagent/outputs/candidate_profile.local.json`) и переживёт перезапуски контейнера.
3. Нажмите **«Загрузить демо-кейсы»** (если хотите проверить интерфейс сразу) или добавьте реальные вакансии через **Multi-Source Ingest** (прямой JD, пост из Telegram или `api.hh.ru`).

### Полезные команды обслуживания

```bash
# Статус и логи
docker compose -f deploy/docker-compose.yml ps
docker compose -f deploy/docker-compose.yml logs -f hh-agent-web

# Разовые CLI-команды внутри того же volume (профиль cli)
docker compose -f deploy/docker-compose.yml --profile cli run --rm hh-agent verify-audit --db /home/hhagent/outputs/hh_agent.db
docker compose -f deploy/docker-compose.yml --profile cli run --rm hh-agent verify-consistency --db /home/hhagent/outputs/hh_agent.db
docker compose -f deploy/docker-compose.yml --profile cli run --rm hh-agent diagnose-funnel --db /home/hhagent/outputs/hh_agent.db

# Остановка (данные сохраняются в volume hh-agent-state)
docker compose -f deploy/docker-compose.yml down
```

Связанные документы: [13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md](13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md), [ADR-004](adr/ADR-004-read-only-mcp-and-zero-pii-boundaries.md), [SECURITY.md](../SECURITY.md), [LIMITS.md](../LIMITS.md).
