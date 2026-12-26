# История изменений (`CHANGELOG.md`)

Формат основан на [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/), нумерация версий следует Semantic Versioning.

## [1.2.0] — 2026-12-26

### Добавлено
- **Направленный граф навыков, `career_gap` и `neighbor_edge`** (`src/hh_agent/application/skill_graph.py`, портировано из `KonkovDV/fsp-talent`): асимметричные рёбра `SKILL_IMPLIES`, веса доверия по силе доказательства (`verified_badge=1.00`, `fact_quoted=0.80`, `self_declared=0.55`), `analyze_career_gap()` и `explain_neighbor_edge()`.
- **Рыночная аналитика и 6-мерный `A–F` scorecard** (`src/hh_agent/application/market_intelligence.py`, из `fsp-talent` + `santifer/career-ops`): `compute_employer_responsiveness()` (нижняя граница Уилсона `z=1.64`, right-censoring `<7д`), `compute_salary_quartiles()` (`MIN_CELL=5`, МРОТ 2026 `27 093 ₽`, `fork_span > 3.5×`, `below_market`/`suspicious`), `compute_funnel_pulse()`, `select_contact_scope()` (152-ФЗ минимизация каналов), `score_vacancy_multidim()` и `compare_offers()`.
- **ATS-экспорт LaTeX / JSON Resume v1 и прозрачность `model_text`** (`src/hh_agent/application/ats_templates.py`, из `srbhr/Resume-Matcher` + `fsp-talent`): `escape_latex()`, `export_adapted_resume_latex()`, `export_adapted_resume_json_resume()`, `preview_llm_payload()`.
- **Расширенный `VacancyRedFlagDetector`** (`src/hh_agent/application/radar_tools.py`): правила `PAYMENT_FROM_CANDIDATE`, `BELOW_MROT_2026` (429-ФЗ) и `WIDE_SALARY_FORK` (`>3.5×`).
- **3 новых read-only MCP-инструмента (всего 24)**: `analyze_career_gap`, `get_market_pulse_and_quartiles`, `compare_offers_and_scorecard`.
- **Новые CLI-команды и Web API**: `career-gap`, `market-pulse`, `compare-offers`, `prompt-preview`, флаги `adapt-resume --out-tex --out-json-resume --contact-scope`; эндпоинты `/api/career-gap`, `/api/market-pulse`, `/api/scorecard`, `/api/prompt-preview`, `/api/ingest/batch`, `/api/resume-tex/{id}`, `/api/resume-json/{id}`.
- **Документация и тесты**: [`docs/15_FSP_TALENT_GITHUB_AND_PRODUCT_RADAR_SOTA.md`](docs/15_FSP_TALENT_GITHUB_AND_PRODUCT_RADAR_SOTA.md), `tests/test_fsp_talent_and_competitor_sota_v120.py` (6 тестов).

### Изменено
- Версия синхронизирована в 4 точках (`pyproject.toml`, `src/hh_agent/__init__.py`, `mcp_server.py`, `CITATION.cff`) на `1.2.0`.

## [1.1.0] — 2026-12-26

### Добавлено
- **Замкнутая Personal Career OS в Web Control Center** (`src/hh_agent/interfaces/web_dashboard.py`): 6 вкладок (`Mission & Queue`, `Kanban & Funnel`, `Multi-Source Ingest`, `Twin, ATS & Recourse`, `Interview Prep & Chat`, `Profile, Import & System`), браузерная разблокировка Bearer-токеном в `sessionStorage` и авторизованные Blob-выгрузки.
- **Новые API-маршруты (все защищены `Origin` / Bearer / `X-HH-Agent-CSRF`)**: `POST /api/demo/seed`, `POST /api/ingest/jd`, `POST /api/plan-day`, `POST /api/recourse`, `POST /api/prep/pack`, `POST /api/prep/evaluate`, `GET/POST /api/clarifications`, `POST /api/profile/import`, `GET /api/export/csv`, `GET /api/export/sarif`.
- **Интерактивные FSM-переходы на канбан-доске** с атомарной записью в `state_events` и инкрементальным обновлением `ThompsonSamplingRouter`.
- **Zero-Fabrication импорт из текста** (`import_resume_text_to_profile` в `src/hh_agent/infrastructure/runtime_config.py`) и сохранение профиля в Docker volume (`--fallback-profile`).
- **Docker-стек и одношаговые лаунчеры**: `deploy/Dockerfile` (копирует `data/fixtures`, добавляет `HEALTHCHECK` на `/health`, непривилегированный пользователь `hhagent`), обновлённый `deploy/docker-compose.yml` (`hh-agent-web`, профиль `telegram` для `hh-agent-bot`, профиль `cli`), `start-docker.ps1` и `start-docker.sh` с автогенерацией `HH_AGENT_MCP_TOKEN` без вывода в консоль.
- **Документация в стиле `KonkovDV/*`**: [`README.en.md`](README.en.md), [`AGENTS.md`](AGENTS.md), [`SUPPORT.md`](SUPPORT.md), [`CITATION.cff`](CITATION.cff), двусторонние SVG-логотипы `docs/assets/logo*.svg`, Diátaxis-хаб [`docs/README.md`](docs/README.md), [`docs/adr/ADR-001..004`](docs/adr/README.md) и [`docs/14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md`](docs/14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md).
- **Тесты**: `tests/test_career_os_v110.py` (4 оффлайн-теста Career OS и Docker-артефактов).

