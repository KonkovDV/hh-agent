---
title: "13. Живой рабочий режим (v1.0.0) и сравнительный анализ SOTA 2026"
doc_id: "13"
status: active
version: "1.0.0"
last_updated: "2026-12-26"
---

[← Карта документов](README.md) · [README](../README.md) · [← 12](12_MCP_AGENT_INTEGRATION.md) · [14 →](14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md)

# 13. Живой рабочий режим (`v1.0.0`) и сравнительный анализ SOTA 2026

Документ фиксирует перевод `hh-agent` из демонстрационного ядра (`v0.10.0`) в **локально запускаемый рабочий режим (`v1.0.0`)**: Web Control Center, совмещённый MCP-эндпоинт `/mcp`, интерактивный Telegram HITL-бот, 2-стадийную загрузку живых вакансий из публичного `api.hh.ru`, загрузчик `.env`, Zero-Fabrication импорт резюме и одношаговые лаунчеры.

Также приведён инженерный разбор открытых конкурентов на GitHub и переиспользованных практик из репозиториев `KonkovDV/*` (без копирования нарушающих правила техник).

## 1. Сравнительная матрица опенсорс-решений 2026 года

| Проект | Сильная сторона (взято в `hh-agent v1.0.0`) | Рискованные / отвергнутые практики |
|---|---|---|
| `AgentShekel/hh-bot` | Связка LLM-оценки и удобного Telegram-ревью перед отправкой. | Браузерная автоматизация (Playwright) для массовых действий и потенциальные нарушения ToS. В `hh-agent` — только официальный `api.hh.ru` и HITL-карточки/бот. |
| `hh-applicant-tool` | Компактный CLI для ежедневной рутины и контроля свежести резюме. | Отсутствие многоконтурного нотариуса, Zero-Fabrication контроля и криптографического аудита. В `hh-agent` — `UnifiedProfileAuditor`, `ResumeFreshnessScheduler` и Merkle-журнал. |
| `AshutoshKeluskar/job-autopilot` | Local-first SQLite, локальный дашборд, оффлайн-LLM fallback и явный HITL. | Зависимость от тяжёлых runtime-пакетов. В `hh-agent` — чистый Python 3.12+ stdlib (`dependencies = []`). |
| `YuanshuoDu/applymate-jobcopilot` | Устойчивый цикл агента с веб-интерфейсом и контрольными точками одобрения. | Нет привязки одобрения к хэшу письма. В `hh-agent` — `MandateAuthority` (HMAC-SHA256 по `SHA-256(cover_letter)` + одноразовый `nonce`) и `outbox_events`. |
| `sagivt1/job-application-bot` | Telegram-first поток: пересылка поста вакансии → скоринг → черновик ответа. | Отсутствие проверки `admin_chat_id` и одноразовых callback nonce в базовых примерах. В `hh-agent` — строгая изоляция `admin_chat_id` и `hmac.compare_digest`. |

### Переиспользованные паттерны `KonkovDV/*`

- **Одношаговые лаунчеры и preflight** (`start.ps1`, `start.bat`, `start.sh`, `check-launch.bat`, `check-launch.sh`) — быстрый локальный старт с автосозданием `.venv` и проверками перед запуском.
- **Слоистая диагностика** (`doctor --live`) — конфигурация → `api.hh.ru` → Telegram `getMe` → SQLite `verify_audit_chain` / `verify_state_event_consistency` → `UnifiedProfileAuditor`.
- **Строгий CSP и Zero-PII витрины** — в `web_dashboard.py` нет inline `<script>` и нет `innerHTML`, а все мутирующие запросы защищены `X-HH-Agent-CSRF` и проверкой `Origin`.
- **`.env`-bootstrap и безопасный fallback LLM** — `runtime_config.py` читает `.env` без перезаписи системных переменных окружения и безопасно откатывается на `LocalHeuristicLLMProvider` при отсутствии API-ключей или локальной Ollama.

### Что принципиально не добавляется

- Обход CAPTCHA, anti-bot систем, stealth-патчинг браузеров и спуфинг `User-Agent`/отпечатков.
- Реверс-инжиниринг приватных мобильных API.
- Подсказки в реальном времени во время собеседований.
- Фабрикация опыта, цифр или навыков (только факты из `CandidateProfile.evidence_facts`).

