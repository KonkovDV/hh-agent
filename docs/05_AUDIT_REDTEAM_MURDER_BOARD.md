---
title: "05. Аудит, Триаж, Red Team и Murder Board"
doc_id: "05"
status: active
version: "1.21.1"
last_updated: "2027-01-02"
---

[← Карта документов](README.md) · [README](../README.md) · [← 04](04_MVP_ROADMAP_2027_2028.md) · [06 →](06_OSINT_SOTA_2027_MASTERPLAN.md)

# 05. Аудит, Триаж, Red Team и Murder Board

> **Исторический срез разделов 1–4 (`v0.3.0`, 2026-12-26).** Актуальные инварианты на `v1.21.1` описаны в разделах 5–10; property-тест изоляции нотариуса `OFF == ON` (`tests/test_security_audit_hardening_v130.py`, `tests/test_architecture_boundaries.py`), исчерпывающий BFS 16-состоятельного FSM (`tests/test_fsm_model_check.py`) и `52/52` граничных мутаций поддерживаются в [`CLAIMS_REGISTRY.md`](../CLAIMS_REGISTRY.md) (`C-01`–`C-246`) и [`docs/release.md`](release.md).

> Проведено по результатам аудита архитектуры `hh-agent`, а также лучших практик открытых репозиториев (`KonkovDV/fsp-talent`, `KonkovDV/Provero`, `KonkovDV/Mandat`, `KonkovDV/RailBreak`, `KonkovDV/SynAPS`) и открытых ATS/job-search решений (`diktator06-fsp-scout`, `Digital-platform-aggregator-of-IT-vacancies-FSP-`, `hh-but-it-works`, `andercat2-fsp-career`, `invite-match`).

---

## 1. Исполнительное резюме триажа (P0 / P1 / P2)

