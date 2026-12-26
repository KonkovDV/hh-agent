---
title: "16. Закрытие внешнего аудита безопасности и инженерии (v1.3.0)"
doc_id: "16"
status: active
version: "1.3.0"
last_updated: "2026-12-26"
---

[← Карта документов](README.md) · [README](../README.md) · [← 15](15_FSP_TALENT_GITHUB_AND_PRODUCT_RADAR_SOTA.md)

# 16. Закрытие внешнего аудита безопасности и инженерии (`v1.3.0`)

По итогам внешнего аудита (`HEAD 36b11cb`, затем актуализировано поверх `v1.2.0`) закрыты все замечания приоритетов **P0 (High)**, **P1 (Medium)** и **P2 (Low)**.

## 1. Сводная матрица исправлений

| ID | Приоритет | Суть проблемы | Исправление в `v1.3.0` | Проверяемое утверждение |
|---|---|---|---|---|
| **H-1** | P0 | DNS-rebinding: отсутствие проверки заголовка `Host` на GET | `is_host_allowed()` + `_check_host()` первой строкой в `do_GET/POST/DELETE` (`mcp_http.py`, `web_dashboard.py`) → `421 Misdirected Request`; `db_path` убран из `/health` | `C-74` |
| **H-2** | P0 | Неполное покрытие `MandateAuthority` (CLI/Telegram без мандата, `None` fail-open) | По умолчанию `ApplicationPipeline` создаёт `MandateAuthority`, требует погашение `nonce` на всех путях одобрения; явный `None` → `MandateError("MANDATE_AUTHORITY_MISSING")` | `C-77` |
| **M-1** | P1 | `hmac.compare_digest(str, str)` падает с `TypeError` на не-ASCII | `safe_equal_str()` с UTF-8 `surrogatepass` во всех HTTP и Telegram проверках | `C-75` |
| **M-2** | P1 | Нотариус пропускал черновики на неизвестную вакансию и не проверял `cited_fact_ids` | `UNKNOWN_VACANCY_IN_PACKAGE` и `UNKNOWN_CITED_FACT` в `notary.py` (`OFF == ON` сохранён) | `C-78` |
| **M-3** | P1 | Кнопка `approve` сразу списывала суточную квоту как `SUBMITTED` | Двухшаговый HITL: `approve_draft()` (`APPROVED`) + `confirm_submitted()` (`SUBMITTED`), `/confirm-sent`, CLI `approve --approve-only` и `confirm-sent` | `C-77` |
| **M-4** | P1 | Telegram: отсутствие проверки `from.id` и запрета approval в группах, риск `409 Conflict` | `_is_authorized_sender()` + `TG_ADMIN_USER_ID`, запрет в группах (`require_private=True`), `_poll_lock` (`AlreadyRunningError`) | `C-79` |
| **M-5** | P1 | `TokenBucketRateLimiter` без `threading.Lock` | `self._lock` вокруг refill/резервирования слота (сон вне lock) | `C-80` |
| **M-6** | P1 | Устаревшее описание доступности `api.hh.ru` | В `README.md`, `README.en.md`, `LIMITS.md`, `docs/13` и `.env.example` явно указано закрытие applicant API (`15.12.2025`) и неавторизованного поиска (`04.2026`) | `LIMITS.md` |
| **P2 #1** | P2 | Опечатка `blind_spam_200` в `README.md` | Исправлено на `blind_spray_200` | `README.md` |
| **P2 #2** | P2 | Ссылка на ст. 1334 ГК РФ рядом с TTL ПДн | Убрана из комментариев TTL хранения (`config.example.toml`, `models.py`, `storage_sqlite.py`, `cli.py`); оставлена только ст. 5 ч. 7 152-ФЗ | `config.example.toml` |
| **P2 #3** | P2 | Реальная организация в фикстурах | Заменена на синтетическую «ФГБУ БиоМед Пример» и синтетический валидный ИНН `7700000016` | `C-82` |
| **P2 #4** | P2 | MCP HTTP: `GET /mcp -> 404`, приём batch-массивов, нет проверки сессий, нет таймаута | `GET /mcp -> 405`, запрет batch (`400`), `404` на неизвестную/удалённую `Mcp-Session-Id`, `timeout = 15.0` | `C-76` |
| **P2 #5** | P2 | `except Exception -> 400 {str(exc)}` в Web API | Типизированный маппинг (`404`/`403`/`409`/`400`/`500 Internal server error` с логом в `stderr`) | `C-81` |
| **P2 #6** | P2 | Гонка прав при `TokenStore.save()` | На POSIX файл создаётся сразу с `0o600` через `os.open()` | `C-80` |
| **P2 #7** | P2 | `strip_hh_html()` декодировал сущности до удаления тегов | Порядок исправлен: удаление тегов, затем `html.unescape()` | `C-80` |
| **P2 #8** | P2 | `Retry-After` без HTTP-date | `_parse_retry_after()` разбирает секунды и RFC 7231 HTTP-date | `C-80` |
| **P2 #9** | P2 | Docker: образ без digest, жёстко примонтированный `config.example.toml` | `@sha256:` pin в `deploy/Dockerfile`, переменная `HH_AGENT_CONFIG_FILE` в `deploy/docker-compose.yml` | `C-83` |
| **P2 #10–#11** | P2 | Неиспользуемые extras и устаревший `description` в `pyproject.toml` | Удалены `api`/`llm`/`mcp` extras, обновлён `description` | `pyproject.toml` |
| **P2 #12** | P2 | Неархивированные ориентиры лекции `22.11.2026` | Явная оговорка в `docs/01`, `LIMITS.md` и `CLAIMS_REGISTRY.md` (`C-43`) | `C-43` |
| **P2 #13** | P2 | Пропуск `message.caption` в Telegram-боте | Поддержан `message.text or message.caption` | `C-79` |

