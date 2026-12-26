---
title: "15. SOTA-идеи из FSP Talent, GitHub-конкурентов и Product Radar (v1.2.0)"
doc_id: "15"
status: active
version: "1.2.0"
last_updated: "2026-12-26"
---

[← Карта документов](README.md) · [README](../README.md) · [← 14](14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md) · [16 →](16_EXTERNAL_SECURITY_AUDIT_HARDENING_V130.md)

# 15. SOTA-идеи из `FSP Talent`, GitHub-конкурентов и Product Radar (`v1.2.0`)

Документ фиксирует перенос проверенных, комплаентных инженерных решений из трёх источников:
1. **`KonkovDV/fsp-talent`** — внутренний репозиторий обратного найма с доказательными алгоритмами (`matching.py`, `career_gap.py`, `reputation.py`, `market.py`, `vacancy_flags.py`, `contact_scope.py`, `resumes.py`).
2. **GitHub 2025–2026 конкуренты** — `santifer/career-ops`, `srbhr/Resume-Matcher`, `annanannana/AI-Job-Search-Copilot`, `speedyapply/JobSpy`, `konard`, `hh-applicant-tool`, `s3rgeym/hh-auto-apply`, `YAMAKAYAMACO/hh-autoresponder`.
3. **Экосистема Product Radar** — «К Собесу!», `Workaem`, `Сопровод` / `PreApply`, `re-sume.ru`, `Resumero`, `Резюмеха`, `code-learn`, `HT Platform`, `Interview Boost AI`.

## 1. Сравнительная матрица: что взято и что отвергнуто

| Источник | Взято в `hh-agent v1.2.0` | Сознательно отвергнуто |
|---|---|---|
| **`KonkovDV/fsp-talent`** | Направленный граф навыков `SKILL_IMPLIES`, веса доверия по силе доказательства, `career_gap`, `neighbor_edge`, отзывчивость работодателя по нижней границе Уилсона (`z=1.64`, right-censoring `<7д`), квартили ЗП (`MIN_CELL=5`), `fork_span > 3.5×`, МРОТ 2026 (`27 093 ₽`, 429-ФЗ), `funnel_pulse`, `contact_scope`, `RELOCATION_CITY_CREDIT=0.70`, прозрачность `model_text` | Обязательный прокторинг, веб-камера, тяжёлый стек PostgreSQL/Redis/Celery (в `hh-agent` сохранён чистый Python 3.12+ stdlib + SQLite WAL) |
| **`santifer/career-ops`** | 6-мерная рубрика `1..5` (грейд **`A`–`F`**), пакетный разбор нескольких вакансий (`POST /api/ingest/batch`), фокус на «search, filter, choose» вместо слепого спама | Внешние зависимости Node/Go и неструктурированный парсинг чужих ATS без ограничений |
| **`srbhr/Resume-Matcher`** | Одноколоночный ATS-экспорт **LaTeX (`.tex`)** с полным экранированием спецсимволов, стандартный **JSON Resume v1** (`jsonresume.org`) и MCP-совместимость | Тяжёлый FastAPI + Next.js рантайм; фабрикация формулировок без привязки к `EvidenceFact` |
| **`annanannana/AI-Job-Search-Copilot`** | Жёсткий контракт «zero fake metrics» (закреплён в `ClaimVerifier` и `ZeroFabricationResumeAdapter`) | Ручной prompt-only формат без кода, тестов и криптографического журнала |
| **`s3rgeym/hh-auto-apply`, `YAMAKAYAMACO`** | Напоминание о сохранении очереди `has_test` | Захват browser cookies, рандомизация спам-шаблонов, автоответы на тесты, stealth-браузер |
| **Product Radar** (`Workaem`, `Сопровод`, `re-sume.ru`, `Резюмеха`, `code-learn`, `HT Platform`, `Interview Boost AI`) | Клиентская приватность (`model_text` + `contact_scope`), пакетная воронка, оценка `/10`, предварительная тренировка `mock_questions` (расширено с `v0.8.0`) | Подсказки в реальном времени на живом собеседовании (`Interview Boost AI`), фабрикация опыта |

## 2. Новые модули `v1.2.0` (чистый Python 3.12+ stdlib)

### 2.1. Направленный граф навыков (`src/hh_agent/application/skill_graph.py`)

- **Асимметрия `SKILL_IMPLIES`:** более конкретный инструмент закрывает базовый навык (`postgresql → sql: 0.85`, `fastapi → python: 0.60`, `kubernetes → docker: 0.70`, `typescript → javascript: 0.80`, `nextjs → react: 0.75`, `pytorch → ml: 0.80`), но обратное покрытие остаётся на уровне симметричной группы (`RELATED_CREDIT = 0.30`).
- **Сила доказательства (`SKILL_TRUST`):** `verified_badge = 1.00`, `fact_quoted = 0.80`, `self_declared = 0.55`.
- **`analyze_career_gap(profile, vacancies)`:** определяет **единственный недостающий навык**, который превращает максимум вакансий из «почти подходит (1 пробел)» в полностью покрытые. Знание `postgresql` уже закрывает `sql`, поэтому ложные советы «доучите SQL» исключаются.
- **`explain_neighbor_edge(higher_factors, lower_factors)`:** первый фактор в опубликованном порядке, за счёт которого позиция `#i` обходит `#(i+1)`.

