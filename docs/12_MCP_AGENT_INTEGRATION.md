---
title: "12. Интеграция внешних ИИ-агентов через MCP"
doc_id: "12"
status: active
version: "1.21.1"
last_updated: "2027-01-01"
---

[← Карта документов](README.md) · [README](../README.md) · [← 11](11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md) · [13 →](13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md)

# 12. Интеграция внешних ИИ-агентов через MCP

Документ описывает подключение любых внешних MCP-совместимых хостов и агентов (`Claude Desktop`, `Cursor`, `VS Code Copilot`, `Antigravity`, `Codex`, `Gemini CLI`, `LangGraph`/`CrewAI`, собственные Python/TS-клиенты) к `hh-agent` через протокол **Model Context Protocol** (`2025-11-25`, обратная совместимость с `2025-06-18`, `2025-03-26`, `2024-11-05`) на чистом Python 3.12+ stdlib.

> **Сессии Streamable HTTP:** `Mcp-Session-Id` действует как корреляционный идентификатор, а не как аутентификация. В `hh-agent` сессии истекают после простоя (`_DEFAULT_SESSION_IDLE_TIMEOUT_S = 1800` c) и ограничены 256 активными; при истечении сервер отвечает `404`, клиент должен выполнить `initialize` заново. `DELETE /mcp` закрывает сессию.

## 1. Архитектура и транспорты

```mermaid
sequenceDiagram
    participant A as "External AI Agent (Claude/Cursor/Codex/etc.)"
    participant T as "Transport (stdio NDJSON/Content-Length or Streamable HTTP)"
    participant S as "MCPToolRegistry (v1.21.1)"
    participant Core as "hh-agent Kernel (Read-Only + Zero-PII)"

    A->>T: "initialize (protocolVersion=2025-11-25)"
    T->>S: "handle_message()"
    S-->>T: "capabilities (tools, resources, prompts) + Mcp-Session-Id"
    A->>T: "notifications/initialized"
    T->>S: "handle_message() -> None"
    Note over T,S: "stdio: no output; HTTP: 202 Accepted"
    A->>T: "tools/call simulate_hh_8_readers"
    T->>S: "validate name + dispatch"
    S->>Core: "HH8ReaderDigitalTwin.evaluate()"
    Core-->>S: "dict payload"
    S-->>A: "content[] + structuredContent + isError=false"
```

Поддерживаются два транспорта без внешних библиотек:

1. **`stdio` (рекомендуется для локальных IDE и desktop-хостов)** — [`src/hh_agent/interfaces/mcp_server.py`](../src/hh_agent/interfaces/mcp_server.py):
   - автоматическое распознавание framing клиента: `Content-Length: N\r\n\r\n` и NDJSON (по строке);
   - логирование направляется строго в `sys.stderr`, не загрязняя `stdout`;
   - выделенная консольная точка входа `hh-agent-mcp` и подкоманда `hh-agent mcp-serve --transport stdio`.
2. **Streamable HTTP (`POST /mcp`, `DELETE /mcp`)** — [`src/hh_agent/interfaces/mcp_http.py`](../src/hh_agent/interfaces/mcp_http.py):
   - `GET /health` — статус сервера, версия, `read_only: true`, число инструментов (без `db_path`);
   - `GET /mcp` — `HTTP 405 Method Not Allowed` (`Allow: POST, DELETE`);
   - `GET /.well-known/agent.json` — Zero-PII A2A Agent Card (`mcp/2025-11-25`, `mcpEndpoint: "/mcp"`);
   - обязательный заголовок `Mcp-Session-Id` на всех вызовах кроме `initialize` (`HTTP 404`, код `-32001` при отсутствии, неизвестной или удалённой сессии);
   - JSON-RPC batch-массивы отклоняются (`HTTP 400`, код `-32600`) согласно спеке `2025-11-25`;
   - уведомления получают `HTTP 202 Accepted`; проверка `Host` (`421` против DNS-rebinding), `Origin` (`403`), `sanitize_http_header()` против HTTP Response Splitting, Unicode-safe `safe_equal_str()` для Bearer-токена и таймаут чтения `15.0s`.