| ID | Уровень | Роль | Найденный дефект / риск | Внесённое исправление в `v0.3.0` | Доказательство (файл / тест) |
|---|---|---|---|---|---|
| **SEC-01** | **P0** | Безопасник | Path Traversal в `HITLAssistedSubmitter`: `vacancy_id` / `resume_id` подставлялись в путь файла напрямую (`../../evil`). | `safe_slug()` + `safe_artifact_path()` с проверкой `is_relative_to`. | [prompt_guard.py](../src/hh_agent/safety/prompt_guard.py), [submitter_hitl.py](../src/hh_agent/infrastructure/submitter_hitl.py), `test_red_team.py` |
| **SEC-02** | **P0** | Безопасник / Юрист | Отсутствие SSRF-защиты и ограничения юрисдикции LLM (`OpenAICompatibleLLMProvider` принимал любой URL, включая `http://169.254.169.254` и зарубежные API — риск **152-ФЗ ст. 12**). | DNS-rebinding-safe `ensure_safe_url()` + allowlist 5 хостов РФ-облаков (`GigaChat`, `YandexGPT`, `Cloud.ru`, `MWS GPT`) + явный `allow_private_llm_url` для локальной Ollama. | [url_guard.py](../src/hh_agent/safety/url_guard.py), [llm_providers.py](../src/hh_agent/infrastructure/llm_providers.py), `test_red_team.py` |
| **SEC-03** | **P0** | Безопасник / ML | OWASP LLM01 Indirect Prompt Injection в `description` вакансии + отсутствие проверки `quote_names_skill` (модель могла привязать `"Kubernetes"` к цитате `"опыт"`). | `detect_prompt_injection()` + независимый `PalermoVetoGate` + `quote_names_criterion()` в `MirrorHHJudge`. | [prompt_guard.py](../src/hh_agent/safety/prompt_guard.py), [veto_gate.py](../src/hh_agent/safety/veto_gate.py), [nlp_guard.py](../src/hh_agent/application/nlp_guard.py), `test_red_team.py` |
| **SEC-04** | **P1** | Безопасник | Потенциальный ReDoS в пользовательских `exclude_regexes` / `include_regexes` (напр., `(a+)+$`). | `validate_safe_regex()` с лимитом длины и детектором вложенных квантификаторов. | [prompt_guard.py](../src/hh_agent/safety/prompt_guard.py), [filters.py](../src/hh_agent/application/filters.py), [loaders.py](../src/hh_agent/infrastructure/loaders.py) |
| **SEC-05** | **P1** | Безопасник | Журнал `state_events` не защищён от тихой подмены/удаления записей. | SHA-256 hash-chain (`prev_hash` + `event_hash`, `GENESIS`), `verify_audit_chain()`, CLI `verify-audit` (паттерн `KonkovDV/Provero`). | [storage_sqlite.py](../src/hh_agent/infrastructure/storage_sqlite.py), `test_red_team.py` |
| **SEC-06** | **P1** | Безопасник | Потенциальная OWASP CSV Formula Injection при экспорте воронки в Excel/LibreOffice. | `csv_safe_cell()` / `csv_safe_row()` (из `KonkovDV/fsp-talent/services/csv_safe.py`) + CLI `export-csv`. | [prompt_guard.py](../src/hh_agent/safety/prompt_guard.py), [storage_sqlite.py](../src/hh_agent/infrastructure/storage_sqlite.py) |
| **LAW-01** | **P1** | Юрист / Правовед | Плоский расчёт НДФЛ `gross * 0.87` устарел с 2025 года (**НК РФ ст. 224**). | Точная 5-ступенчатая прогрессивная шкала 13/15/18/20/22% (`net_monthly`, `gross_for_net`) в [salary_tax.py](../src/hh_agent/domain/salary_tax.py) (из `KonkovDV/fsp-talent`). | [salary_tax.py](../src/hh_agent/domain/salary_tax.py), [models.py](../src/hh_agent/domain/models.py) |
| **LAW-02** | **P1** | Юрист | Бессрочное хранение `raw_json` описаний вакансий (риск **ГК РФ ст. 1334** и **152-ФЗ ст. 5 ч. 7**). | `purge_expired_data(retention_days=14)` + CLI `purge` (не ломает хэш-цепочку `state_events`). | [storage_sqlite.py](../src/hh_agent/infrastructure/storage_sqlite.py) |
| **ML-01** | **P1** | ML-инженер | Отсутствие детекции отрицаний (`"не используем PHP"`, `"без Java"`) и кириллических омоглифов (`"Рython"`, `"С++"`). | NegEx RU/EN (`Chapman et al., 2001`) + 1:1 lookalike folding (из `KonkovDV/fsp-talent/services/skills.py`). | [nlp_guard.py](../src/hh_agent/application/nlp_guard.py), [scoring.py](../src/hh_agent/application/scoring.py), [llm_providers.py](../src/hh_agent/infrastructure/llm_providers.py) |
| **ML-02** | **P1** | ML-инженер | Нет аддитивной объяснимости `Tier 1`, нет `nDCG@K` и статзначимости в `SandboxEvaluator`. | `contributions` с инвариантом `sum == score`; `nDCG@K`, 95% Bootstrap CI, Paired Sign-Flip Permutation p-value (`CIKM 2007`, из `KonkovDV/fsp-talent/docs/PREREG_MATCHING_2026-10.md`). | [scoring.py](../src/hh_agent/application/scoring.py), [sandbox_eval.py](../src/hh_agent/application/sandbox_eval.py) |
| **HR-01** | **P1** | HR | Сплошной абзац в письме, отсутствие штрафа за несоответствие грейда (`Principal` при 4.5 г.) и нет детекции «вакансий-призраков». | 3-абзацный буллитный формат письма, `seniority_mismatch_penalty`, `detect_ghost_job_signals`, `verification_lift` (ADR 0003). | [llm_providers.py](../src/hh_agent/infrastructure/llm_providers.py), [nlp_guard.py](../src/hh_agent/application/nlp_guard.py), [mirror_judge.py](../src/hh_agent/application/mirror_judge.py) |
| **DEV-01** | **P2** | Разработчик | `WorkWindow` зависел от системной TZ хоста; `MCPToolRegistry` не умел JSON-RPC 2.0 stdio; не было `NotChecked`. | `timezone_offset_hours=3` (МСК); `serve_stdio()` + CLI `mcp-serve`; секция `not_checked` в `JudgeReport` и карточках. | [pipeline.py](../src/hh_agent/application/pipeline.py), [mcp_server.py](../src/hh_agent/interfaces/mcp_server.py), [submitter_hitl.py](../src/hh_agent/infrastructure/submitter_hitl.py) |

---

## 2. Правовой и регуляторный анализ (Юрист + Правовед)

