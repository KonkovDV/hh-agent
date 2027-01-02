# Архитектура `hh-agent` (`ARCHITECTURE.md`)

[README](README.md) · [English](README.en.md) · [Карта документов](docs/README.md) · [ADR](docs/adr/README.md) · [Границы](LIMITS.md)

CLI, веб-панель и бот работают с общими правилами проверки. Доменная модель отделена от хранения, сетевых адаптеров и вывода результатов.

## Слои (гексагональная архитектура)

```mermaid
flowchart TD
    I["interfaces/ — CLI, Web Control Center, MCP stdio/HTTP/bridge, A2A/SARIF/in-toto"] --> A["application/ — express (1-pass), pipeline, scoring, twin (3 AI folders), bandit, calibration, resume_adapter, prep"]
    I --> INF["infrastructure/ — SQLite WAL, hh_api_adapter, hh_oauth, autopilot, agent_connect, backup, Gemini 4 router, Telegram"]
    I --> S["safety/ — notary (OFF == ON), mandate_outbox, jcs_merkle, url_guard, circuit_breaker"]
    A --> D["domain/ — models, state_machine (16 states), profile_rules, salary_tax, inn, ports"]
    A --> S
    INF --> D
    INF --> S
    S --> D
```

| Слой | Назначение | Инвариант |
|---|---|---|
| `src/hh_agent/domain/` | Модели, 16-состоятельный FSM (исчерпывающий BFS `tests/test_fsm_model_check.py`), НДФЛ 13–22% и календарный МРОТ 2026/2027 (`mrot_for_date`), ИНН ФНС, единые правила профиля (`profile_rules.py`), порты | Полная чистота: не импортирует `application`, `infrastructure`, `interfaces` (`tests/test_architecture_boundaries.py`) |
| `src/hh_agent/data/` | Версионируемая таксономия технологий по 7 доменам (`tech_taxonomy.json`) и закреплённый по SHA-256 оффлайн-снимок онтологии ESCO-RU (`esco_ru_snapshot.csv`, CC BY 4.0, 101/101 токенов) | Загружается через `importlib.resources`, без runtime-зависимостей и сетевых вызовов |
| `src/hh_agent/safety/` | Независимый нотариус (`notary.py`), HMAC-мандаты, конверты `PolicyEnvelopeMandate` и `outbox` (формальная модель угроз Dolev-Yao [`docs/threat_model.md`](docs/threat_model.md)), W3C VC 2.0 `eddsa-jcs-2022` на RFC 8032 Ed25519 (`vc_eddsa_jcs.py`), datamarking `spotlight_untrusted_text()`, RFC 8785/6962 Merkle, SSRF-guard, rate/circuit limiters | `notary.py` никогда не импортирует `application.*`; `OFF == ON` для `advisory` |
| `src/hh_agent/application/` | Personal Career OS (`career_os.py` + `sectorArbitrage`), двусторонний протокол `a2a_protocol.py` (Zero-PII рукопожатие, эскроу контактов, торг Нэша `ZOPA`), однопроходный фасад `express.py`, слияние резюме `profile_merge.py` (Master Fact Ledger), CAR/STAR-коуч `fact_coach.py`, конвейер `Tier 0 → Tier 1 → SlotSelector → MirrorHHJudge → AntiSlop → Palermo → Notary`, `HH8ReaderDigitalTwin` + `EmployerAIAssistantAudit` (3 папки ИИ hh.ru), 9-факторный `VacancyRedFlagDetector` (+ `SALARY_HISTORY_QUESTION`), `compute_sector_arbitrage()` (`market_intelligence.py`), `EscoOntology` LCA и агентная таксономия (`skill_graph.py`, `--demand-weights`), `FSRS6Scheduler` (`interview_prep.py`), `blind_eval.py` (C1/C2/C4 + 3 оси намерения), селективный каскад и TOST/мощность (`sandbox_eval.py`, пин holdout SHA-256), Post-Application Completeness (`story_bank.py`, `followup.py`, `reply_watch.py`, `ghost_jobs.py`, `offer_stage.py`), `build_screening_gap_report` / `describe_card_funnel_stage` (`draft_review.py`), `ThompsonSamplingRouter`, `SplitConformalClassifier`, `ZeroFabricationResumeAdapter` + `verify_ats_roundtrip` (`ats_templates.py`), `PrecisionPortfolioPlanner` (`calm_pace`) | Zero-Fabrication: только `evidence_facts`; общие доменные правила `profile_rules.py`; без дублирования прогонов судьи в `express.py`; `draft-only`/HITL в post-application |
| `src/hh_agent/infrastructure/` | `SQLiteStateRepository` (WAL, `synchronous=NORMAL`, `temp_store=MEMORY`, `busy_timeout=5000`, `BEGIN IMMEDIATE`, `PRAGMA user_version = 2`, `list_merkle_events()`), `profile_history.py` (атомарные снимки и SHA-256 откат профиля), `career_page_import.py` (локальный импортёр JSON/CSV фидов карьерных страниц без OAuth и сети), `credentials_import.py` (локальный импортёр подтверждений ЭТК/Госуслуги/hh.ru/W3C VC с нормализацией на `VerificationLevel`), `OfficialHHApiClient` + `classify_hh_api_error()` + `hh_api_access_advisory()` (пивот `2027-02-08`), `HHOAuthClient` (OAuth 2.0 + `refresh_token`), `OfficialApiSubmitter` (opt-in `POST /negotiations`), `AutopilotController`, `agent_connect.py` (1-click Antigravity/Codex), `backup.py` (WAL-safe backup/restore с `verify_workspace_backup` + E1 ZIP bundle), `daily_backups.py` (7-слотовые ежедневные проверенные копии UTC + opt-in `offhost_hook`), `OpenAICompatibleLLMProvider` (Gemini 4 `Neon`/`Hydrogen`/`Carbon` + Prefix Caching + 2-failure stop + `PIIRedactor` + `classify_model_provenance()`), `TelegramNotifier` / `TelegramInteractiveBot`, `runtime_config.py` | Fail-closed на `403`/CAPTCHA/`test_required`, `utf-8-sig` для `.env`, без секретов в конфигах агентов, crypto-shredding 152-ФЗ, проверка SHA-256 и Zip-Slip |
| `src/hh_agent/interfaces/` | `cli.py` (`express`, `import-career-feed`, `import-credentials`, `export-oversight-log`, `screening-gaps`, `career-gap --demand-weights`, `blind-eval`, `eval-sandbox --holdout`, `story-bank`, `followup`, `reply`, `ghost-jobs`, `offer`, `readiness`, `autopilot`, `connect-agents`, `backup`, `verify-backup`, `restore`, `export-bundle`, `serve`, `mcp-bridge`, ...), `web_dashboard.py` (вкладки «Старт и Автопилот» и «After Apply», словарь стадий карточек, загрузка `.docx`, `/api/express`, `/api/autopilot/*`, `/api/hh/oauth/*`, `/api/agents/*`, `/api/backup/status`), `mcp_server.py` (28 read-only tools), `mcp_http.py`, `mcp_bridge.py`, `attestation_export.py` (+ `build_human_oversight_log()`), `protocol_2027.py` | Strict CSP, без inline `<script>` и `innerHTML`, Host `421`, Origin `403`, required `Mcp-Session-Id` `404`, `sanitize_http_header()`, Unicode-safe `safe_equal_str`, `db_path` не раскрывается в `/api/state` и `/health` |
| `site/` + `deploy/` | Клиентский браузерный анализатор `site/try.html` + `site/try.js` (+ `readiness-2027`, `demo/oversight-log.json`, `demo/readiness-2027.json` на GitHub Pages), Zero-Secret манифесты `deploy/plugin-manifests/*.json`, шифрование внешних копий `deploy/backup-offhost.sh`, 1-командный 24/7 HTTPS-стек `deploy/docker-compose.https.yml` + `deploy/Caddy.Dockerfile` (закреплённый `caddy:2.11.9` + `mholt/caddy-ratelimit`, 60/мин `/mcp`, 120/мин `/api`) + `Caddyfile` + `deploy-vps.sh`, и скрипты верификации (`scripts/check_mutations.py` `47/47`, `scripts/agent_gate.py`, `scripts/gen_repo_map.py`, `scripts/check_skill_budget.py`, `scripts/check_api_pivot.py`, `scripts/restore_drill.py`, `scripts/check_cycle.py`, `scripts/check_edge.py`, `scripts/check_runtime.py`, `scripts/check_codex.py`) | В `try.html` политика `connect-src 'none'` запрещает любые сетевые запросы; в VPS-стеке обязательны авто-TLS, HSTS, `--allowed-host`, rate-limit и Bearer `/mcp` |