### Изменено
- Версия проекта синхронизирована в 4 точках (`pyproject.toml`, `src/hh_agent/__init__.py`, `src/hh_agent/interfaces/mcp_server.py`, `CITATION.cff`) на `1.1.0` и проверяется в `scripts/lint_claims.py`.
- `scripts/build_site.py` считает все технические документы в `docs/` (кроме индексных `README.md`) — 18 документов (14 глав + 4 ADR).

## [1.0.0] — 2026-12-26

### Добавлено
- **Загрузчик `.env`, bootstrap и Zero-Fabrication импорт резюме** (`src/hh_agent/infrastructure/runtime_config.py`): `load_dotenv_file`, `RuntimeSettings`, `load_runtime_settings`, `build_llm_provider` (с безопасным fallback на `LocalHeuristicLLMProvider`), `bootstrap_workspace`, `import_resume_to_profile` (hh.ru JSON / Markdown / TXT) и `save_profile_json`.
- **Локальный Web Control Center** (`src/hh_agent/interfaces/web_dashboard.py`, точка входа `hh-agent-web`): 5 вкладок (`Review Queue`, `Kanban & Funnel`, `Live Ingest`, `8-Reader Twin & ATS`, `Profile & System`), строгий CSP без inline `<script>`, безопасные DOM API (без `innerHTML`), `X-HH-Agent-CSRF` (`hmac.compare_digest`), проверка `Origin`, fail-closed Bearer-токен для не-loopback хостов и опциональный совмещённый `/mcp` + `/.well-known/agent.json` на общей SQLite WAL БД.
- **Реальный Telegram HITL Bot API на stdlib** (`src/hh_agent/infrastructure/notifiers.py`): `TelegramNotifier` с inline-кнопками, одноразовыми nonce, `hmac.compare_digest`, проверкой `admin_chat_id`, маскированием токена в ошибках и `TelegramInteractiveBot` (`/start`, `/help`, `/stats`, `/queue`, `/profile`, `/approve`, `/reject`, пересылка постов и ссылок `hh.ru/vacancy/<id>`).
- **2-стадийная живая загрузка `api.hh.ru`** (`src/hh_agent/infrastructure/hh_api_adapter.py`): `fetch_vacancies_hydrated()` и `health_check()`, а также `get_vacancy()` / `list_vacancies()` в `src/hh_agent/infrastructure/storage_sqlite.py`.
- **Новые команды CLI** (`src/hh_agent/interfaces/cli.py`): `init`, `import-resume`, `sync-live`, `serve --with-mcp`, `bot-telegram`, `doctor --live`, расширенные флаги `run` (`--live`, `--query`, `--area`, `--per-page`, `--hydrate`, `--llm-mode`, `--telegram`), автозагрузка `.env` в `main()`.
- **Одношаговые лаунчеры и preflight**: `start.ps1`, `start.bat`, `start.sh`, `check-launch.bat`, `check-launch.sh`, сервис `hh-agent-web` в `deploy/docker-compose.yml` (требует `HH_AGENT_MCP_TOKEN` для `--host 0.0.0.0`).
- **Документация и тесты**: [`docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md`](docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md) и `tests/test_live_operations_v100.py`.

### Изменено
- Версия проекта синхронизирована на `1.0.0` в `pyproject.toml`, `src/hh_agent/__init__.py`, `src/hh_agent/interfaces/mcp_server.py`, `src/hh_agent/interfaces/attestation_export.py`, `config/config.example.toml`, `SECURITY.md`, `LIMITS.md`, `README.md` и витрине `site/`.
- В `.gitignore` добавлен `config/config.local.toml`.