### 2.2. Рыночная аналитика и 6-мерный `A–F` scorecard (`src/hh_agent/application/market_intelligence.py`)

- **`compute_employer_responsiveness(applications)`:** нижняя граница доверительного интервала Уилсона (`z = 1.64`) по доле откликов, открытых за 7 дней в 90-дневном окне. Неоткрытые отклики моложе 7 дней **исключаются (right-censoring)**. При `n < 5` честно возвращается `shown=False` (`"мало данных"`).
- **`compute_salary_quartiles(vacancies)`:** квартили `p25 / median / p75` в `net RUB` (прогрессивный НДФЛ), скрываются при `n < 5`. Отмечает `wide_fork_ids` (`to > from * 3.5`), `below_mrot_ids` (`< 27 093 ₽`, МРОТ 2026 по 429-ФЗ), `below_market_ids` (`to * 2 < median`) и `suspicious_ids` (`from > median * 3`).
- **`compute_funnel_pulse(records, days=30)`:** сравнение текущей личной воронки кандидата (`submitted`, `viewed`, `invited`, `rejected`, `view_rate`, `invite_rate`) с предыдущим окном той же длины.
- **`select_contact_scope(profile, channels)`:** выборочное раскрытие каналов связи (`email`, `telegram`, `phone`, `github`) под конкретный отклик (152-ФЗ ст. 5 ч. 5).
- **`score_vacancy_multidim` и `compare_offers`:** 6 измерений (`1.0–5.0`, итоговый грейд `A`..`F`):
  1. `directed_skills` (вес `0.30`)
  2. `compensation` (`0.20`, net RUB, штраф за wide fork и ниже МРОТ)
  3. `format_location` (`0.15`, `RELOCATION_CITY_CREDIT = 0.70`)
  4. `safety_health` (`0.15`, обратная к `VacancyRedFlagDetector.risk_score`)
  5. `hh_8_readers` (`0.12`, `HH8ReaderDigitalTwin.combined_survival_prob`)
  6. `effort_ev` (`0.08`, штраф за `has_test`, внешний `response_url`, возраст `>30д`)

### 2.3. Экспорт ATS и прозрачность `model_text` (`src/hh_agent/application/ats_templates.py`)

- **`export_adapted_resume_latex(pkg, profile, contact_channels=...)`** — чистый одноколоночный `.tex` с полным экранированием LaTeX (`\ & % $ # _ { } ~ ^`).
- **`export_adapted_resume_json_resume(pkg, profile, contact_channels=...)`** — стандартная схема `jsonresume.org` v1 с флагами `meta.truth_grounded` и `meta.ats_score_10`.
- **`preview_llm_payload(text, profile)`** — предпросмотр **точного** обезличенного текста `model_text`, который увидит внешняя LLM (включая замену точных контактов из профиля).

### 2.4. Расширение `VacancyRedFlagDetector` (`src/hh_agent/application/radar_tools.py`)

Добавлены 3 новые проверки:
- `PAYMENT_FROM_CANDIDATE` (`high`, вес `0.45`) — просьбы оплатить рассмотрение или перевести предоплату;
- `BELOW_MROT_2026` (`high`, вес `0.35`) — сумма в `RUR`/`RUB` ниже МРОТ 2026 (`27 093 ₽`, 429-ФЗ);
- `WIDE_SALARY_FORK` (`warning`, вес `0.14`) — вилка шире `3.5×`.

## 3. Новые интерфейсы (`v1.2.0`)

- **CLI:** `career-gap`, `market-pulse`, `compare-offers [--relocation-ready]`, `prompt-preview`, а также новые флаги `adapt-resume --out-tex --out-json-resume --contact-scope`.
- **MCP (24 read-only инструмента, `2025-11-25`):** добавлены `#22 analyze_career_gap`, `#23 get_market_pulse_and_quartiles`, `#24 compare_offers_and_scorecard` (все с `annotations.readOnlyHint=true`, Zero-PII, `structuredContent`).
- **Web Control Center (`http://127.0.0.1:8787/`):** добавлены `POST /api/career-gap`, `GET /api/market-pulse`, `POST /api/scorecard`, `POST /api/prompt-preview`, `POST /api/ingest/batch`, `GET /api/resume-tex/{id}`, `GET /api/resume-json/{id}` и соответствующие кнопки во вкладках `Mission & Queue`, `Kanban & Funnel`, `Multi-Source Ingest`, `Twin, ATS & Recourse` и `Profile, Import & System`.

## 4. Проверка

Оффлайн-тесты находятся в [`tests/test_fsp_talent_and_competitor_sota_v120.py`](../tests/test_fsp_talent_and_competitor_sota_v120.py), утверждения — в [`CLAIMS_REGISTRY.md`](../CLAIMS_REGISTRY.md) (`C-66`–`C-73`).

Связанные документы: [10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md](10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md), [14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md](14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md), [SECURITY.md](../SECURITY.md), [LIMITS.md](../LIMITS.md).