## Поток одобрения (двухшаговый HITL)

```mermaid
flowchart LR
    D["DRAFTED / AntiSlop + Palermo + Notary"] --> AA["AWAITING_APPROVAL"]
    AA -->|"DRAFT_REGENERATED (без квоты)"| AA
    AA -->|"approve_draft + Mandate (HMAC + nonce)"| AP["APPROVED (квота не списана)"]
    AP -->|"APPROVAL_REVOKED · до отправки"| AA
    AP -->|"ручная отправка на hh.ru + confirm_submitted"| SUB["SUBMITTED (квота + cooldown + outbox)"]
    SUB -->|"WEB outcome + letter_style arm"| BAN["VIEWED / CHAT / INVITED / REJECTED"]
```

По умолчанию локальный `HITLAssistedSubmitter` записывает карточки на диск и возвращает `submitted_now=False`, а отметка `SUBMITTED` фиксирует ручную отправку человеком. Опциональный `OfficialApiSubmitter` вызывает документированный `POST /negotiations` только при наличии валидного OAuth 2.0 токена `hh.ru` и явном включении обоих guard-флагов (`enable_real_apply=true` и `auto_apply_enabled=true`), оставаясь строго fail-closed при `403`/CAPTCHA/`test_required`/сетевых обрывах (`C-149`, `C-150`, `C-151`).