## [0.10.0] — 2026-12-26

### Добавлено
- Полноценный MCP-сервер (`2025-11-25`, совместимость с `2025-06-18`, `2025-03-26`, `2024-11-05`) в `src/hh_agent/interfaces/mcp_server.py`: согласование версий, корректное молчание на уведомления (`notifications/initialized`, `notifications/cancelled`), `annotations.readOnlyHint=True`, строгие `inputSchema` (все массивы с `items`), `structuredContent`, ошибки инструментов через `isError=True`.
- 6 статических Zero-PII ресурсов (`hh-agent://profile/summary`, `policy/current`, `a2a/agent-card`, `funnel/stats`, `kanban/board`, `governance/limits`), шаблон `hh-agent://slots/{resume_id}` и 4 готовых промпта (`triage_vacancy`, `plan_precision_day`, `prepare_for_interview`, `audit_hh_profile_8_readers`).
- Бинарный framing (`Content-Length` + NDJSON), точка входа `hh-agent-mcp` и логирование строго в `stderr`.
- Streamable HTTP транспорт (`src/hh_agent/interfaces/mcp_http.py`): `POST /mcp`, `DELETE /mcp`, `GET /health`, `GET /.well-known/agent.json`, `Mcp-Session-Id`, проверка `Origin` (anti-DNS-rebinding), fail-closed Bearer-аутентификация для не-loopback хостов и лимит тела 16 МиБ.
- CLI `mcp-config --client {claude-desktop,cursor,vscode,antigravity,codex,http}` и шаблоны в `examples/mcp/` (включая `streamable_http_client.py`).
- Документация [`docs/12_MCP_AGENT_INTEGRATION.md`](docs/12_MCP_AGENT_INTEGRATION.md) и тесты `tests/test_mcp_agents.py`.

## [0.9.0] — 2026-12-26

### Добавлено
- Цифровой двойник всех 8 «читателей» движка `hh.ru` (`src/hh_agent/application/hh_engine_twin.py`): `CitationAtomicityAuditor`, `ReverseDeepSearchSimulator` (5 волн и 59% обрыв бюджета судьи), `ProfessionTenureEstimate`, `PreviewCardAudit`, антифрод Единого профиля и контрфактический рейтинг `highest_leverage_actions`.
- CLI `hh-twin` и 21-й MCP-инструмент `simulate_hh_8_readers`.
- Документация [`docs/11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md`](docs/11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md) и тесты `tests/test_hh_engine_twin.py`.
- Полная подготовка репозитория к публикации на GitHub (`LICENSE`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `.github/` с SHA-pinned `ci.yml`, `codeql.yml`, `scorecard.yml`, `pages.yml`, `dependabot.yml`).
- Генератор статического доказательного сайта GitHub Pages (`site/`, `scripts/build_site.py`, `scripts/verify_site.py`) с интерактивным симулятором 8 читателей, RU/EN и light/dark темами.
- Проверка Markdown-ссылок (`scripts/check_markdown_links.py`), конфигурация `ruff` и `mypy` в `pyproject.toml`, трёхсторонняя синхронизация версий в `scripts/lint_claims.py`.

### Исправлено
- Исправлены 20 замечаний `mypy` и 98 замечаний `ruff`; синхронизированы `__version__`, `config/config.example.toml`, `SECURITY.md`, `LIMITS.md`.
- Все 39 локальных ссылок (с префиксом локальной файловой системы) и абсолютных путей Windows в `docs/` переведены в относительные ссылки репозитория.

## [0.8.0] — 2026-12-26

### Добавлено
- Модули по разбору «К Собесу!» и экосистемы Product Radar: `ZeroFabricationResumeAdapter` (ATS `/10` + одноколоночный Markdown/HTML), `InterviewPrepEngine` (Topic Map, STAR-банк, мок-вопросы, бриф по ЗП), `TelegramVacancyParser`, 8-факторный `VacancyRedFlagDetector`, `KanbanTrackerEngine` с XSS-безопасным HTML.
- CLI `adapt-resume`, `prep-interview`, `parse-tg`, `kanban` и 4 MCP-инструмента (`adapt_resume_ats`, `build_interview_prep`, `parse_telegram_vacancy`, `get_kanban_board`).
- Документация [`docs/10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md`](docs/10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md).

