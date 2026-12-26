---
title: "17. Живое развёртывание hh.ru, мост MCP и локальная Ollama в Docker (v1.4.0)"
doc_id: "17"
status: active
version: "1.4.0"
last_updated: "2026-12-27"
---

[← Карта документов](README.md) · [README](../README.md) · [← 16](16_EXTERNAL_SECURITY_AUDIT_HARDENING_V130.md)

# 17. Живое развёртывание `hh.ru`, мост MCP и локальная Ollama в Docker (`v1.4.0`)

Документ обобщает инженерные улучшения, внесённые по итогам **живой эксплуатации** `hh-agent v1.3.1` с реальным аккаунтом `hh.ru` в режиме read-only браузера, локальным Docker-стеком и локальной Ollama. Все примеры ниже строго обезличены (Zero-PII): без ФИО, контактов, реальных идентификаторов резюме, названий компаний из личных переговоров и числовых значений персональных рейтингов.

## 1. Архитектура живого подключения ИИ-агентов (`hh-agent mcp-bridge`)

При запуске `hh-agent` в Docker (`deploy-hh-agent-web-1`, `http://127.0.0.1:8787/`) эндпоинт `/mcp` защищён обязательным Bearer-токеном (`HH_AGENT_MCP_TOKEN`) и строгим контролем `Mcp-Session-Id` (`HTTP 404` при отсутствии или истечении сессии).

Чтобы внешние stdio-клиенты (Antigravity, Claude Desktop, Cursor, VS Code) работали с живым контейнером **без хранения токена в клиентских JSON-конфигах**, в пакет добавлен stdlib-модуль [`src/hh_agent/interfaces/mcp_bridge.py`](../src/hh_agent/interfaces/mcp_bridge.py) и CLI-команда `hh-agent mcp-bridge`:

- читает `HH_AGENT_MCP_TOKEN` из окружения или файла `.env` исключительно в рантайме (никогда не пишет токен в `stdout`/`stderr`);
- поддерживает оба формата framing (`NDJSON` и `Content-Length`) и отвечает в формате входящего запроса;
- сохраняет `initialize`-запрос и при `HTTP 404` (например, после `docker restart`) автоматически переинициализирует сессию и прозрачно повторяет запрос;
- при `HTTP 401` перечитывает `.env` (поддержка ротации токена) и выполняет один повтор;
- при `EOF` закрывает сессию вызовом `DELETE /mcp` (best-effort, таймаут `2 с`).

Генерация готового конфига без секретов:

```bash
hh-agent mcp-config --client antigravity-live --host 127.0.0.1 --port 8787 --env-file .env
```

## 2. Безопасное подключение локальной Ollama из Docker (`host.docker.internal`)

При локальном запуске Ollama на хосте изнутри Docker-контейнера адрес `localhost:11434` указывает на сам контейнер, а штатный alias хост-машины `host.docker.internal:11434` раньше блокировался общим правилом `.endswith(".internal")` в [`url_guard.py`](../src/hh_agent/safety/url_guard.py).

Исправление в `v1.4.0` сохраняет принцип fail-closed:

- разрешается **исключительно** точное имя `host.docker.internal` и **только** при `allow_private=True`;
- `metadata.google.internal` и любые другие `*.internal` хосты остаются жёстко заблокированными при любых значениях флагов;
- при `resolve_dns=True` каждый IP-адрес, полученный для `host.docker.internal`, обязан быть частным или loopback (`not _is_blocked_ip(ip, allow_private=True)`); link-local (`169.254.0.0/16`) и публичные адреса отклоняются с `UnsafeUrlError`;
- в [`deploy/docker-compose.yml`](../deploy/docker-compose.yml) добавлен `extra_hosts: ["host.docker.internal:host-gateway"]` для совместимости с Linux Docker Engine;
- в [`.env.example`](../.env.example) задокументированы `LLM_BASE_URL` и `LLM_MODEL` (100% локально и приватно по 152-ФЗ).

## 3. Уточнения аудитора Единого профиля по данным реальной эксплуатации

По результатам read-only разбора многопрофильного аккаунта `hh.ru` в [`freshness.py`](../src/hh_agent/application/freshness.py) добавлены и уточнены 3 проверки:

| Код | Уровень | Суть наблюдения и улучшение |
|---|---|---|
| `MULTI_ROLE_TITLE` | `warning` | Убрано ложное срабатывание на запятые внутри скобок со стеком (например, `Инженер-программист (Python, C++, ROS 2)`). Срабатывание сохраняется на `/`, `\|`, запятую вне скобок и перегруженные SEO-заголовки (`> 70` символов). |
| `MISSING_DESIRED_SALARY` | `warning` | Отмечает слоты без указанной желаемой зарплаты: они теряют полноту карточки (`80%` вместо `100%`) и выпадают из зарплатных фильтров. |
| `CROSS_SLOT_METRIC_CONFLICT` | `warning` | Ловит противоречивые числовые значения одной и той же внешней платформы/рейтинга (`leetcode`, `rosalind`, `codeforces`, `kaggle`, `codewars`) в разных фактах профиля — защита рубрики `consistency` LLM-судьи. |