3. **Stdio ↔ Streamable HTTP мост (`hh-agent mcp-bridge`)** — [`src/hh_agent/interfaces/mcp_bridge.py`](../src/hh_agent/interfaces/mcp_bridge.py):
   - позволяет подключать Antigravity, Claude Desktop, Cursor и VS Code к живому Docker `/mcp` **без хранения Bearer-токена в JSON-конфиге**;
   - сначала читает `HH_AGENT_MCP_TOKEN` из указанного `.env` (UTF-8 с возможным BOM), затем ищет в окружении. После `HTTP 404` восстанавливает сессию, при завершении ввода закрывает её через `DELETE /mcp`.

Вне loopback указывайте конечный HTTPS-адрес. Мост отклоняет перенаправления. Общий [обработчик stdio](../src/hh_agent/interfaces/mcp_framing.py) поддерживает JSON по строкам и кадры с `Content-Length`. Максимальный размер сообщения составляет 16 МиБ. Размер указывается в байтах UTF-8. Если поток оборвался посередине кадра или заголовки размера противоречат друг другу, подключение нужно открыть заново.

## 2. Граница безопасности

- Все **28 инструментов** (с `v1.16.0`; `24` в `v1.2.0`–`v1.15.0`, изначально `21` в `v0.10.0`) помечены `annotations`: `{"readOnlyHint": true, "destructiveHint": false, "idempotentHint": true, "openWorldHint": false}` — ни один инструмент не отправляет реальные отклики на `hh.ru` и не модифицирует внешнее состояние.
- Все поля `"type": "array"` во входных схемах строго содержат `"items"` (`_VACANCY_SCHEMA`), чтобы строгие валидаторы OpenAI, Gemini, Anthropic и Cursor принимали манифест без отказов.
- Успешные вызовы возвращают одновременно компактный JSON `content[0].text` (`separators=(",", ":")`, экономия токенов контекста Codex/Antigravity) и `structuredContent`; JSON-ресурсы `hh-agent://...` также сериализуются компактно. Ошибки выполнения инструмента возвращают `isError: true` (агент может скорректировать аргументы), а неизвестный инструмент — JSON-RPC `-32602`.
- Ресурсы `hh-agent://...` не содержат ФИО, `email`, телефон и Telegram-хэндлы (`Zero-PII`).
- Streamable HTTP привязывается к loopback (`127.0.0.1`) по умолчанию; запуск на не-loopback адресе (`0.0.0.0`) без Bearer-токена (`--auth-token-env HH_AGENT_MCP_TOKEN`) аварийно запрещён (fail-closed). Заголовок `Origin` проверяется против DNS-rebinding (`403 Forbidden` для чужих доменов). Лимит тела запроса — 16 МиБ (`413 Payload Too Large`).

## 3. Каталог ресурсов (`resources/list` и `resources/templates/list`)

| URI | MIME | Содержание (Zero-PII) |
|---|---|---|
| `hh-agent://profile/summary` | `application/json` | Хэш `candidate_id`, город, стаж, верификация Госуслуг, метаданные слотов, число фактов |
| `hh-agent://policy/current` | `application/json` | Активные guard-флаги, лимиты, пороги, `ru_cloud_only`, TTL |
| `hh-agent://a2a/agent-card` | `application/json` | Карточка агента и число фактов по типам источников. Тексты и идентификаторы фактов не передаются. Подписи издателя нет. |
| `hh-agent://funnel/stats` | `application/json` | Статистика воронки из SQLite (`configured: false`, если БД не задана) |
| `hh-agent://kanban/board` | `application/json` | Снимок 5 колонок канбан-доски и SLA-напоминаний |
| `hh-agent://governance/limits` | `text/markdown` | Границы комплаенса и список `not_checked` (`LIMITS.md`) |
| `hh-agent://slots/{resume_id}` | `application/json` | Шаблон ресурса: навыки, категории и ID фактов конкретного слота без ПДн |