## [0.7.0] — 2026-12-26

### Добавлено
- Закрыты 14 архитектурных швов: ACID `commit_transition_atomic`, `verify_state_event_consistency`, Zero-PII `state_events`, crypto-shredding `retention_hmac_key`, Discounted/Incremental `ThompsonSamplingRouter`, `wilson_interval` и `SplitConformalClassifier`, симметричный Dual Mirror Descent, `plan_shards_audited`, нормализация live `api.hh.ru`, `EmployerGroupResolver`, детектор сигналов ТК РФ и `OutputLeakGuard` в `AntiSlopLinter`.
- CLI `verify-consistency`, `audit-seams` и MCP-инструмент `audit_system_seams`.
- Документация [`docs/09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md`](docs/09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md).

## [0.6.0] — 2026-12-26

### Добавлено
- Интеграция 8 SOTA-механизмов из `KonkovDV/*`: RFC 8785 JCS + RFC 6962/9162 Merkle-лог (`jcs_merkle.py`), `MandateAuthority` + Outbox (`mandate_outbox.py`), независимый нотариус `OFF == ON` (`notary.py`), Dual Mirror Descent + Prefix Guard + `ActionableRecourseEngine` + проверка монотонности (`online_quota.py`), `ClaimVerifier` + `OutputLeakGuard` + таблица `clarifications` (`claim_verifier.py`), OASIS SARIF 2.1.0 и in-toto Statement v1 (`attestation_export.py`), `scripts/lint_claims.py`, `BANNED_CLAIMS.txt` и `tests/test_compliance_ast.py`.
- Документация [`docs/08_KONKOVDV_SOTA_INTEGRATION.md`](docs/08_KONKOVDV_SOTA_INTEGRATION.md).

## [0.5.0] — 2026-12-26

### Добавлено
- Precision-First ядро теории решений (`precision_strategy.py`): `PrecisionPortfolioPlanner`, `StrategySimulator` (`blind_spam_200` vs `precision_first_18` vs `pure_sniper_3`), `FunnelDiagnosticsEngine`.
- CLI `plan-day`, `simulate-strategy`, `diagnose-funnel` и MCP-инструменты `plan_daily_portfolio`, `diagnose_funnel`.
- Документация [`docs/07_PRECISION_FIRST_STRATEGY_2026_2028.md`](docs/07_PRECISION_FIRST_STRATEGY_2026_2028.md).

## [0.4.0] — 2026-12-26

### Добавлено
- OSINT-движок работодателя (`employer_osint.py`, `inn.py`), Okapi BM25 + 4-сигнальный RRF (`rrf_ranker.py`), изотоническая калибровка PAVA (`calibration.py`), `ThompsonSamplingRouter` (`bandit.py`), SHA-256 `llm_cache`, zero-PII A2A Agent Card и W3C VC 2.0 (`protocol_2027.py`).
- Документация [`docs/06_OSINT_SOTA_2027_MASTERPLAN.md`](docs/06_OSINT_SOTA_2027_MASTERPLAN.md).

## [0.3.0] — 2026-12-26

### Добавлено
- Результаты 6-ролевого Red-Team аудита и Murder Board: прогрессивный НДФЛ (НК РФ ст. 224), DNS-rebinding-safe SSRF и `ru_cloud_only`, защита от prompt injection (OWASP LLM01), `PalermoVetoGate`, NegEx и homoglyph folding, SHA-256 хэш-цепочка `state_events`, CSV formula injection guard, 95% Bootstrap CI и paired sign-flip test в `SandboxEvaluator`.
- Документация [`docs/05_AUDIT_REDTEAM_MURDER_BOARD.md`](docs/05_AUDIT_REDTEAM_MURDER_BOARD.md).

## [0.2.0] — 2026-12-26

### Добавлено
- SOTA safety harness (`dual_guard`, FSM `UNCERTAIN`, `CircuitBreaker`, `RollingDailyLimiter`, `WorkWindow`, `ChallengeCooldown`, `PacingController`, кроссплатформенный `instance_lock`, TOML-конфигурация, `manual_queue`).

## [0.1.0] — 2026-12-26

### Добавлено
- Первоначальный гексагональный MVP-скелет на чистом Python 3.12 stdlib: `Tier 0 → Tier 1 → ResumeSlotSelector → MirrorHHJudge → AntiSlopLinter → ChatCoPilot → HITL`, SQLite WAL, CLI, реестр MCP и базовые документы `docs/01`–`docs/04`.
