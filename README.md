<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-on-dark.svg">
    <img src="docs/assets/logo.svg" alt="hh-agent" width="380">
  </picture>
</p>

<p align="center">
  <a href="README.en.md">English version</a> ·
  <a href="https://konkovdv.github.io/hh-agent/"><b>GitHub Pages</b></a> ·
  <a href="https://konkovdv.github.io/hh-agent/demo/resume-ats.html">Живой ATS-отчёт</a> ·
  <a href="https://konkovdv.github.io/hh-agent/demo/kanban-board.html">Канбан-доска</a> ·
  <a href="docs/README.md">Карта документов</a> ·
  <a href="CHANGELOG.md">Changelog</a>
</p>

<p align="center">
  <a href="https://github.com/KonkovDV/hh-agent/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/KonkovDV/hh-agent/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/KonkovDV/hh-agent/actions/workflows/codeql.yml"><img alt="CodeQL" src="https://github.com/KonkovDV/hh-agent/actions/workflows/codeql.yml/badge.svg?branch=main"></a>
  <a href="https://scorecard.dev/viewer/?uri=github.com/KonkovDV/hh-agent"><img alt="OpenSSF Scorecard" src="https://api.scorecard.dev/projects/github.com/KonkovDV/hh-agent/badge"></a>
  <a href="https://konkovdv.github.io/hh-agent/"><img alt="Pages" src="https://github.com/KonkovDV/hh-agent/actions/workflows/pages.yml/badge.svg?branch=main"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white">
  <img alt="Zero Runtime Deps" src="https://img.shields.io/badge/runtime%20deps-0-059669">
  <img alt="MCP 24 tools" src="https://img.shields.io/badge/MCP-24%20read--only%20tools-0f4c81">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green"></a>
  <a href="CITATION.cff"><img alt="Cite: CITATION.cff" src="https://img.shields.io/badge/cite-CITATION.cff-orange"></a>
</p>

# hh-agent

**Простыми словами.** Это ваш личный локальный «штурман» для поиска работы на `hh.ru`. Вместо массовой рассылки шаблонов он помогает **отбирать действительно подходящие вакансии, находить слабые места в резюме и готовить честные письма только по вашим реальным фактам**. Ничего не отправляется за вашей спиной (финальный клик — всегда ваш), все личные файлы остаются у вас на компьютере, обхода капч и антибота нет.

**Проблема.** Массовый слепой спам на `hh.ru` перестал работать: резюме проходит через **восемь независимых «читателей»** (булев поиск, ML-отбор со свежестью 42 дня, сортировка откликов, 10-рубричный LLM-судья, 5-волновый Глубокий поиск, ML-стаж в профессии, превью рекрутера за 6–8 секунд и антифрод Единого профиля). Размытые навыки снижают позицию, провал одного жёсткого условия обнуляет входящий Pull-канал, а придуманные LLM метрики ломают доверие на интервью.

**Что делает `hh-agent`.** Это комплаентный **HITL Assisted Co-Pilot** на **чистом Python 3.12+ stdlib** (ноль обязательных внешних зависимостей). Система моделирует двусторонний движок `hh.ru` (`HH8ReaderDigitalTwin`), строит precision-first портфель (10–25 точечных откликов вместо 200 слепых), переупаковывает резюме под ATS **без фабрикации опыта** (HTML, LaTeX `.tex`, JSON Resume v1), считает направленный граф навыков (`SKILL_IMPLIES`), `career_gap`, квартили рынка и 6-мерный `A–F` scorecard, проверяет пакеты изолированным нотариусом **`OFF == ON`**, ведёт журнал RFC 8785 / 6962 Merkle, запускает Docker Career OS + Telegram HITL-бот и отдаёт **24 read-only MCP-инструмента** (`2025-11-25`).