## 4. Каталог промптов (`prompts/list`, `prompts/get`)

| Промпт | Аргументы | Сценарий |
|---|---|---|
| `triage_vacancy` | `vacancy_id?` | `simulate_hh_8_readers` → `score_vacancy` → `verify_with_notary` → `draft_cover_letter` (HITL) |
| `plan_precision_day` | `regime?` | `audit_unified_profile` → `diagnose_funnel` → `plan_daily_portfolio` |
| `prepare_for_interview` | `vacancy_title?` | `build_interview_prep` → `adapt_resume_ats` → `osint_employer` (строго до интервью) |
| `audit_hh_profile_8_readers` | `resume_id?` | `audit_unified_profile` → `simulate_hh_8_readers` → `compute_recourse` |

## 5. Подключение в 1 клик и готовые конфигурации

### Автонастройка Antigravity и OpenAI Codex CLI в 1 шаг

Самый быстрый способ подключить оба локальных агента без ручного редактирования конфигов и без записи `HH_AGENT_MCP_TOKEN` в JSON/TOML:

```powershell
# Автоматический запуск + автоподключение Antigravity и Codex:
.\start.bat -ConnectAgents

# Или отдельно к уже работающему локальному Docker / Web-серверу:
hh-agent connect-agents --url http://127.0.0.1:8787/mcp --env-file .env

# Подключение к личному 24/7 HTTPS-серверу (deploy/deploy-vps.sh):
hh-agent connect-agents --url https://hh.your-domain.example/mcp --env-file .env
```

Готовые декларативные шаблоны манифестов без встроенных секретов (`28` read-only инструментов, `Zero-PII`) лежат в [`deploy/plugin-manifests/antigravity-plugin.json`](../deploy/plugin-manifests/antigravity-plugin.json) и [`deploy/plugin-manifests/codex-mcp-manifest.json`](../deploy/plugin-manifests/codex-mcp-manifest.json).

Выполните команду на компьютере с клиентами, в каталоге проекта. Для Docker сперва запустите контейнер. Кнопка в панели на сетевом адресе покажет команду для хоста. В локальном режиме панель может записать настройки напрямую.

По умолчанию команда проверяет обе конфигурации. Для одного клиента укажите `--client codex` или `--client antigravity`. Команда запрашивает у `/mcp` сведения о сервере и каталог из 28 разных инструментов с `readOnlyHint=true`. Ошибка проверки даёт ненулевой код возврата. Конфигурации клиентов в этом случае остаются на месте. Режим `--dry-run` показывает план без записи. Флаг `--no-probe` нужен только при настройке до старта сервера.

- Antigravity использует `~/.gemini/config/mcp_config.json`. Для старого клиента укажите его файл через `--antigravity-config`.
- Codex использует `$CODEX_HOME/config.toml` или `~/.codex/config.toml`. Проверить регистрацию можно командой `codex mcp get hh-agent`.
- Мост читает ключ из указанного файла окружения, затем из переменной окружения. Не добавляйте ключ к URL. Вне loopback требуется HTTPS.
- После первого подключения обновите список серверов в клиенте или откройте новую сессию. Проверьте доступность `get_funnel_stats`. Успешная проверка HTTP сама по себе не подтверждает перезагрузку клиента.

### Проверка Codex

Проверяйте подключение на машине, где работает Codex CLI. Установите пакет из корня проекта и запустите панель с `--with-mcp`. Для Docker достаточно запущенного сервиса `hh-agent-web` и установленного локально моста.

```bash
python -m pip install -e . --no-deps
hh-agent connect-agents --client codex --dry-run
hh-agent connect-agents --client codex
python scripts/check_codex.py
```

Для личного VPS передайте обеим командам настройки и проверке одинаковые `--url https://hh.your-domain.example/mcp --env-file .env`. В локальном файле должен быть тот же токен, что на сервере. Не копируйте в чат файл или его содержимое.

