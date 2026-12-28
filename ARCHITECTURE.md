# Архитектура `hh-agent` (`ARCHITECTURE.md`)

[README](README.md) · [English](README.en.md) · [Карта документов](docs/README.md) · [ADR](docs/adr/README.md) · [Границы](LIMITS.md)

CLI, веб-панель и бот работают с общими правилами проверки. Доменная модель отделена от хранения, сетевых адаптеров и вывода результатов.

## Слои (гексагональная архитектура)

```mermaid
flowchart TD
    I["interfaces/ — CLI, Web Control Center, MCP stdio/HTTP/bridge, A2A/SARIF/in-toto"] --> A["application/ — pipeline, scoring, twin, bandit, calibration, resume_adapter, prep"]
    I --> INF["infrastructure/ — SQLite WAL, hh_api_adapter, LLM providers, Telegram, runtime_config"]
    I --> S["safety/ — notary (OFF == ON), mandate_outbox, jcs_merkle, url_guard, circuit_breaker"]
    A --> D["domain/ — models, state_machine (16 states), profile_rules, salary_tax, inn, ports"]
    A --> S
    INF --> D
    INF --> S
    S --> D
```

| Слой | Назначение | Инвариант |
|---|---|---|
| `src/hh_agent/domain/` | Модели, 16-состоятельный FSM, НДФЛ 13–22%, ИНН ФНС, единые правила профиля (`profile_rules.py`), порты | Полная чистота: не импортирует `application`, `infrastructure`, `interfaces` (`tests/test_architecture_boundaries.py`) |
| `src/hh_agent/data/` | Версионируемая JSON-таксономия технологий по 7 доменам (`tech_taxonomy.json`) | Загружается через `importlib.resources`, без runtime-зависимостей |
| `src/hh_agent/safety/` | Независимый нотариус (`notary.py`), HMAC-мандаты и `outbox`, RFC 8785/6962 Merkle, SSRF-guard, rate/circuit limiters | `notary.py` никогда не импортирует `application.*`; `OFF == ON` для `advisory` |
| `src/hh_agent/application/` | Конвейер `Tier 0 → Tier 1 → SlotSelector → MirrorHHJudge → AntiSlop → Palermo → Notary`, `HH8ReaderDigitalTwin`, `ThompsonSamplingRouter`, `SplitConformalClassifier`, `ZeroFabricationResumeAdapter`, `InterviewPrepEngine` | Zero-Fabrication: только `evidence_facts`; общие доменные правила `profile_rules.py` |
| `src/hh_agent/infrastructure/` | `SQLiteStateRepository` (WAL, `BEGIN IMMEDIATE`, `PRAGMA user_version = 2`), `OfficialHHApiClient`, `OpenAICompatibleLLMProvider` + `PIIRedactor`, `TelegramNotifier` / `TelegramInteractiveBot`, `runtime_config.py` | Fail-closed на `403`/CAPTCHA, `utf-8-sig` для `.env`, crypto-shredding 152-ФЗ |
| `src/hh_agent/interfaces/` | `cli.py` (`--version`, `demo`, `redraft`, `serve`, `mcp-bridge`, ...), `web_dashboard.py`, `mcp_server.py` (24 read-only tools), `mcp_http.py` (единый обработчик `/mcp`), `mcp_bridge.py`, `attestation_export.py`, `protocol_2027.py` | Strict CSP, Host `421`, Origin `403`, required `Mcp-Session-Id` `404`, Unicode-safe `safe_equal_str`, `db_path` не раскрывается в `/api/state` и `/health` |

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

Локальный `HITLAssistedSubmitter` записывает файлы и всегда возвращает `submitted_now=False`. Встроенные интерфейсы используют его и при `mode=auto`. Отметка `SUBMITTED` фиксирует сообщение пользователя об отправке.

## Происхождение данных

`import-resume` помечает извлечённые фразы как `self_declared`. Адаптер резюме сохраняет `fact_id`, `exact_claim`, `role_title` и `verification_status` при сортировке. Панель показывает источник отдельно от итогового файла. Экспорт утверждений содержит локальный хеш без подписи издателя.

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