**Стадия.** Рабочий локальный релиз **`v1.6.0`** (`Development Status :: 3 - Alpha`, `mypy --strict`, PEP 561 `py.typed`, dual-agent `Antigravity` + `ChatGPT Codex CLI`). Режим по умолчанию — `approval` (двухшаговый HITL: одобрение черновика `APPROVED` → явное подтверждение отправки `SUBMITTED`). Все метрики в витрине и песочнице получены на **синтетических фикстурах и симуляторе**, а не на коммерческих живых откликах. Карта слоёв — [`ARCHITECTURE.md`](ARCHITECTURE.md), словарь простыми словами — [`docs/GLOSSARY.md`](docs/GLOSSARY.md), чего система не делает — [границы](LIMITS.md), как устроены решения — [ADR](docs/adr/README.md).

## Содержание

- [Место в контуре поиска работы](#место-в-контуре-поиска-работы)
- [За 30 секунд](#за-30-секунд)
- [Порядок решений и fail-closed инварианты](#порядок-решений-и-fail-closed-инварианты)
- [Откуда взяты решения](#откуда-взяты-решения)
- [Быстрый старт](#быстрый-старт)
- [Интерфейсы](#интерфейсы)
- [Цифры, которые можно проверить](#цифры-которые-можно-проверить)
- [Честная граница возможностей](#честная-граница-возможностей)
- [Трудные вопросы](#трудные-вопросы)
- [Структура репозитория](#структура-репозитория)
- [С чего начать](#с-чего-начать)
- [Участие, безопасность, поддержка и лицензия](#участие-безопасность-поддержка-и-лицензия)

## Место в контуре поиска работы

| Слой | За что отвечает |
|---|---|
| Движок `hh.ru` | Поиск, 8 читателей резюме, Единый профиль (с августа 2026), официальный OAuth 2.0 `api.hh.ru` |
| Массовые автооткликатели | Объёмные клики и генерация шаблонов (часто со stealth-браузером и риском блокировки или фабрикации) |
| **`hh-agent`** | Точечный отбор (`Precision-First`), аудит 8 читателей, Zero-Fabrication упаковка, `OFF == ON` нотариус, HITL-мандаты и read-only MCP |

Советующие LLM-подсказки не владеют вердиктом: при выключенном и включённом `advisory`-слое `outcome` и `passed` совпадают (`OFF == ON`, см. [`ADR-001`](docs/adr/ADR-001-verdict-ownership-and-notary-off-equals-on.md)).

## За 30 секунд

```mermaid
flowchart LR
    S["Источники: api.hh.ru (2-stage) / TG / фикстуры"] --> T0["Tier 0 + OSINT + Employer Cooldown"]
    T0 --> T1["Tier 1 (BM25 + RRF + SlotSelector)"]
    T1 --> J["Mirror HH-Judge (10 рубрик) + 8-Reader Twin"]
    J --> N["Notary OFF == ON + AntiSlop + ClaimVerifier"]
    N --> H["HITL Mandate (HMAC + nonce) + Outbox"]
    H --> UI["Web Control Center / Telegram Bot / review_queue"]
    UI --> DB["SQLite WAL (16-state ACID FSM + JCS/Merkle)"]
    MCP["Внешние ИИ-агенты (24 read-only MCP tools)"] --> DB
```

Каждый шаг пишется в единую SQLite WAL БД с атомарной транзакцией (`commit_transition_atomic`), редактированием ПДн до записи в Merkle-лог и проверкой целостности (`verify-audit`, `verify-consistency`).

## Порядок решений и fail-closed инварианты

Отсутствие данных, `403` или ошибка проверки не превращаются в автоматическое «отправить». Все переходы контролирует **16-состоятельный конечный автомат** (`src/hh_agent/domain/state_machine.py`):

| Состояние FSM | Когда выставляется | Считается в 24ч лимит? |
|---|---|---|
| `HARD_FILTERED` | Провал жёстких ворот `Tier 0` (чёрный список, ЗП ниже порога, формат, архив) | нет |
| `TIER1_REJECTED` / `JUDGE_REJECTED` | Низкий релевантный скор или детерминированное `cutoff`-вето | нет |
| `PAUSED_HUMAN_ACTION` | `403`, `captcha_required`, `has_test`, внешний `response_url` или эскалация | нет |
| `AWAITING_APPROVAL` | Пакет прошёл нотариус `OFF == ON`, ждёт подписи человека (`MandateAuthority`) | нет |
| `UNCERTAIN` | Таймаут или обрыв `POST` — слот **резервируется**, открывается `CircuitBreaker` | **да** |
| `SUBMITTED` | Зафиксировано подтверждённое действие (HITL-карточка или разрешённая отправка) | **да** |

Автоподача заблокирована двойным предохранителем: нужны одновременно `enable_real_apply=true`, `auto_apply_enabled=true` и `score >= auto_min_score` (`ADR-002`). В режиме по умолчанию (`approval`) оба флага выключены.

## Откуда взяты решения

| Наблюдение / исследование | Решение в `hh-agent` |
|---|---|
| Лекция hh team «Глубокий поиск» (22.11.2026) и 8 читателей резюме (59% поисков упираются в бюджет судьи, окно свежести 42 дня) | `HH8ReaderDigitalTwin`, `ReverseDeepSearchSimulator` (5 волн), `CitationAtomicityAuditor`, `ResumeFreshnessScheduler` ([docs/01](docs/01_RESEARCH_AND_HH_ENGINE.md), [docs/11](docs/11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md)) |
| 10 рубрик LLM-судьи hh.ru (Habr / AI Lab hh.ru): расчёт скора в коде, строгие цитаты и `cutoff` | `MirrorHHJudge` с проверкой `quote_names_criterion`, `is_cutoff` и детерминированным скором ([ADR-001](docs/adr/ADR-001-verdict-ownership-and-notary-off-equals-on.md)) |
| Конечное предложение релевантных вакансий и выгорание ATS | `PrecisionPortfolioPlanner`, `StrategySimulator` (`blind_spray_200` vs `precision_first_18` vs `pure_sniper_3`), `FunnelDiagnosticsEngine` ([docs/07](docs/07_PRECISION_FIRST_STRATEGY_2026_2028.md)) |
| OWASP LLM01 (indirect prompt injection) и 152-ФЗ (ПДн, трансграничность) | `PalermoVetoGate`, `PIIRedactor`, `OutputLeakGuard`, SSRF/`ru_cloud_only`, `purge_expired_data` с crypto-shredding ([docs/05](docs/05_AUDIT_REDTEAM_MURDER_BOARD.md), [SECURITY.md](SECURITY.md)) |
| RFC 8785 (JCS), RFC 6962/9162 (Merkle), OASIS SARIF 2.1.0, in-toto v1, A2A / W3C VC 2.0 | `jcs_merkle.py`, `mandate_outbox.py`, `notary.py`, `attestation_export.py`, `protocol_2027.py` ([docs/08](docs/08_KONKOVDV_SOTA_INTEGRATION.md), [docs/09](docs/09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md)) |
| `KonkovDV/fsp-talent`, `career-ops`, `Resume-Matcher` и Product Radar | Направленный граф `SKILL_IMPLIES`, `career_gap`, `neighbor_edge`, отзывчивость Уилсона, квартили ЗП / МРОТ 2026 / `fork_span`, 6-мерный `A–F` scorecard, экспорт LaTeX (`.tex`) / JSON Resume v1, предпросмотр `model_text` ([docs/15](docs/15_FSP_TALENT_GITHUB_AND_PRODUCT_RADAR_SOTA.md)) |
| Model Context Protocol (`2025-11-25`) | `MCPToolRegistry` (24 read-only инструмента, 6 Zero-PII ресурсов, 4 промпта, stdio `Content-Length`/NDJSON + Streamable HTTP) ([docs/12](docs/12_MCP_AGENT_INTEGRATION.md), [ADR-004](docs/adr/ADR-004-read-only-mcp-and-zero-pii-boundaries.md)) |
| Сравнение опенсорс-решений 2026 (`hh-bot`, `hh-applicant-tool`, `job-autopilot`, `applymate-jobcopilot`, `job-application-bot`) | Локальный Web Control Center + совмещённый `/mcp`, stdlib Telegram HITL-бот, 2-stage `api.hh.ru`, одношаговые лаунчеры ([docs/13](docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md)) |

## Быстрый старт

Требуется только **Python 3.12+** (обязательных внешних библиотек нет: `dependencies = []`).

### Windows (в один клик или PowerShell)

```powershell
# Двойной клик по start.bat или в PowerShell (с засевом демо-данных):
.\start.ps1 -SeedDemo
```

### Linux / macOS

```bash
./start.sh
```

Скрипты автоматически создают `.venv`, запускают `hh-agent init`, проверяют среду через `doctor` и открывают локальный **Web Control Center** на `http://127.0.0.1:8787/` с совмещённым MCP на `/mcp`.

### Пошагово со своим резюме и живой проверкой

```powershell
python -m pip install -e ".[dev]"
hh-agent init
hh-agent import-resume --file path/to/resume.json --out data/private/candidate_profile.json
hh-agent doctor --live --policy config/config.local.toml --profile data/private/candidate_profile.json --db outputs/hh_agent.db
hh-agent sync-live --query "Python FastAPI" --area 1 --per-page 20 --hydrate 8 --db outputs/hh_agent.db
hh-agent serve --with-mcp --open-browser --policy config/config.local.toml --profile data/private/candidate_profile.json --db outputs/hh_agent.db
# Опционально, в отдельном окне (при заданных TG_BOT_TOKEN и TG_ADMIN_CHAT_ID в .env):
hh-agent bot-telegram --policy config/config.local.toml --profile data/private/candidate_profile.json --db outputs/hh_agent.db
```

### Docker Compose (одна команда — рекомендовано для локальной работы)

Скрипт автоматически создаёт локальный `.env`, генерирует случайный `HH_AGENT_MCP_TOKEN` (значение не печатается в консоль), собирает образ с `HEALTHCHECK` и поднимает **Career OS Web Control Center** (`127.0.0.1:8787`) с совмещённым `/mcp` и постоянным volume `hh-agent-state`:

```powershell
# Windows PowerShell (опционально -WithTelegram при заданных TG_BOT_TOKEN и TG_ADMIN_CHAT_ID):
.\start-docker.ps1
```

```bash
# Linux / macOS:
./start-docker.sh
```

При ручном запуске `docker compose -f deploy/docker-compose.yml up -d --build --wait hh-agent-web` предварительно задайте `HH_AGENT_MCP_TOKEN` в `.env` (fail-closed защита для `--host 0.0.0.0` внутри контейнера; в браузере откроется панель ввода токена в `sessionStorage`). Подробно — [docs/14](docs/14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md).

<details>
<summary><b>Полный справочник CLI-команд (<code>v0.1.0</code>–<code>v1.0.0</code>)</b></summary>

| Группа | Команды |
|---|---|
| Рабочий режим и UI | `init`, `import-resume`, `doctor [--live]`, `sync-live`, `serve [--with-mcp]`, `bot-telegram`, `run [--fixture\|--live]` |
| Демо и HITL-очередь | `demo`, `queue [--mark-viewed]`, `approve`, `stats`, `chat-draft`, `clarify` |
| Аудит и безопасность | `verify-audit`, `verify-consistency`, `audit-merkle`, `export-sarif`, `attest-bundle`, `export-csv`, `purge`, `notary-check`, `audit-seams` |
| Аналитика, OSINT и стратегия | `check-profile`, `eval-sandbox`, `osint`, `rank-rrf`, `bandit-status`, `plan-day`, `simulate-strategy`, `diagnose-funnel`, `recourse`, `agent-card` |
| «К Собесу!», Radar и Twin | `adapt-resume`, `prep-interview`, `parse-tg`, `kanban`, `hh-twin` |
| MCP-сервер | `mcp-tools`, `mcp-serve --transport {stdio,http}`, `mcp-config --client {claude-desktop,cursor,vscode,antigravity,codex,http}` |

Отдельные консольные скрипты после `pip install -e .`: `hh-agent`, `hh-agent-mcp`, `hh-agent-web`.

</details>

<details>
<summary><b>Переменные окружения и настройки (<code>.env</code> / <code>config/config.example.toml</code>)</b></summary>

| Переменная | Назначение |
|---|---|
| `HH_ACCESS_TOKEN` | OAuth 2.0 токен аккредитованного приложения `api.hh.ru` (с 15.12.2025 закрыт соискательский API, с 04.2026 неавторизованный поиск возвращает `403`) |
| `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` | Опциональный OpenAI-совместимый провайдер или локальная Ollama; без них работает `LocalHeuristicLLMProvider` |
| `TG_BOT_TOKEN` / `TG_ADMIN_CHAT_ID` / `TG_ADMIN_USER_ID` | Токен бота, чат и (опционально) ID пользователя-администратора для защиты от нажатий в группах |
| `HH_AGENT_MCP_TOKEN` | Обязательный Bearer-токен при не-loopback привязке `mcp-serve --transport http` или `serve` (включая Docker `--host 0.0.0.0`) |
| `HH_AGENT_CONFIG_FILE` | Путь к TOML-политике для Docker Compose (по умолчанию `../config/config.example.toml`) |
| `HH_AGENT_POLICY` / `HH_AGENT_PROFILE` / `HH_AGENT_DB` | Переопределение путей политики, профиля и SQLite БД для `hh-agent-web` |

Шаблон политики: [`config/config.example.toml`](config/config.example.toml), шаблон `.env`: [`.env.example`](.env.example).

</details>

## Интерфейсы

| Поверхность | Адрес / транспорт | Ключевые возможности и защита |
|---|---|---|
| **Web Control Center** (`hh-agent-web`) | `http://127.0.0.1:8787/` | 6 вкладок Career OS (`Mission & Queue`, `Kanban & Funnel`, `Multi-Source Ingest`, `Twin, ATS & Recourse`, `Interview Prep & Chat`, `Profile, Import & System`); строгий CSP без inline `<script>`, без `innerHTML`, проверка `Host` (`421` против DNS-rebinding), `Origin`, Unicode-safe `X-HH-Agent-CSRF`, двухшаговый HITL и fail-closed Bearer в `sessionStorage` |
| **MCP-сервер** (`hh-agent-mcp`, `hh-agent mcp-bridge` или `/mcp`) | `stdio` (`Content-Length` / NDJSON) и Streamable HTTP (`POST/DELETE /mcp`) | MCP `2025-11-25`: **24 read-only инструмента**, 6 Zero-PII ресурсов (`hh-agent://...`), шаблон `hh-agent://slots/{resume_id}`, 4 промпта, мост `mcp-bridge` с авто-reinit (`404`), `GET /mcp -> 405`, валидация `Mcp-Session-Id` (`404`), без JSON-RPC batch (`400`), `GET /health`, `GET /.well-known/agent.json` |
| **Telegram HITL Bot** (`bot-telegram`) | Bot API long-polling (`urllib`) | Команды `/start`, `/help`, `/stats`, `/queue`, `/profile`, `/approve`, `/reject`, пересылка постов/фото (`caption`) и ссылок `hh.ru`; проверка `TG_ADMIN_CHAT_ID` / `TG_ADMIN_USER_ID`, запрет approval в группах и `_poll_lock` |

## Цифры, которые можно проверить

Все значения ниже воспроизводятся из репозитория и собираются в [`evidence-summary.json`](https://konkovdv.github.io/hh-agent/evidence-summary.json) при сборке GitHub Pages. Они относятся к **синтетическим фикстурам и симулятору**, а не к реальной статистике найма.

| Метрика | Значение | Проверка / источник |
|---|---|---|
| Автотесты `pytest` | **124 passed** (0 skips) | `pytest -v` |
| Read-only MCP-инструменты | **24** (`6` ресурсов, `4` промпта) | `python -m hh_agent mcp-tools` / `C-42`–`C-52` |
| Реестр проверяемых утверждений | **94** (`C-01`–`C-94`) | [`CLAIMS_REGISTRY.md`](CLAIMS_REGISTRY.md) |
| Техническая документация | **21** (`17` глав + `4` ADR) | [`docs/README.md`](docs/README.md) |
| Обязательные runtime-зависимости | **0** (чистый Python 3.12+ stdlib) | [`pyproject.toml`](pyproject.toml) / `ADR-003` |
| Песочница `n=20, K=5` (фикстуры) | nDCG@5 `0.845 → 1.000`, экономия LLM-вызовов `35.0%` | `python -m hh_agent eval-sandbox` |
| Адаптация резюме (фикстура) | ATS `8.51 / 10` (`osint_fintech_fresh`) | `python -m hh_agent adapt-resume --vacancy-id osint_fintech_fresh` |

## Честная граница возможностей

| Область | Статус | Комментарий |
|---|---|---|
| 16-state ACID FSM, Merkle, `Notary OFF == ON`, `MandateAuthority` | проверено в CI | `pytest` + AST-проверка `tests/test_compliance_ast.py` |
| 8-Reader Twin, Zero-Fabrication ATS, Web UI + MCP | проверено в CI | Оффлайн-тесты на фикстурах и локальном loopback-сервере |
| Доступность `api.hh.ru` без OAuth | закрыто (`HTTP 403` с 04.2026) | Нужен `HH_ACCESS_TOKEN` аккредитованного приложения; без него система честно падает в `challenge_or_forbidden` (без обхода) |
| Статистика живого найма и конверсий на `hh.ru` | не заявляется | Все числа витрины и симулятора — синтетические фикстуры |
| Скрытые boolean-фильтры / позиция в очереди судьи | `not_checked` | Недоступно снаружи `hh.ru` |
| Обход CAPTCHA / антибота / спуфинг `User-Agent` | вне охвата | Принципиально запрещено (`tests/test_compliance_ast.py`) |
| Live-подсказки на интервью / фабрикация опыта | вне охвата | Подготовка строго до интервью и только по `EvidenceFact` |

Полный список ограничений — [`LIMITS.md`](LIMITS.md).

## Трудные вопросы

| Вопрос | Короткий ответ | Подробнее |
|---|---|---|
| Система сама рассылает отклики на `hh.ru`? | Нет. По умолчанию включён `approval` (HITL): человек одобряет карточку и отправляет отклик вручную, так как публичный `POST /negotiations` ограничен `hh.ru` с декабря 2025. | [LIMITS.md](LIMITS.md), [ADR-002](docs/adr/ADR-002-hitl-dual-guard-and-signed-mandates.md) |
| Модель решает, отправлять ли отклик? | Нет. Вердикт принадлежит детерминированному ядру и изолированному нотариусу `safety/notary.py` (`OFF == ON`); модель только извлекает цитаты и черновики. | [ADR-001](docs/adr/ADR-001-verdict-ownership-and-notary-off-equals-on.md) |
| Может ли генератор резюме придумать опыт или цифры? | Нет. `ClaimVerifier` и `ZeroFabricationResumeAdapter` опираются только на `CandidateProfile.evidence_facts` и откатывают неподтверждённые утверждения. | [ADR-003](docs/adr/ADR-003-zero-runtime-deps-and-zero-fabrication.md) |
| Есть ли обход CAPTCHA или эмуляция браузера? | Нет. На `403`/CAPTCHA система останавливает обработку (`PAUSED_HUMAN_ACTION`). Запрет проверяется AST-тестом в CI. | [SECURITY.md](SECURITY.md), `tests/test_compliance_ast.py` |
| Что с персональными данными и 152-ФЗ? | `PIIRedactor` редактирует ФИО, email, телефон, хэндлы и ссылки до внешних LLM и до записи в Merkle-лог; `ru_cloud_only=true` режет зарубежные хосты; есть crypto-shredding. Обезличивание не равно полной анонимизации. | [SECURITY.md](SECURITY.md), [LIMITS.md](LIMITS.md) |
| Зачем внешнему агенту MCP, если есть Web UI? | Через MCP `2025-11-25` любой агент (Claude Desktop, Cursor, VS Code, Antigravity, Codex) вызывает 24 read-only инструмента и читает 6 Zero-PII ресурсов без доступа к ПДн и праву отправки. | [docs/12](docs/12_MCP_AGENT_INTEGRATION.md), [ADR-004](docs/adr/ADR-004-read-only-mcp-and-zero-pii-boundaries.md) |
| Почему `sync-live` возвращает `HTTP 403`? | С 15.12.2025 закрыт соискательский API, с 04.2026 — и неавторизованный поиск `api.hh.ru`. Система не обходит ограничение и требует OAuth-токен аккредитованного приложения (`HH_ACCESS_TOKEN`); JD/Telegram/batch и фикстуры работают локально. | [LIMITS.md](LIMITS.md), [docs/13](docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md) |
| Зачем в Docker нужен `HH_AGENT_MCP_TOKEN`? | Контейнер слушает `--host 0.0.0.0`, поэтому срабатывает fail-closed защита не-loopback привязки: без Bearer-токена сервер отказывается стартовать. | [docs/13](docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md) |

## Структура репозитория

```text
src/hh_agent/
  domain/          модели, 16-state FSM, порты, ИНН ФНС, прогрессивный НДФЛ
  application/     конвейер, скоринг, Mirror Judge, 8-Reader Twin, ATS, Prep, OSINT, Precision-First
  safety/          notary (OFF == ON), Mandate/Outbox, JCS/Merkle, SSRF, prompt guard, pacing, lock
  infrastructure/  SQLite WAL, api.hh.ru (2-stage), Telegram HITL, runtime_config, HITL submitter, LLM
  interfaces/      CLI, Web Control Center, MCP (stdio + Streamable HTTP), A2A/VC 2.0, SARIF/in-toto
config/            шаблон политики config.example.toml
data/fixtures/     синтетические фикстуры (без реальных ПДн)
deploy/            Dockerfile и docker-compose.yml (hh-agent-web + cli profile)
docs/              Diátaxis-карта (docs/README.md), главы 01–15, ADR-001–004, SVG-логотипы
examples/mcp/      готовые шаблоны подключения для MCP-клиентов
scripts/           build_site.py, verify_site.py, lint_claims.py, check_markdown_links.py
site/              исходники доказательного сайта GitHub Pages (zero external CDN, strict CSP)
tests/             104 детерминированных теста + AST-проверки комплаенса
```

## С чего начать

Откройте [`docs/README.md`](docs/README.md) для полной карты документов по схеме Diátaxis. Короткий маршрут по ролям:

| Вы | Читайте |
|---|---|
| Кандидат | [Живой рабочий режим (13)](docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md), [8 читателей hh.ru (11)](docs/11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md), [«К Собесу!» / ATS (10)](docs/10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md) |
| Разработчик | [Архитектура (02)](docs/02_ARCHITECTURE_AND_SCHEMAS.md), [14 швов (09)](docs/09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md), [CONTRIBUTING.md](CONTRIBUTING.md), [AGENTS.md](AGENTS.md) |
| Безопасность / 152-ФЗ | [SECURITY.md](SECURITY.md), [ADR-001](docs/adr/ADR-001-verdict-ownership-and-notary-off-equals-on.md), [Red-Team (05)](docs/05_AUDIT_REDTEAM_MURDER_BOARD.md), [LIMITS.md](LIMITS.md) |
| MCP / ИИ-интегратор | [docs/12_MCP_AGENT_INTEGRATION.md](docs/12_MCP_AGENT_INTEGRATION.md), [ADR-004](docs/adr/ADR-004-read-only-mcp-and-zero-pii-boundaries.md), [`examples/mcp/`](examples/mcp/) |
| Исследователь / ML | [Исследование hh.ru (01)](docs/01_RESEARCH_AND_HH_ENGINE.md), [OSINT/RRF/PAVA (06)](docs/06_OSINT_SOTA_2027_MASTERPLAN.md), [Precision-First (07)](docs/07_PRECISION_FIRST_STRATEGY_2026_2028.md) |

## Участие, безопасность, поддержка и лицензия

- Участие и правила для ИИ-агентов: [`CONTRIBUTING.md`](CONTRIBUTING.md), [`AGENTS.md`](AGENTS.md), [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md).
- Безопасность и приватное сообщение об уязвимостях: [`SECURITY.md`](SECURITY.md).
- Вопросы и поддержка: [`SUPPORT.md`](SUPPORT.md).
- Цитирование: [`CITATION.cff`](CITATION.cff) (кнопка «Cite this repository» на GitHub).
- Лицензия: **MIT** ([`LICENSE`](LICENSE)). Все имена, вакансии и резюме в фикстурах вымышлены.