| Норма / источник | Риск для систем автооткликов | Статус защиты в `hh-agent v0.3.0` |
|---|---|---|
| **152-ФЗ (ПДн), ст. 5, 9, 12, 16, 21** | Трансграничная передача ФИО/контактов в зарубежные LLM (ст. 12); избыточное хранение (ст. 5 ч. 7); отсутствие контроля человека при автоматизированных решениях (ст. 16). | `PIIRedactor` (расширен intl-телефонами, profile URLs, `"меня зовут ..."` + честный дисклеймер о квазиидентификаторах); `ru_cloud_only=True` по умолчанию; `purge_expired_data()`; обязательный HITL (`AWAITING_APPROVAL`). |
| **242-ФЗ (локализация баз ПДн РФ)** | Хранение и обработка баз ПДн граждан РФ за рубежом. | Локальный SQLite WAL по умолчанию; allowlist исключительно российских облаков + локальная Ollama. |
| **КоАП РФ ст. 13.11** | Оборотные/крупные штрафы за незаконную обработку или утечку ПДн. | Секреты и тексты писем не логируются (`logging_setup.py`), `PII_TOKEN_LEAK` блокируется в Check #5 линтера. |
| **ГК РФ ст. 1334** | Исключительное право изготовителя базы данных (защита каталога hh.ru от выкачивания). | Запрет несанкционированного скрапинга; шардирование только для документированного OAuth-доступа; автоочистка `raw_json` по TTL `data_retention_days`. |
| **УК РФ ст. 272** | Неправомерный доступ к компьютерной информации. | Работа через документированный интерфейс и локальный ввод; остановка на `403`/`captcha_required` → `PAUSED_HUMAN_ACTION`. |
| **НК РФ ст. 224 (ред. с 2025)** | Ошибочная оценка зарплатных вилок `gross -> net` при доходе > 2.4 млн руб./год. | Реализована полная 5-ступенчатая шкала 13/15/18/20/22% (`salary_tax.py`). |
| **ТК РФ ст. 3, 64, 66.1** | Недопустимость дискриминации и подлога трудовой книжки/ЭТК. | Дискриминационные признаки не входят в модель скоринга; Truth Grounding и `VerificationLevel` (`etk_verified`, `gosuslugi_skill`, `hh_test`). |
| **EU AI Act Annex III (бенчмарк 2027–2028)** | Системы найма относятся к категории *High-Risk AI* (требуются логируемость, HITL, объяснимость). | Аддитивные `contributions`, SHA-256 `state_events`, `NotChecked`, `PalermoVetoGate`, обязательный человек в контуре. |

---

## 3. Murder Board: самые жёсткие вопросы и честные ответы

1. **«А разве `OpenAICompatibleLLMProvider` не уязвим к prompt injection внутри `exact_claim`?»**
   - Частично закрыто: `PalermoVetoGate` сканирует `vacancy.title + description`, а `MirrorHHJudge` детерминированно проверяет (а) дословную подстроку в `EvidenceFact.exact_claim`, (б) `quote_names_criterion()` (OWASP LLM01/LLM05), (в) детерминированный расчёт скора в коде и `cutoff`-вето. Вектор через собственное резюме пользователя считается доверенным источником (сам кандидат).
2. **«Достаточно ли `PIIRedactor` для полной анонимизации по 152-ФЗ?»**
   - **Нет** (прямо зафиксировано в `ANONYMIZATION_DISCLAIMER` и `LIMITS.md`, как в `KonkovDV/fsp-talent`): сочетание редких навыков, дат и названия проекта может быть квазиидентификатором. Поэтому `ru_cloud_only=True` и локальная `Ollama` остаются базовым режимом.
3. **«Почему `purge_expired_data` не стирает `state_events`?»**
   - В `state_events` не пишутся ПДн, телефоны или тексты резюме — только ID, коды состояний, причины и временные метки. Хэш-цепочка остаётся неизменной для юридической доказуемости соблюдения политик.
4. **«Можно ли считать `LocalHeuristicLLMProvider` заменой настоящей LLM для продакшена?»**
   - Нет: он предназначен для нулевой стоимости тестирования, детерминированного CI и безопасного fallback (ADR 0005). В Phase 1 подключается GigaChat / YandexGPT / Cloud.ru / MWS GPT или локальная Ollama.
5. **«Почему используется собственный `HH-User-Agent`?»**
   - Официальный API `api.hh.ru` требует честный идентификатор приложения (`HH-User-Agent`) в соответствии с документацией платформы.

---

## 4. Каталог SOTA-решений, заимствованных из репозиториев пользователя