## 2. Архитектура локального рабочего режима

```mermaid
flowchart LR
    U["Пользователь (Browser / Telegram)"] --> W["Web Control Center (127.0.0.1:8787)"]
    U --> TG["TelegramInteractiveBot (long-polling)"]
    A["Внешний ИИ-агент (MCP)"] --> MCP["/mcp (опционально --with-mcp)"]
    W --> CORE["ApplicationPipeline + Notary OFF == ON + MandateAuthority"]
    TG --> CORE
    MCP --> REG["MCPToolRegistry (24 read-only tools)"]
    CORE --> DB["SQLite WAL (ACID + Merkle + Outbox)"]
    REG --> DB
    HH["Official api.hh.ru (OAuth; public 403 since 04.2026)"] --> CORE
    LLM["OpenAI-compatible / Ollama / LocalHeuristic"] --> CORE
```

### Ключевые модули `v1.0.0`

- [`src/hh_agent/infrastructure/runtime_config.py`](../src/hh_agent/infrastructure/runtime_config.py) — `load_dotenv_file()`, `RuntimeSettings`, `load_runtime_settings()`, `build_llm_provider()`, `bootstrap_workspace()`, Zero-Fabrication `import_resume_to_profile()` (hh.ru JSON / Markdown / TXT) и `save_profile_json()`.
- [`src/hh_agent/infrastructure/hh_api_adapter.py`](../src/hh_agent/infrastructure/hh_api_adapter.py) — 2-стадийная гидратация `fetch_vacancies_hydrated()` и диагностика `health_check()` (при `403` / `captcha_required` немедленно переводит в `HumanInterventionRequired`, без обходов).
- [`src/hh_agent/infrastructure/notifiers.py`](../src/hh_agent/infrastructure/notifiers.py) — реальный stdlib Bot API клиент `TelegramNotifier` (inline-кнопки `ok:<nonce>` / `no:<nonce>`, `hmac.compare_digest`, фильтр `admin_chat_id`, маскирование токена в ошибках) и `TelegramInteractiveBot` (`/start`, `/help`, `/stats`, `/queue`, `/profile`, `/approve`, `/reject`, пересылка постов и ссылок `hh.ru/vacancy/<id>`).
- [`src/hh_agent/interfaces/web_dashboard.py`](../src/hh_agent/interfaces/web_dashboard.py) — локальный `ThreadingHTTPServer` с 5 вкладками (`Review Queue`, `Kanban & Funnel`, `Live Ingest`, `8-Reader Twin & ATS`, `Profile & System`), точкой входа `hh-agent-web` и опциональным совмещённым `/mcp` + `/.well-known/agent.json`.
- [`src/hh_agent/interfaces/cli.py`](../src/hh_agent/interfaces/cli.py) — команды `init`, `import-resume`, `doctor --live`, `sync-live`, `serve --with-mcp`, `bot-telegram`, а также расширение `run` флагами `--live`, `--query`, `--area`, `--per-page`, `--hydrate`, `--llm-mode`, `--telegram`.

## 3. Протокол безопасности Web Control Center и Telegram HITL

| Контроль | Реализация | Поведение при нарушении |
|---|---|---|
| Strict CSP | `default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'` | Блокировка inline-скриптов и сторонних источников |
| Защита от XSS | Все динамические узлы строятся через `createElement` + `textContent` (без `innerHTML`) | Пользовательские строки отображаются только как текст |
| CSRF | Случайный `csrf_token` (`secrets.token_hex(24)`) в `<meta name="hh-csrf">` → заголовок `X-HH-Agent-CSRF`, проверка `safe_equal_str()` (UTF-8 `surrogatepass`) | `HTTP 403` на любой `POST /api/*` |
| Anti-DNS-Rebinding | Проверка заголовков `Host` (`421 Misdirected Request`, allowlist loopback + `--allowed-host`) и `Origin` (`403`) | `HTTP 421` / `HTTP 403` |
| Fail-closed не-loopback | При `--host` вне `127.0.0.1` / `localhost` / `::1` без Bearer-токена сервер отказывается стартовать | `ValueError` при старте; `HTTP 401` при неверном токене |
| Изоляция Telegram | Игнорируются все сообщения и `callback_query` вне `TG_ADMIN_CHAT_ID` / `TG_ADMIN_USER_ID` (`from.id`), approval запрещён в группах (`require_private=True`), callback проверяется по одноразовому nonce через `safe_equal_str()`, `_poll_lock` защищает от `409 Conflict` | Молчаливое игнорирование / `AlreadyRunningError` |
| Токены в ошибках | `TelegramNotifier` формирует текст исключений без включения `bot_token` | Предотвращение утечки секрета в логи |