## 2. Проверка регрессионным набором

Все 8 новых тестов сосредоточены в [`tests/test_security_audit_hardening_v130.py`](../tests/test_security_audit_hardening_v130.py) (итого `112` тестов, `0` пропусков, `83` проверяемых утверждения).

## 3. Верификационный патч `v1.3.1`

По результатам повторного независимого аудита тега `v1.3.0` закрыты 6 остаточных замечаний:

- **`#1`:** диапазон в шапке [`CLAIMS_REGISTRY.md`](../CLAIMS_REGISTRY.md) обновлён на `C-01`–`C-85`, в [`scripts/lint_claims.py`](../scripts/lint_claims.py) добавлена проверка `check_claims_registry_range()` (непрерывность `C-01..C-NN` и совпадение с шапкой).
- **`#2`:** About-описание репозитория на GitHub обновлено с `21` до `24 read-only MCP tools`.
- **`#3`:** `employer_id` в фикстурах заменён с `emp_csp_fmba_03` на `emp_biomed_demo_03`, hygiene-тест расширен на кириллицу и латиницу (`фмба`, `цсп`, `fmba`, `emp_csp`).
- **`#4`:** `POST /mcp` (кроме `initialize`) и `DELETE /mcp` без заголовка `Mcp-Session-Id` возвращают `HTTP 404` (`-32001` на `POST`) (`C-84`).
- **`#5`:** `ApplicationPipeline.confirm_submitted()` синхронно вызывает `self.daily_limiter.record(...)`, а `_check_budgets()` проверяет и SQLite, и in-memory `RollingDailyLimiter` (`C-85`).
- **`#6`:** базовый образ в [`deploy/Dockerfile`](../deploy/Dockerfile) обновлён до проверенного multi-arch OCI digest `sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76`; неподписанный статус git-тегов (`verified: false`) явно указан в [`LIMITS.md`](../LIMITS.md) и [`SECURITY.md`](../SECURITY.md).

Итого в `v1.3.1`: `113` тестов (`0` пропусков), `85` проверяемых утверждений.
