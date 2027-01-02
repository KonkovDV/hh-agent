---
title: "27. Регуляторная и рыночная готовность к 2027 году"
doc_id: "27"
status: active
version: "1.21.1"
last_updated: "2027-01-01"
---

[← Карта документов](README.md) · [README](../README.md) · [← 26](26_POST_APPLICATION_COMPLETENESS.md) · [Ограничения](../LIMITS.md)

# 27. Регуляторная и рыночная готовность к 2027 году

Глава сводит механизмы, обеспечивающие устойчивую работу `hh-agent` без привязки к закрытым внешним API, с календарными порогами 2027 года, прозрачным человеческим контролем и нулевыми runtime-зависимостями (`Python 3.12+` stdlib). Все описанные ниже отчёты являются информационными инструментами и не заменяют юридическую сертификацию.

## 1. Пивот API `hh.ru` (`2027-02-08`) и оффлайн-каналы

С `2027-02-08` (включительно) чтение вакансий через API `hh.ru` требует соответствующих прав доступа. Ядро `hh-agent` сохраняет полную работоспособность через оффлайн-каналы:

- **`hh_api_access_advisory()`** (`src/hh_agent/infrastructure/hh_api_adapter.py`) возвращает статус до/после `HH_API_VACANCY_POLICY_DATE = date(2027, 2, 8)` и список оффлайн-маршрутов; выводится в `hh-agent doctor` и помечает `sync-live` как `deprecated`.
- **Оффлайн-ввод вакансий:** браузерная проверка `site/try.html` (`connect-src 'none'`), папка `VacancyInbox` (`data/private/vacancies`), локальный импортёр JSON/CSV фидов `hh-agent import-career-feed` и `hh-agent express --vacancy-file`.
- **Автопроверки:** диагностика [`scripts/check_api_pivot.py`](../scripts/check_api_pivot.py) (по умолчанию 0 сетевых вызовов; флаг `--live` — opt-in) и lint-правило `scripts/lint_claims.py::check_api_pivot_claims()`, блокирующее возврат устаревших обещаний о чтении вакансий без токена в активной документации.

```bash
python scripts/check_api_pivot.py
hh-agent import-career-feed --input feed.json --out-inbox-dir data/private/vacancies
```

## 2. Календарный МРОТ-2027 и Pay Transparency

- **МРОТ (`mrot_for_date` / `mrot_info_for_date`):** единый источник правды в `src/hh_agent/domain/salary_tax.py` применяет **действующий с `2027-01-01` федеральный МРОТ-2027 `28 935 ₽`** (и исторический порог `27 093 ₽` для вакансий до `2026-12-31`). Порог используется в `VacancyRedFlagDetector` (`BELOW_MROT_2026` / `BELOW_MROT_2027`), `compute_salary_quartiles()`, `score_vacancy_multidim()`, `a2a_protocol.py`, `precision_strategy.py`, `GET /api/readiness-2027` и браузерном `site/try.js`.
- **EU Pay Transparency (`SALARY_HISTORY_QUESTION`):** 9-факторный `VacancyRedFlagDetector` и `site/try.js` отмечают вопросы о предыдущем/текущем окладе или справке 2-НДФЛ до оффера (`warning`, вес `0.14`) и предлагают перевести разговор на бюджет роли.

## 3. Подтверждения навыков и агентная таксономия

- **Локальный импорт подтверждений (`hh-agent import-credentials`):** [`credentials_import.py`](../src/hh_agent/infrastructure/credentials_import.py) нормализует псевдонимы (`gosuslugi_etk`, `hh_certified`, `gosuslugi_skill`, `github`) на канонический `VerificationLevel` без дублей enum, проверяет подписи W3C VC 2.0 `eddsa-jcs-2022` по `TrustedIssuerRegistry`, честно помечает локальные JSON/CSV выгрузки (`cryptographically_verified=false`) и fail-closed отклоняет `self_declared`, ссылки и файлы `> 8 МиБ`.
- **Агентная таксономия и opt-in веса (`career-gap --demand-weights`):** в `skill_graph.py` и `site/try.js` добавлены навыки `mcp`, `a2a`, `rag`, `llm-agents` и `orchestration` (с RU/EN алиасами `Model Context Protocol`, `Agent-to-Agent`, `LangGraph`, `CrewAI`, `ИИ-агенты`). Снимок ESCO-RU (`101/101` токенов, закреплённый SHA-256) не затронут. Веса `AGENTIC_SKILL_DEMAND_WEIGHTS` включаются только явно и помечаются как эвристика, а не статистика рынка.

```bash
hh-agent import-credentials --input creds.json --preview
hh-agent career-gap --demand-weights
```

## 4. Отраслевой арбитраж, лог контроля Art. 14 и происхождение модели (243-ФЗ)