## 4. Наблюдаемость очереди и Zero-PII гигиена черновиков

- **`review_items` в `/api/state`:** добавлено поле `employer_name` в [`web_dashboard.py`](../src/hh_agent/interfaces/web_dashboard.py), чтобы Web UI и внешние интеграции сразу отображали работодателя на карточках `AWAITING_APPROVAL` / `APPROVED` / `PAUSED_HUMAN_ACTION`.
- **Безопасная подпись черновиков:** `_safe_signature()` в [`llm_providers.py`](../src/hh_agent/infrastructure/llm_providers.py) заменяет пустое имя или плейсхолдеры (`"Кандидат"`, `"candidate"`, `"user"`, `"demo"`) на `[Ваше имя]`, исключая случайную отправку письма с заглушкой в подписи.
- **Синхронизация fallback-текста MCP:** в `_LIMITS_FALLBACK_MD` ([`mcp_server.py`](../src/hh_agent/interfaces/mcp_server.py)) исправлено число инструментов с `21` на `24`.

## 5. Browser-first протокол работы с живым `hh.ru`

С учётом закрытия applicant API (`15.12.2025`) и неавторизованного поиска (`04.2026`) рекомендуемый рабочий цикл:

1. **Read-only осмотр** во встроенном браузере (или ручное копирование JD в Web UI): снятие структуры резюме без ПДн, сводки переговоров и свежих вакансий без автооткликов и без обхода проверок.
2. **Локальный Zero-PII профиль** в gitignored `data/private/candidate_profile.json` и Docker-томе `/home/hhagent/outputs/candidate_profile.local.json`.
3. **Прогон через живой конвейер** (`POST /api/ingest/jd`): `Tier0Filter → Tier1HybridScorer → ResumeSlotSelector → MirrorHHJudge → CoverLetterGenerator → PalermoVetoGate → Notary (OFF == ON) → SQLiteStateRepository` (SHA-256 хэш-цепочка + Merkle-корень).
4. **Двухшаговый HITL:** ревью черновика в Web UI (`AWAITING_APPROVAL`) → криптографическое одобрение (`APPROVED`) → ручная отправка на `hh.ru` → подтверждение (`SUBMITTED`).

Практический инсайт живого прогона: слот с раздутым списком навыков (`> 25`) проигрывает штрафу за размытие более узкому слоту (`8` навыков) — `SKILL_LIST_BLOAT` подтверждается не только эвристически, но и поведением `ResumeSlotSelector`.

## 6. Проверяемые утверждения и тесты

Изменения закреплены утверждениями `C-86`–`C-90` в [`CLAIMS_REGISTRY.md`](../CLAIMS_REGISTRY.md) и 6 оффлайн-тестами в [`tests/test_live_deployment_v140.py`](../tests/test_live_deployment_v140.py).

## 7. Глубокое усиление `v1.4.1`

По итогам прогона покрытия (`pytest --cov`) и аудита краевых случаев:

- **Trailing-dot SSRF-фикс (`url_guard.py`, `C-91`):** добавлено `.rstrip(".")` к `parts.hostname`, закрывающее обход через FQDN с точкой на конце (`http://metadata.google.internal./v1`, `http://localhost./v1`).
- **UTF-8 BOM в `.env` и покрытие `mcp_bridge.py` (`C-92`):** `read_mcp_token()` читает `.env` через `encoding="utf-8-sig"`; `serve_stdio_bridge()` полностью покрыт тестом (NDJSON, `Content-Length`, отказ batch `-32600`, уведомления `202`, reload токена при `401`, `URLError → -32002`).
- **Атомарная перегенерация черновиков `redraft_awaiting` (`pipeline.py`, `web_dashboard.py`, `cli.py`, `C-93`):** выделен helper `_run_in_tx()`, добавлены `ApplicationPipeline.redraft_awaiting()` (строго для `AWAITING_APPROVAL`, с повторным `AntiSlopLinter` + `PalermoVetoGate` + `Notary OFF == ON`, без списания квоты), `POST /api/applications/{id}/redraft` и CLI `hh-agent redraft --vacancy-id ... | --all`.
- **Синхронизация счётчика MCP (`lint_claims.py`, `C-94`):** добавлена проверка `check_mcp_tool_count_sync()`, не допускающая устаревшего `21` вместо `24` в `README.md`, `README.en.md`, `ADR-004`, `docs/13` и `mcp_server.py`; добавлен шаблон [`examples/mcp/antigravity_live_mcp.json`](../examples/mcp/antigravity_live_mcp.json).