## 4. Запуск в рабочем режиме за 3 минуты

### Вариант A: в один клик

- Windows: двойной клик по [`start.bat`](../start.bat) или в PowerShell `.\start.ps1` (для демо-базы `.\start.ps1 -SeedDemo`).
- Linux / macOS: `./start.sh` (предварительная проверка среды: `./check-launch.sh` или `check-launch.bat`).

### Вариант B: пошагово через CLI

```powershell
# 1. Создать gitignored .env, config/config.local.toml и data/private/candidate_profile.json
hh-agent init

# 2. Импортировать собственное резюме (hh.ru JSON, Markdown или TXT) без фабрикации
hh-agent import-resume --file path/to/my_resume.json --out data/private/candidate_profile.json

# 3. Заполнить при желании .env (LLM_API_KEY / LLM_BASE_URL / TG_BOT_TOKEN / TG_ADMIN_CHAT_ID)
#    и проверить конфигурацию и живые контуры
hh-agent doctor --live --policy config/config.local.toml --profile data/private/candidate_profile.json --db outputs/hh_agent.db

# 4. Выполнить разовую синхронизацию с публичным api.hh.ru
hh-agent sync-live --query "Python FastAPI" --area 1 --per-page 20 --hydrate 8 --policy config/config.local.toml --profile data/private/candidate_profile.json --db outputs/hh_agent.db

# 5. Запустить Web Control Center + совмещённый MCP на одном SQLite WAL состоянии
hh-agent serve --with-mcp --open-browser --policy config/config.local.toml --profile data/private/candidate_profile.json --db outputs/hh_agent.db

# 6. (Опционально, в отдельном окне) Запустить интерактивный Telegram HITL-бот
hh-agent bot-telegram --policy config/config.local.toml --profile data/private/candidate_profile.json --db outputs/hh_agent.db
```

### Вариант C: Docker Compose

Сервис `hh-agent-web` в [`deploy/docker-compose.yml`](../deploy/docker-compose.yml) слушает внутри контейнера `--host 0.0.0.0` (проброшен на хост строго как `127.0.0.1:8787:8787`). Из-за правила fail-closed для не-loopback привязки **обязательно задайте `HH_AGENT_MCP_TOKEN` в `.env`** перед запуском:

```bash
docker compose -f deploy/docker-compose.yml up -d hh-agent-web
```

Без `HH_AGENT_MCP_TOKEN` процесс намеренно откажется запускаться с ошибкой `ValueError`.

## 5. Проверка тестами

Оффлайн-набор [`tests/test_live_operations_v100.py`](../tests/test_live_operations_v100.py) проверяет:
1. `load_dotenv_file`, `bootstrap_workspace` и Zero-Fabrication `import_resume_to_profile` (JSON и MD).
2. 2-стадийную гидратацию `OfficialHHApiClient.fetch_vacancies_hydrated` и `health_check`.
3. `TelegramNotifier` (поддельный `chat_id` и чужой nonce отклоняются, валидный одобряет) и `TelegramInteractiveBot` (`/stats`, `/queue`, пересланный пост).
4. `web_dashboard` (`GET /` CSP и CSRF meta, `GET /api/state`, `403` без CSRF и с чужим `Origin`, fail-closed не-loopback без токена, Telegram ingest → HITL approve с `MandateAuthority` → смена исхода → `/api/analyze/twin` → `/api/resume-html/{id}` → совмещённые `POST /mcp` и `GET /.well-known/agent.json`).
5. Дымовые вызовы CLI `init`, `import-resume` и `doctor`.

Связанные документы: [12_MCP_AGENT_INTEGRATION.md](12_MCP_AGENT_INTEGRATION.md), [SECURITY.md](../SECURITY.md), [LIMITS.md](../LIMITS.md), [CLAIMS_REGISTRY.md](../CLAIMS_REGISTRY.md).