[Проверка](../scripts/check_codex.py) запрашивает регистрацию через `codex mcp get hh-agent --json`. Она сверяет команду и аргументы с ожидаемыми, запускает штатный мост из пустого каталога и проверяет ответы на запросы MCP. Для `tools/call` используется локальный разбор синтетического текста через `parse_telegram_vacancy`. Вход в Telegram, обращение к hh.ru и оплата вызова модели для этого не нужны.

Успешный результат содержит `versions_match: true`, `read_only_tools: 28` и `sample_parsed: true`. В самом Codex проверьте доступ к `get_funnel_stats` в новой сессии. Доступ к данным ограничен настройками клиента. Содержимое ответов инструментов может передаваться модели.

| Что произошло | Как действовать |
| --- | --- |
| Регистрация отсутствует | Проверьте `CODEX_HOME`, повторите настройку с `--client codex` в окружении нужного пользователя. |
| Команда отличается или включён фильтр | Сопоставьте конфигурацию с `--dry-run`. Проверка останавливается до запуска незнакомой команды. Сохраните намеренные ограничения доступа. |
| Версии не совпадают | Сверьте версию установленного пакета и запущенного контейнера. При обновлении контейнера сохраните том состояния. |
| HTTP 401 | Проверьте путь к файлу окружения. Мост повторит запрос один раз, только если прочитал изменившийся токен. |
| HTTP 429 | Дождитесь интервала `error.data.retry_after_seconds`, если сервер его передал. Мост не повторяет запрос в цикле. |
| Сеанс потерян после перезапуска | Мост повторно выполняет инициализацию при HTTP 404 и один раз повторяет исходный запрос. |

### Ручная генерация конфигураций для других хостов

Команда генерации с абсолютными путями вашей машины:

```powershell
hh-agent mcp-config --client claude-desktop
hh-agent mcp-config --client cursor
hh-agent mcp-config --client vscode
hh-agent mcp-config --client antigravity
hh-agent mcp-config --client antigravity-live --host 127.0.0.1 --port 8787 --env-file .env
hh-agent mcp-config --client codex
hh-agent mcp-config --client codex-live --host 127.0.0.1 --port 8787 --env-file .env
hh-agent mcp-config --client http --host 127.0.0.1 --port 8765
```

Готовые шаблоны лежат в [`examples/mcp/`](../examples/mcp/claude_desktop_config.json):
- `claude_desktop_config.json`
- `cursor_mcp.json`
- `vscode_mcp.json`
- `antigravity_mcp.json`
- `antigravity_live_mcp.json` (живой Docker `/mcp` через `hh-agent mcp-bridge`, без секретов в конфиге)
- `codex_live_mcp.toml` (живой `/mcp` для OpenAI Codex CLI через `hh-agent mcp-bridge`)
- [`examples/skills/hh-agent/SKILL.md`](../examples/skills/hh-agent/SKILL.md) — переносимый Agent Skill с прогрессивным раскрытием ([`references/cli-recipes.md`](../examples/skills/hh-agent/references/cli-recipes.md) по требованию, автоматическая проверка бюджета метаданных `<= 100` токенов через `python scripts/check_skill_budget.py`) для Antigravity, Claude Code (`claude mcp add hh-agent -- hh-agent-mcp --transport stdio`), Codex CLI и Cursor с краткой сводкой `hh-agent express --compact`. Для установки в обоих клиентах сохраните файл как `~/.agents/skills/hh-agent/SKILL.md`. На шести синтетических вакансиях из `sample_vacancies_osint.json` краткие ответы CLI занимали на 76–88% меньше байтов UTF-8 при фиксированной дате 29 декабря 2026 года. Доля зависит от входных данных. Расход токенов не измерялся.
- [`streamable_http_client.py`](../examples/mcp/streamable_http_client.py) — запускаемый stdlib-клиент проверки Streamable HTTP.

### Запуск Streamable HTTP локально и с токеном