## Три уровня запуска и экономия ресурсов

Подробный разбор уровней запуска (5 сек в браузере `site/try.html` → 20 сек локально `start.bat -ConnectAgents` → 2 мин личный 24/7 HTTPS-сервер `deploy/deploy-vps.sh`), 1-проходного движка `Express` и ролевого роутинга Gemini 4 (`Neon`/`Hydrogen`/`Carbon`) приведён в [`docs/23_SIMPLIFICATION_LAUNCH_ARCHITECTURE_AND_OPTIMIZATION.md`](docs/23_SIMPLIFICATION_LAUNCH_ARCHITECTURE_AND_OPTIMIZATION.md) и [`docs/22_GEMINI4_MULTI_ROLE_ORCHESTRATION_AND_TOKEN_OPTIMIZATION.md`](docs/22_GEMINI4_MULTI_ROLE_ORCHESTRATION_AND_TOKEN_OPTIMIZATION.md).

## Происхождение данных

`import-resume` помечает извлечённые фразы как `self_declared`. Адаптер резюме сохраняет `fact_id`, `exact_claim`, `role_title` и `verification_status` при сортировке. Панель показывает источник отдельно от итогового файла. Экспорт утверждений содержит локальный хеш без подписи издателя.

[История профиля](src/hh_agent/infrastructure/profile_history.py) обслуживает CLI и панель. Модуль сохраняет прежние байты до замены файла, повторно проверяет версию на диске и только после замены удаляет старые снимки. При откате проверка, разбор и восстановление используют одну копию снимка. Блокировка действует внутри процесса. При редактировании извне проверка версии обнаруживает изменения до последней сверки. Одновременной записи из разных процессов следует избегать.