| Репозиторий | Что взято | Куда интегрировано |
|---|---|---|
| `KonkovDV/fsp-talent` | NegEx RU/EN, 1:1 lookalike folding, `quote_names_skill` (OWASP LLM01/05), 5-ступенчатый НДФЛ (НК РФ ст. 224), ADR 0003 monotonic verification lift, ADR 0005 RU-cloud allowlist + rules fallback, `csv_safe`, `PREREG` (nDCG@K, 95% Bootstrap CI, sign-flip test), аддитивная объяснимость | `domain/salary_tax.py`, `application/nlp_guard.py`, `application/scoring.py`, `application/mirror_judge.py`, `application/sandbox_eval.py`, `safety/url_guard.py`, `safety/prompt_guard.py`, `infrastructure/llm_providers.py` |
| `KonkovDV/Provero` | Tamper-evident SHA-256 hash-chain журнал, паттерн `NotChecked`, структура `tests/test_red_team.py` | `infrastructure/storage_sqlite.py`, `domain/models.py`, `infrastructure/submitter_hitl.py`, `tests/test_red_team.py` |
| Паттерн Palermo Red-Team Veto Gate | Независимый Red-Team Veto Gate (`Palermo`) | `safety/veto_gate.py`, `application/pipeline.py` |
| `KonkovDV/Mandat` / `KonkovDV/RailBreak` | Инженерная честность: `SECURITY.md`, `LIMITS.md`, `CLAIMS_REGISTRY.md` | Корень репозитория |
| `diktator06-fsp-scout` / `Digital-platform-...` | DNS-rebinding-safe SSRF Guard (`url_guard.py` / `ai/guard.py`) | `safety/url_guard.py` |
| Паттерны safety-harness (`hh-apply-assistant` / `hh-ai-agent`) | Dual-guard `dry_run/approval/auto`, `UNCERTAIN` + `CircuitBreaker`, скользящие 24ч, `ChallengeCooldown`, инъектируемый `PacingController`, TTL `seen` 30д/7д, `manual_queue`, TOML + `deploy/` | `safety/*`, `application/pipeline.py`, `application/scheduler.py`, `infrastructure/storage_sqlite.py`, `deploy/` |
| `hh-but-it-works` | Offline LTR Training pattern (`train_ltr.py`) — заложено как Phase 2 опция поверх `SandboxEvaluator` | [04_MVP_ROADMAP_2027_2028.md](./04_MVP_ROADMAP_2027_2028.md) |

---

## 5. Статус актуализации на `v1.21.1` и процесс еженедельной «прожарки»

Пересчитано на `v1.21.1` (2027-01-02):

- **Закрыто кодом и автотестами (`C-01`–`C-246`):** изоляция нотариуса `OFF == ON`, RFC 8032 Ed25519 векторы + 100× кросс-проверка с `cryptography`, `PolicyEnvelopeMandate`, модель угроз Dolev-Yao ([`threat_model.md`](threat_model.md)), исчерпывающий BFS 16-состоятельного FSM (`tests/test_fsm_model_check.py`), `spotlight_untrusted_text()`, пре-регистрация + fail-closed пин holdout SHA-256 + TOST/power (`datasheets/holdout.md`, `model_cards/judge.md`), действующий МРОТ-2027 (`28 935 ₽` с `2027-01-01`), API-пивот `2027-02-08` + `scripts/check_api_pivot.py`, локальный импортёр подтверждений (`credentials_import.py`), агентная таксономия (`career-gap --demand-weights` и `TelegramVacancyParser` с NegEx), отраслевой арбитраж (`compute_sector_arbitrage`), `SALARY_HISTORY_QUESTION`, журнал контроля Art. 14 (`export-oversight-log` + `GET /api/export/oversight-log`), метаданные происхождения модели (`classify_model_provenance`), защита hex-ID в `pii.py`, одиночная рублёвая сумма и `_detect_work_format` в `TelegramVacancyParser`, линейные парсеры HTML/договора/маршрутов (анти-ReDoS), `site/try.js` `[а-яё]` и проверка потолка без премий/ДМС, `VacancyInbox` `.json`/`.csv` фиды, загрузка фидов и сводка готовности 2027 в Web UI (`POST /api/ingest/career-feed`, `GET /api/readiness-2027`), C-ускоренный RFC 8785 JCS + однопроходный `verify_audit_and_merkle()`, редакция ПДн в `ConsoleNotifier` и `agent-card`, нормализация `salary.amount` в `vacancy_from_dict`, проверка `drafts` в MCP `verify_with_notary`, исключение `WITHDRAWN` из `submitted_count`, Open-Core движок монетизации (`monetization.py`: автономные лицензии Ed25519/JCS, 7 каналов, white-label HTML-досье со строгим CSP), OSINT Product Radar ([глава 28](28_COMPETITOR_OSINT_PRODUCT_RADAR_AND_MONETIZATION_2027.md)), суффиксный NegEx + списки с общим отрицанием (`nlp_guard.py`, `requirements.py`, `site/try.js`), агентные навыки в `parse_hh_jobposting_html()`, контур экономии квоты ИИ-агентов (`scripts/agent_gate.py`, `scripts/log_distill.py`, `scripts/code_slice.py`, `scripts/gen_repo_map.py`, `scripts/check_skill_budget.py`, компактный MCP JSON), сквозной оркестратор `scripts/auto_cycle.py`, ESCO-RU LCA, FSRS-6, Post-Application Completeness, `28` read-only MCP-инструментов и **`52/52`** мутаций в `scripts/check_mutations.py`.
- **Еженедельная «прожарка» (процесс, а не разовый документ):** внешний рецензент `C1` (выполняющий слепую сверку κ в `hh-agent blind-eval`) одновременно проверяет актуальность формулировок против кода; прогон `scripts/check_mutations.py` и `scripts/lint_claims.py` запускается перед каждым PR.
- **Открытые действия владельца (не автоматизированы):** живой прогон `C1` двумя людьми и публикация Cohen's κ / Gwet's AC1 / α Криппендорфа; заявка карточки на Product Radar (`Open Source` + `Работа с персоналом`). (Подпись тегов SSH `id: 1474247` + `vars.REQUIRE_SIGNED_TAGS=true` активны, первый подписанный неизменяемый релиз `v1.21.1` подтверждён `2027-01-02`; Immutable Releases, `protect-main`, `protect-release-tags` и Dependabot — `2026-12-31`.)