```powershell
# Локально (loopback 127.0.0.1):
hh-agent-mcp --transport http --host 127.0.0.1 --port 8765

# С Bearer-токеном (обязательно для не-loopback хостов):
$env:HH_AGENT_MCP_TOKEN="replace-with-strong-random-token"
hh-agent-mcp --transport http --host 0.0.0.0 --port 8765 --auth-token-env HH_AGENT_MCP_TOKEN --allowed-origin https://your-host.example
```

Проверка:

```powershell
python examples/mcp/streamable_http_client.py --url http://127.0.0.1:8765/mcp
```

## 6. Облачные агентские VM (`Claude Duet`, `OpenAI Dots`, `Meta Muse`, `xAI Grok Bot`) и протокол `A2A`

Для постоянно живущих облачных агентских сред предусмотрена генерация `Zero-Secret` профилей управления и делегированных бюджетных мандатов-конвертов `PolicyEnvelopeMandate` ([глава 25](25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md)):

```powershell
# Zero-Secret профили для всех 4 облачных агентских платформ:
hh-agent cloud-agent-config --platform all --mcp-url https://hh.your-domain.example/mcp

# Снимок Personal Career OS и утренняя Zero-PII сводка изменений (Morning Brief):
hh-agent career-os --mode passive_radar --current-net-rub 240000
hh-agent a2a-handshake --morning-brief
```

Облачные агенты используют те же 28 read-only инструментов MCP (разделённые по ролям `scout`, `analyst`, `prep_and_audit`), компактный триаж `hh-agent express --compact` и атомарную очередь `VacancyInbox`, а выпуск одноразовых мандатов одобрения и раскрытие контактов на шаге 4 протокола `a2a-hiring-handshake/2027-v1` контролируются `MandateAuthority` и отпечатком SHA-256 `Master Fact Ledger`.

## 7. Тестирование

- [`tests/test_mcp_agents.py`](../tests/test_mcp_agents.py) покрывает согласование версий, уведомления без ответа, `structuredContent`, строгие схемы и `readOnlyHint`, бинарный framing (`Content-Length` + NDJSON), Zero-PII ресурсы и шаблоны, 4 промпта, Streamable HTTP e2e + `/.well-known/agent.json`, Origin/Bearer защиту (fail-closed) и генератор `mcp-config`.
- [`tests/test_personal_career_os_a2a_2027.py`](../tests/test_personal_career_os_a2a_2027.py) проверяет криптографию RFC 8032 Ed25519 + W3C VC 2.0 `eddsa-jcs-2022`, конверты `PolicyEnvelopeMandate`, профили 4 облачных агентов, эскроу контактов A2A и зарплатный торг Нэша `ZOPA`.

## Профили инструментов

Для ежедневного триажа используйте `hh-agent-mcp --tool-profile core` (7 команд и `discover_tools`). В режиме core каталог показывает имена и роли. Для вызова остальных инструментов перезапустите сервер с профилем scout, analyst, prep или full. По умолчанию full предоставляет 28 инструментов. Профиль ограничивает также прямые вызовы. Флаг поддерживают hh-agent mcp-serve и hh-agent serve.

## Подпись публичной карточки

Команда `hh-agent agent-card --signing-seed-file PATH` принимает отдельный двоичный seed Ed25519 ровно из 32 байтов. Храните его вне репозитория с доступом только владельцу. Ключ релизов SSH для этого не используется. Без флага экспорт и веб-маршрут остаются неподписанными.

В экспортируемом объекте `agentCard` после удаления контактных данных создаётся [отделённая подпись по правилам A2A](https://a2a-protocol.org/v1.0.0/specification/). Вход JWS включает защищённый заголовок и канонический JSON RFC 8785 без `signatures`. Проверяйте `verify_agent_card_signature(card, trusted_public_key)` с заранее известным 32-байтовым открытым ключом. Подпись распространяется только на карточку. Она не подтверждает достоверность опыта, содержимое соседнего массива VC или соответствие всей экспериментальной схемы стандарту A2A v1.0.