## Путь от требования до одобрения

1. [Разбор требований](src/hh_agent/application/mirror_judge.py) получает провайдер через порт. Локальные правила находятся в [application](src/hh_agent/application/local_heuristics.py). Отчёт отделяет общий стаж от примеров практической работы. Частичное совпадение остаётся вопросом для кандидата.
2. [Генератор](src/hh_agent/application/cover_letter.py) выбирает факты из текущего резюме по однозначному `fact_id` и исходной цитате. [Шаблон](src/hh_agent/domain/letter.py) задаёт допустимый текст. [Нотариус](src/hh_agent/safety/notary.py) при переданном профиле заново сверяет идентификаторы, формулировки и роли, затем сравнивает всё письмо с результатом сборки. Шаблон общий, проверка соответствия источникам независима от алгоритма выбора примеров.
3. [Снимок](src/hh_agent/application/draft_review.py) сохраняется в `report_json` вместе с версией, которая зависит от текста, вакансии, резюме и разбора. При просмотре панель сверяет использованные факты с текущим профилем. Старые записи не получают сегодняшние цитаты автоматически.
4. [Конвейер](src/hh_agent/application/pipeline.py) готовит новую карточку и перед записью повторно проверяет текущее состояние. Пока открыта транзакция SQLite, [локальный адаптер](src/hh_agent/infrastructure/submitter_hitl.py) готовит файлы во временном каталоге, сохраняет прежние копии и заменяет каждый файл после записи события. При исключении, включая ошибку завершения транзакции, восстанавливает старые файлы. При аварийной остановке процесса SQLite и файловая система могут разойтись. Источником состояния служит база. Перед одобрением пересоберите карточку.
5. Версия защищает от устаревшего выбора, мандат привязывает одобрение к вакансии, резюме и тексту. Подтверждение отправки выполняется отдельно. [Интерфейсы и коды ошибок](docs/operations.md).

## Поиск и встречи

[Сравнение способов поиска](src/hh_agent/application/search_lab.py) получает снимок данных. Веб-обработчик сначала исключает карточки, недоступные для плана дня. В CLI входом служит файл. Оба пути применяют фильтр политики, индекс заголовков, словарь технологий, RRF и локальную оценку требований. Результат не меняет черновики и статусы. [Метрика и пределы интерпретации](docs/evaluation.md).

[Планировщик](src/hh_agent/application/search_review.py) работает отдельно от автомата отклика. Каждая встреча связана с вакансией. Хранилище проверяет ревизию при изменении. В календарь попадают время и этап, а заметки остаются в локальной базе. Сравнение двух воронок рассчитывается на запрос и не создаёт записей о собеседованиях.

## Где определены правила

- **Версия пакета:** `src/hh_agent/__init__.py` (`__version__`), синхронно с `pyproject.toml`, `mcp_server.py` (`serverInfo.version`) и `CITATION.cff` (`scripts/lint_claims.py`).
- **Правила профиля:** `src/hh_agent/domain/profile_rules.py` (используют одновременно `UnifiedProfileAuditor` и `HH8ReaderDigitalTwin`).
- **Таксономия технологий:** `src/hh_agent/data/tech_taxonomy.json` (`TECH_DOMAINS`, `KNOWN_TECH_TERMS`, `SYNONYM_MAP`).
- **HTTP-логика `/mcp`:** `src/hh_agent/interfaces/mcp_http.py` (`handle_mcp_http_post`, `handle_mcp_http_delete`).
- **`.env` парсинг и постоянное сравнение строк:** `runtime_config.parse_dotenv_lines` и `safety.mandate_outbox.safe_equal_str`.
- [Реестр проверок](CLAIMS_REGISTRY.md).