---

## 6. Шестиблочный сводный триаж (9 ролей) и Red Team / Murder Board на `2027-01-01` (`v1.21.0`)

Сводка фактической проверки живого контура (Docker + Antigravity MCP + ChatGPT Codex CLI `gpt-6.3-astra`, 19/28 read-only MCP-инструментов, `0` ПДн и `0` внешних отправок):

| Роль | Что проверено / найдено на `2027-01-01` | Решение и доказательство |
|---|---|---|
| **Триаж / Red Team / Murder Board** | Живой прогон Codex CLI против `v1.20.0` честно поймал 4 реальных шва: потерю `MCP`/`RAG` в парсере, контрпример монотонности на `salary.amount`, отсутствие `drafts` в MCP `verify_with_notary` и учёт `WITHDRAWN` в `submitted_count`. | Все 4 шва закрыты (`C-231`–`C-234`); 19 открытых эвристических алертов CodeQL (`#22` закрыт) и отсутствие живого человеческого `C1` Cohen's κ зафиксированы честно без приукрашивания. |
| **HR-специалист** | `WITHDRAWN` (отозванные черновики) искажали `submitted_count` в диагностике воронки; аудит живого профиля выявил 11 замечаний (`MULTIPLE_OPEN_DIVERSE_ROLES`, `MISSING_DESIRED_SALARY`). | `WITHDRAWN` исключён из `FunnelDiagnosticsEngine._SUBMITTED_STATES` (`C-234`); рекрутер-аудит явно рекомендует одно открытое резюме и целевой оклад в каждом слоте. |
| **Юрист / Правовед** | С `2027-01-01` вступил в силу федеральный МРОТ-2027 (`28 935 ₽`); требуется прозрачность обработки ПДн (152-ФЗ), происхождения модели (243-ФЗ) и человеческого контроля (ориентир EU AI Act Art. 14). | `mrot_info_for_date` автоматически возвращает `28 935 ₽` (`year=2027`); `ConsoleNotifier` и `agent-card` маскируют ПДн; `model_provenance` честно помечает `external_cloud`; `GET /api/export/oversight-log` выгружает Zero-PII журнал с `log_sha256` (не юрсертификация). |
| **Безопасник / ИБ** | Контроль цепочки поставок, защита Web UI/MCP, изоляция нотариуса `OFF == ON` и проверка писем через MCP. | SLSA Provenance v1 + Immutable Releases + `protect-main`/`protect-release-tags`, HTTP `401`/CSRF/CSP, **`38/38`** граничных мутаций и проверка `drafts` в MCP `verify_with_notary` (`C-233`). |
| **Технарь** | Узкое место сборки `get_state()` при большом журнале `state_events` и рассинхрон схемы `salary.amount`. | C-ускоренный RFC 8785 JCS + однопроходный `verify_audit_and_merkle()` (`500,9 → 138,2 мс` на `2 000` карточках, `C-228`), поддержка `salary.amount` в `vacancy_from_dict` (`C-232`), `0` runtime-зависимостей. |
| **HH-спец** | Подготовка к пивоту API `hh.ru` `2027-02-08` (осталось 38 дней на `2027-01-01`), точность разбора агентных вакансий и компенсаций. | Оффлайн-каналы (`VacancyInbox` `.json`/`.csv`/`.html`, Web `POST /api/ingest/career-feed`, `try.html`), извлечение `mcp`/`rag`/`a2a`/`llm-agents`/`orchestration` с NegEx (`C-231`), отделение оклада (`280 000 ₽` net) от премии и ДМС. |