- **Отраслевой арбитраж выборки (`compute_sector_arbitrage`):** [`market_intelligence.py`](../src/hh_agent/application/market_intelligence.py) группирует переданные вакансии по 8 отраслям (`fintech`, `hrtech`, `healthtech`, `ecommerce`, `ai_ml_platform`, `telecom_cloud`, `industrial_erp`, `general_it`), применяет порог `min_cell` (k-анонимность) и рассчитывает разницу медиан net RUB только внутри входной выборки (`data_origin: "input_batch_only"`). В `career_os.py` также исправлены ключи квартилей (`p25_net_rub`, `median_net_rub`, `p75_net_rub`) и добавлен проброс `as_of=ref`.
- **Журнал человеческого контроля (`export-oversight-log`):** `build_human_oversight_log()` в [`attestation_export.py`](../src/hh_agent/interfaces/attestation_export.py) собирает обезличенную выборку из `state_events` (одобрения, отзывы, паузы, ручные подтверждения отправки) с жёстким allowlist ключей метаданных (`_OVERSIGHT_SAFE_META_KEYS`), вычисляет `log_sha256` и прикладывает `merkle_root_sha256`. Это структурный ориентир для EU AI Act Art. 14, а не юридическая сертификация.
- **Происхождение модели (`classify_model_provenance`):** [`llm_providers.py`](../src/hh_agent/infrastructure/llm_providers.py) классифицирует провайдера (`local_heuristic`, `local_loopback`, `ru_cloud_allowlisted`, `external_cloud`) без раскрытия ключей, пути и query-параметров URL; сводка включается в `OpenAICompatibleLLMProvider.usage_summary()["model_provenance"]` как информационный ориентир прозрачности (243-ФЗ).

```bash
hh-agent export-oversight-log --db outputs/demo.db --out outputs/oversight-log.json
```

## 5. Веб-панель, граничные мутации и артефакты GitHub Pages

В Web Control Center доступны эндпоинты `GET /api/readiness-2027` (МРОТ, статус пивота API `hh.ru`, происхождение модели 243-ФЗ, отраслевой арбитраж выборки, сводка Art. 14 и пробелы скрининга без ПДн), `GET /api/export/oversight-log` (выгрузка обезличенного журнала с `log_sha256` и `merkle_root_sha256`) и `POST /api/ingest/career-feed` (импорт локальных `.json`/`.csv`/`.html`/`.htm` с лимитом `4 МиБ`, проверкой NUL-байтов, CSRF/CSP и строгим двухшаговым HITL). Оркестратор [`scripts/auto_cycle.py`](../scripts/auto_cycle.py) включает обезличенную сводку `readiness_2027` в каждый прогон (с мягким `available: false` при обращении к старым версиям сервера).

Скрипт [`scripts/check_mutations.py`](../scripts/check_mutations.py) проверяет **`47/47`** изолированных мутаций (включая allowlist метаданных `build_human_oversight_log`, порог `min_cell` в `compute_sector_arbitrage`, защиту hex-ID в `pii.py`, одиночную рублёвую сумму, `_detect_work_format` и агентные навыки с NegEx в `TelegramVacancyParser` и `parse_hh_jobposting_html`, `application/ld+json; charset=...`, разбиение договора `ContractCompanion`, лимит фида `VacancyInbox`, запрет одиночных суррогатов в быстром RFC 8785 JCS, лимит/NUL-фильтр загрузки фида `ingest_career_feed_upload`, редакцию ПДн в `ConsoleNotifier`, нормализацию `salary.amount` в `vacancy_from_dict`, исключение `WITHDRAWN` из `submitted_count` в `FunnelDiagnosticsEngine`, три инварианта `monetization.py`, суффиксный NegEx и границу положительного списка в `nlp_guard.py`). Дополнительно MCP `verify_with_notary` принимает опциональный массив `drafts` для fail-closed проверки черновиков писем и ссылок на факты (`OFF == ON`). На GitHub Pages публикуются обезличенные артефакты `demo/readiness-2027.json` (с `activeMrot2027`) и `demo/oversight-log.json`, а раздел реалий 2027 года синхронизирован между русской и английской версиями витрины.

### Как читать проверку зарплаты

Автоматическая проверка сравнивает месячную сумму до вычета налогов с [федеральным МРОТ](https://www.consultant.ru/legalnews/33392/) за полный месяц при выполнении нормы труда. С 1 января 2027 года он составляет 28 935 ₽ (357-ФЗ). Для работодателей, на которых распространяется региональное соглашение по ст. 133.1 ТК РФ, ориентиры на 2027 год составляют [43 107 ₽ в Москве](https://www.mos.ru/upload/documents/docs/2521/d_3315574811-aznr2.pdf#page=2) и [33 550 ₽ в Санкт-Петербурге](https://www.kontur-extern.ru/info/normativ/document/178/50705-regionalnoe-soglashenie-o-minimalnoy-zarabotnoy-plate-v-sankt-peterburge-na-2027-god). Применимость соглашения, районные коэффициенты, надбавки и неполная ставка требуют отдельной проверки.
