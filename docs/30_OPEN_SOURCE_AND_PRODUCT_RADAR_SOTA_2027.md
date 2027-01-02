# 30. Открытые решения и Product Radar: SOTA-идеи 2027 для `hh-agent`

[Карта документов](README.md) · [MCP-интеграция](12_MCP_AGENT_INTEGRATION.md) · [Ограничения](../LIMITS.md) · [Реестр проверок](../CLAIMS_REGISTRY.md)

## Назначение

Обзор опенсорс-решений и продуктов Product Radar, релевантных `hh-agent`, с отбором идей, которые стоит
переносить в ядро. Документ фиксирует внешние ориентиры, а не маркетинговые обещания.

## Что смотрели

| Источник | Сильные стороны | Что уже есть в `hh-agent` | Что взяли / стоит взять |
|---|---|---|---|
| [`srbhr/Resume-Matcher`](https://github.com/srbhr/Resume-Matcher) (Apache‑2.0) | ATS-score без LLM, keyword highlighting, ATS parse-check, critique/rewrite с фактчеком («не добавлять числа, имена, инструменты»), подтверждение навыков пользователем | `ZeroFabricationResumeAdapter`, `verify_ats_roundtrip`, `ClaimVerifier`, `AntiSlopLinter` | Идея «критика → переписывание → фактчек» уже покрыта; полезно добавить отдельный отчёт «какие слова добавлены и куда» при правке резюме |
| [`feder-cr/Jobs_Applier_AI_Agent`](https://github.com/feder-cr/Jobs_Applier_AI_Agent) (AIHawk) | Поиск по 38 источникам, MCP-режим, user-confirmed отправка, отчёты по каждой заявке | Read-only MCP, HITL по умолчанию, мандаты, audit-журнал | Не копировать авто-филл внешних форм; сохранять HITL и локальный контур |
| [`AgentShekel/hh-bot`](https://github.com/AgentShekel/hh-bot) | Telegram-бот, multi-resume routing, score-порог, пакетный режим, мониторинг TG-каналов | Telegram HITL, выбор слота, `resume_slots`, `TelegramVacancyParser` | Полезны «ручной / автоматический» режимы и per-vacancy карточка с кнопками; у нас уже сильнее контроль согласия |
| [`ekhodzitsky/jobsmith`](https://github.com/ekhodzitsky/jobsmith) | Rust CLI, альтернативные источники (Хабр Карьера, Работа России, GeekJob), офлайн-статистика зарплат | `VacancyInbox`, `import-career-feed`, `market_intelligence`, `search_lab` | Идея «несколько источников без OAuth» уже есть; полезно расширять список локальных фидов |
| [`amir-sohel-builds/jobfunnel`](https://github.com/amir-sohel-builds/jobfunnel) | Детерминированный конвейер, прозрачные правила, SQLite-воронка, LLM только в «tailoring» | Tier0/Tier1 детерминированы, LLM только в судье/письмах, SQLite-воронка | Подтверждает архитектурный выбор: «no LLM in core loop» |
| [`eIGato/job-funnel`](https://github.com/eIGato/job-funnel) | Локальные эмбеддинги/ONNX для ранжирования (zero tokens), человек отправляет сам | Гибридный лексический Tier1 + RRF/BM25; embedding-канал не обязателен | Направление на будущее: опциональный локальный эмбеддинг-канал, не заменяющий детерминированный скоринг |
| [`iraguzov/hh-mcp-server`](https://github.com/iraguzov/hh-mcp-server) | MCP через Playwright для hh.ru | Zero-Playwright/Zero-secret контур, read-only MCP, Streamable HTTP | Не брать браузерную автоматизацию: риск бана и нарушения правил площадки; у нас fail-closed |
| [AIHawk MCP](https://github.com/feder-cr/Jobs_Applier_AI_Agent) | MCP как интерфейс к поиску работы | 28 read-only инструментов, Zero-PII ресурсы | Усиливать read-only границу и TTL сессий (сделано) |
| Product Radar: HireSeeker (`productradar.ru/product/hireseeker`), RoleFind, Quick Offer | Агрегация источников, удаление дублей, «умные письма», авто-отклики | Дедуп, `Seen` TTL, `AntiSlop`, HITL, мандаты | Брать только UX-идеи (единый inbox/дубли/напоминания), не брать безконтрольные авто-отклики |
| Product Radar: HRtech-обзор (Vc.ru, 2026–2027) | Рост AI-спама, важность доказательств и ручного контроля | `OFF == ON`, Zero-Fabrication, audit journal | Позиционировать `hh-agent` как «доказуемый» помощник, а не «ещё один автоотклик» |

## Ключевые SOTA-уроки и что внедрено сейчас

1. **MCP Streamable HTTP: TTL и лимит сессий.**
   GitHub Security Advisory `GHSA‑84m7‑p3x7‑pcfv` (сентябрь 2026) показал, что stateful MCP-серверы
   без reclaim сессий позволяют неограниченно растить память. В `interfaces/mcp_http.py` добавлены:
   - `_MAX_SESSIONS = 256` (уже было);
   - `_DEFAULT_SESSION_IDLE_TIMEOUT_S = 1800`;
   - ленивая очистка и проверка простоя при каждом запросе;
   - `DELETE /mcp` учитывает TTL;
   - тест `test_mcp_http_session_idle_ttl_expires_and_cap_returns_429`.
2. **Библиотека MCP: сессия — не аутентификация.**
   Сессионный ID не заменяет Bearer/Origin/Host. В `hh-agent` каждый сетевой запрос по-прежнему
   проходит `_check_host`, `_check_origin`, `_check_auth`, а `Mcp-Session-Id` проверяется как
   корреляционный идентификатор. Для multi-principal развёртываний стоит добавить привязку сессии
   к отпечатку Bearer-токена (в бэклоге).
3. **LLM-as-a-judge: позиция и порядок.**
   Обзоры 2026 года (CaLLM, Probe-and-Steer, Balanced Permutations, arXiv 2602.02219) подчёркивают
   position bias в rubric-based judging. У нас порядок критериев канонический
   (`mandatory`, `cutoff`, `criterion_id`), а баллы считает код; для будущих версий стоит добавить
   аудит «перевёрнутого порядка» на подвыборке и метрику согласованности.
4. **ATS и резюме.**
   Resume-Matcher v1.4 подтверждает наш курс: `Zero-Fabrication`, `ClaimVerifier`, отказ от
   придуманных метрик, round-trip DOCX. Полезно отображать пользователю «где именно добавлен
   подтверждённый навык» и «что осталось пробелом».
5. **Детерминированный core loop.**
   JobFunnel и Job-funnel показывают, что рынок движется к прозрачным локальным правилам;
   `hh-agent` уже на этом пути, а LLM используются как советники, а не как источник истины.
6. **Приватность и полномочия.**
   A2A + W3C VC 2.0 + `PolicyEnvelopeMandate` — редкий для OSS набор; сохранять его как
   дифференциатор, не размывая read-only границу.
7. **Инженерный гейт.**
   В `scripts/agent_gate.py` добавлен `--cov-branch` для PR-гейта (фактическое покрытие ветвей — 87%);
   пороги line-coverage дополняются тестами интерфейсов и отказоустойчивости.

## Границы

Документ не является обзором рынка или юридической консультацией. Внешние продукты и метрики
могут меняться; данные о вакансиях/зарплатах в `hh-agent` — это только входная выборка или
локальная модель, а не факт рынка. Все внешние ссылки — информационные.

## Автоматический mutation score (расширение 47 ручных кейсов)

В дополнение к `scripts/check_mutations.py` (47 ручных граничных мутаций) добавлен
`scripts/mutation_score.py`: он автоматически генерирует операторные мутации сравнений
в критичных модулях (`notary`, `calibration`, `bandit`, `jcs_merkle`, `salary_tax`) и
запускает для каждой изолированную копию пакета с профильными тестами.

Текущий замер (2027-01-02): **24/30 = 80%** (без учёта эквивалентных мутантов и
без привязки к полному набору тестов; сам скрипт не входит в обязательный PR-гейт и
используется как инструмент разработки). Запуск:

```bash
python scripts/mutation_score.py --json
```

Кроме того, DDL-схема SQLite вынесена в `infrastructure/storage_schema.py` (уменьшение
`storage_sqlite.py`), а покрытие ветвей контролируется в PR-гейте (`--cov-branch`).

## Полная автоматизация проверок

Единая команда для end-to-end аудита локального контура:

```bash
python scripts/check_all.py --json
```

Она последовательно запускает `try.js`-паритет, `lint_claims`, проверку ссылок, офлайн-контур,
API-pivot, skill budget, полный `check_cycle`, `check_runtime`, `check_codex`, benchmark,
auto-mutation score и полный `agent_gate --tier pr`; для проверок окружения без запущенной
панели доступен флаг `--skip-live`.

Auto-mutation-score поддерживает параллельный запуск (`--workers 4`, default 4; 53 с → 16 с на текущем наборе).