### 7. Дополнение по Open-Core монетизации (`v1.21.0`, `2027-01-01`)

Подробный OSINT GitHub-конкурентов, победителей Product Radar и разбор 5 рисков монетизации (churn подписок, запрет paywall на MIT-ядро, честность модельных симуляций, XSS/ПДн в white-label досье и защита офлайн-лицензий Ed25519/JCS) зафиксированы в [главе 28](28_COMPETITOR_OSINT_PRODUCT_RADAR_AND_MONETIZATION_2027.md) и покрыты граничными мутациями `#36`–`#38` (`38/38`).

---

## 8. Red Team, Триаж и Murder Board релиза `v1.21.1` (`2027-01-01`)

| ID | Уровень | Модуль | Найденный шов / риск | Закрытие и доказательство |
|---|---|---|---|---|
| **RT-01 / RT-07 / RT-10** | **P0** | `nlp_guard.py`, `requirements.py` | Утечка отрицаемых `key_skills` при префиксных отрицаниях («Без RAG и PHP», «Без опыта работы с Java»), вложенного алиаса («Без Agent Orchestration»), `isn't`/`aren't`, 3+ элементов списка и двоеточия перед отрицанием. | `_span_negated`, `_prefix_adj_negated_starts`, `extract_negated_tech_terms`, `_split_colon_negation` (`rsplit(":", 1)`), `_is_plural_after_marker` (`tests/test_negated_skill_lists.py`, мутации `#39`, `#41`). |
| **RT-02 / RT-08** | **P0** | `requirements.py` | Смешанная клауза с `_NOT_NEEDED` тихо теряла сброс `optional` при `Обязательно ... и не требуется ...` и установку `optional=True` при `Желательно: ... и не требуется ...`. | Раздельная обработка `marker` и `_REQUIRED.search(_NOT_NEEDED.sub(...))` внутри ветки `_NOT_NEEDED` (`test_prefix_negation_filters_conflicting_key_skills_and_preserves_mandatory_flags`). |
| **RT-03 / RT-09** | **P0** | `site/try.js`, `check_try.mjs` | Браузерный `extractSkills()` расходился с Python-ядром на `Next.js`/`Node.js`, скобках `()`, двоеточиях, союзных отрицаниях («Нужен Python и не требуется MCP и RAG», «без RAG и MCP») и многословных алиасах. | Линейное клаузальное разбиение с паритетом Python-ядра (`node scripts/check_try.mjs`). |
| **RT-04 / RT-05 / RT-11** | **P1** | `agent_gate.py`, `check_mutations.py`, `verify_dist.py` | Инъекция флагов через `--base-ref -...`, слепая зона новых каталогов без `-uall`, коллизия `.coverage` между worktree и гонка `python -m build` (`egg-info`) с параллельным `pytest`/`mypy`. | Валидация `base_ref` + `--`, `-uall`, изоляция `COVERAGE_FILE`, последовательный запуск `_run_dist_and_signing` после пула и запрет `.cache` в `verify_dist.py` (`test_mcp_compact_json_and_quota_efficiency_tooling`). |
| **RT-06** | **P1** | `check_skill_budget.py`, `lint_claims.py` | Проверка symlink только на конечном файле, ложные ссылки в fenced-блоках, узкий `_SECRET_RE`, отсутствие валидации `--tag` и неполный охват счётчика мутаций (`41/41`) и шапок версий. | Проверка всей цепочки symlink/junction, очистка fenced-блоков для `_LINK_RE`, расширенный `_SECRET_RE` (`ghp_`/`github_pat_`/`sk-`/`AIza`), отказ на `--tag -...` (`RT-15`), контроль 7 документов в `check_mutation_counts()` и 4 активных шапок в `check_doc_version_headers()`. |
| **RT-12 / RT-13 / RT-14** | **P0 / P1** | `site/try.js`, `nlp_guard.py`, `agent_gate.py` | В `try.js` подстрочные алиасы без границ (`директ` в `директор`, `py ` в `copy `), ложное отрицание в `без бюрократии и Python` и `без Model Context Protocol и RAG`; в `nlp_guard.py` утечка `Go` в `Без опыта работы с Java и Go`; в `agent_gate.py` обрезка `stdout` с начала (320 точек вместо `FAILED`) и переподписка CPU в `--tier pr`. | Предкомпилированные regex с границами слов и проверка известного навыка перед пропагацией `без X и Y` (`site/try.js`, `check_try.mjs`); `опыта(?:\s+работы)?` в `_NEG_TRIGGER_RE`; хвостовой `_trim_output()`, ограничение воркеров мутаций внутри `--tier pr/release` и маппинг монолитов в `select_fast_tests()`. |
| **RT-16 / RT-17 / RT-18 / RT-19** | **P0 / P1** | `site/try.js`, `agent_gate.py`, `check_mutations.py` | В `try.js` пропуск «Java не используется, нужен Python» / «Python не использовал, Docker знаю», утечка `MCP` в «без RAG и Model Context Protocol» и коллизия синонимов «Нужен CrewAI, без LangGraph»; octal-экранирование не-ASCII путей в `git status`/`diff`; пропуск мутаций в `--changed` при правке самого `scripts/check_mutations.py`. | Запяточный/префиксный сплит и `negRx` по алиасам в `site/try.js` (`tryEdgeMatrix` в `check_try.mjs`); `-c core.quotepath=false` в `agent_gate.py`/`check_mutations.py`; триггер полного прогона `--changed` при правке `scripts/check_mutations.py`. |
| **RT-20 / RT-21** | **P0** | `nlp_guard.py`, `site/try.js` | Утечка первого навыка при именном заголовке в единственном числе («Знание RAG и MCP не требуется», «Опыт с Java и Go не требуется», «Experience with Java and Go is not required»); в `try.js` ложное срабатывание `posLeadRe` на отрицаемый глагол внутри `не требуется`/`is not required` с утечкой левого навыка в «Java и Go не требуется» / «Docker and PHP is not required». | Разделение `_POSITIVE_PREFIX` и `_NOUN_HEAD_PREFIX` + разбор союзной границы при `comma == -1` в `nlp_guard.py`; проверка `posLeadRe.test(head)` вместо всей клаузы в `site/try.js` (`tests/test_negated_skill_lists.py`, `singularHeadAndNoLead` в `check_try.mjs`). |

## 9. Проверка исправлений RT-22–RT-35 от 02.01.2027

| ID | Приоритет | Изменение и способ проверки |
|---|---|---|
| RT-22 | P0 | Удалён мёртвый код. Ruff проверяет весь каталог scripts. Сборка использует локальный backend. |
| RT-23 | P0 | Формы «нужен», «нужна», «нужно» и «нужны» проверяются в Node. |
| RT-24 | P0 | Python и JS используют общий [корпус](../tests/negation_parity_cases.json). Скобки отделены от стажа. Правила области отрицания остаются эвристическими. |
| RT-25 | P0 | Сквозной тест импорта, express, сравнения и досье для пяти агентных навыков. Изменение ранжирования на dev отражено в [методике](evaluation.md). |
| RT-26 | P0 | Закрыт (`2027-01-02`, SSH Signing Key `id: 1474247`, первый подписанный релиз `v1.21.1`). [Шлюз выпуска](release.md) сверяет ключ и пробную подпись до тега. |
| RT-27 | P1 | Проверки Node, навыков, смены API и мутаций включены в CI, Release и Pages. |
| RT-28 | P1 | Ограничен шаблон ссылок, добавлены проверки путей, скрытых символов, секретов и инъекций. Контрольные суммы навыка включены в сборку. |
| RT-29 | P1 | Регрессии на ФИО, ссылки, телефоны, даты и идентификаторы с обратной подстановкой. |
| RT-30 | P1 | Тест с ошибкой SQL подтверждает откат очистки. [Границы хранения](operations.md) включают сообщения и уточнения. |
| RT-31 | P1 | Профили MCP ограничивают перечисление и вызов. Размер компактного списка full составил 22 583 байта, core — 7 274 байта. Это замер JSON, расход токенов зависит от клиента. |
| RT-32 | P1 | Проверки версий, мутаций, демоплана и границ архитектуры. Добавлены три изолированные мутации. |
| RT-33 | P1 | Обновлены описания факторов риска, форматов импорта, зарплат и ограничений синтетических оценок. |
| RT-34 | P2 | Поэтапное выделение компонентов CLI и Web с сохранением точек входа. Требуется отдельная проверка совместимости. |
| RT-35 | P2 | [Реестр CodeQL](codeql-triage.md) (снижено с 21 до 4 открытых предупреждений после PR #62 и фиксов `notifiers.py`), справка о соглашениях и опциональная подпись экспорта. C1 и пилот с консультантом остаются открытыми. |

## 10. Гиперглубокий аудит и оптимизация `AUD-01`–`AUD-14` от 02.01.2027

| ID | Уровень | Закрытие и проверка |
|---|---|---|
| AUD-01 / AUD-02 | P0 | `_run_check()` в `agent_gate.py` дистиллирует полный вывод до усечения и пропускает `ruff` при пустом `changed_py`; `log_distill.py` маскирует секреты в кавычках, `Basic`/PEM и телефоны без порчи `vac-89991234567`, счётчики ошибок считаются после `collapse_watch_frames()`. |
| AUD-03 | P0 | Все 12 прямых `self._conn.commit()` в `storage_sqlite.py` заменены на `_maybe_commit()`; обновление руки бандита и переход состояния в `web_dashboard.py` обёрнуты в единый `with repo.transaction():`. |
| AUD-04 | P0 | Закрыты 4 класса отказов (9 кейсов) в `nlp_guard.py`, `requirements.py` и `site/try.js` (вставные слова перед суффиксом, определения после `без`/`without`, обобщённый `inline`, `is_negated()` на списках); корпус паритета расширен до `86` кейсов + единый проход `_classify()`. |
| AUD-05 / AUD-06 | P1 | `PRAGMA user_version = 3` с пропуском DDL на прогретой БД, 8 новых индексов (включая covering index `state_events` и 2 FK-индекса), `busy_timeout=15000`, `journal_size_limit`, лёгкие `list_application_summaries()` / `get_vacancies_by_ids()` в `web/runtime.py`, ускоренный `verify_audit_and_merkle()` во всех клиентах и zero-copy `jcs_merkle.py`. |
| AUD-07 / AUD-08 / AUD-09 | P1 | Потокобезопасный `SessionStore` с TTL/LRU в `mcp_http.py`, TTL для `_oauth_states`, атомарная замена `mcp_registry` и Zero-Path-Leak в `upload_resume_file()`; валидация `base_ref` + `--` + префильтр в `code_slice.py`; верхние лимиты `.read(MAX)` в `mcp_bridge.py`, `llm_providers.py`, `hh_oauth.py`, `notifiers.py`. |
| AUD-10 | P1 | Ленивые `@cached_property` для 19 движков `MCPToolRegistry`, ленивая кривая + `_point_double()` + проективная верификация + 4-битные окна Ed25519 (`vc_eddsa_jcs.py`), `WeakKeyDictionary`-кэш профиля (`scoring.py`), пакетный `detect_reposts_batch()` (`ghost_jobs.py`) и предкомпилированный regex имён (`pii.py`). |
| AUD-11 | P1 | Переиспользуемый пул воркер-каталогов с `.pyc`-кэшем и `--targeted` в `check_mutations.py`, прямой импорт `_DashboardRuntime` из `web.runtime` и расширение мутаций до **`52/52`** (`#48`–`#52`). |
| AUD-12 | P1 | В `blind_eval.py` и `sandbox_eval.py` добавлены квадратичный `Gwet's AC2`, порядковая α Криппендорфа, `mandatory_violation_gwet_ac1`, статус `STRATIFIED_SAMPLING_REQUIRED`, точный перебор `2^n` sign-flip при `n <= 12`, `min_achievable_p_value`/`ci_low_sample_warning`, `required_n_exact_t` и проброс `tost_informative_judge_test` в `evidence-summary.json`. |
| AUD-13 / AUD-14 | P1 | `admin_user_id` в `autopilot.py`, `_NAME_STOP` и регистронезависимость в `CALLED_NAME_RE`, `.rglob("*.py")` с относительными импортами в `test_architecture_boundaries.py`; в `site/try.js` — `extractSkills`-фильтр в `buildGroundedDraft()`, `mrotNow.year >= 2027`, аналитическая инверсия НДФЛ (`try.js` и `salary_tax.py`), чанковый `stripHtmlLinear`, валидация `MCP-Protocol-Version` и компактный JSON в HTTP/bridge. |
