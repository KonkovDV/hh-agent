# История изменений

## До следующего релиза

- **Психометрика `C1`, парный вывод, честная TOST-абстенция и гигиена CodeQL (`C-242`–`C-244`, `47/47` мутаций):**
  - В `blind_eval.py` добавлены коэффициенты Gwet's AC1 (`_gwet_ac1`) и интервальный α Криппендорфа (`_krippendorff_alpha_interval`), детерминированный шлюз готовности `C1` (`c1_gate_status`, диагностика `PREVALENCE_PARADOX_SUSPECTED`, `pilot_sample_adequacy`), а в `ProfessionPromotionDecision` — парный бутстрэп-интервал `delta_ndcg_ci95`, `sign_flip_p_value` и `c1_diagnostic_verdict` (`PROFILE_EXTRACTION_BOTTLENECK` vs `ELIGIBLE_FOR_EMPIRICAL_COMPARISON`).
  - В `sandbox_eval.py::TostEquivalenceResult` добавлены поля `informative_judge_test` и `interpretation_code`, явно отличающие вырожденное совпадение при `100%` отказе от пересортировки (`zero_variance_trivial_equivalence_check_abstention`) от содержательной проверки судьи (`docs/evaluation.md`, `model_cards/judge.md`).
  - В `notifiers.py::ConsoleNotifier._format_card` название организации пропущено через `redact_public_fields()` (снятие остаточных алертов CodeQL `#27`/`#32`); обновлён `docs/codeql-triage.md` (`21 → 6 → 4` открытых алертов); `scripts/check_mutations.py` расширен с `44/44` до **`47/47`** граничных мутаций.
  - В `main` после подписанного релиза `v1.21.1` также влиты декомпозиции монолитов `PR #61` (`web_dashboard.py` → `interfaces/web/`) и `PR #62` (`cli.py` → `interfaces/cli_cmd/`).
- **Контур экономии токенов и квоты при работе с кодом и логами (`C-245`–`C-246`):**
  - Добавлен детерминированный дистиллятор логов `scripts/log_distill.py` (автоопределение профилей `pytest`/`ci`/`build`/`docker`/`generic`, удаление ANSI/`\r`, схлопывание кадров `gh run watch`, библиотечных стеков и дубликатов, fail-closed редакция секретов и ПДн), встроенный в `scripts/agent_gate.py::format_compact_report()`.
  - Добавлен AST-инструмент точечного чтения `scripts/code_slice.py` (`--outline`, `--symbol --with-imports`, `--refs`, `--diff-symbols`), флаги `--ranges`/`--query` в `scripts/gen_repo_map.py`, аудит контекста `scripts/check_skill_budget.py --context-audit` (`MCP core` vs `full`: `−67,8%` байт) и [глава 29](docs/29_TOKEN_AND_QUOTA_OPTIMIZATION_PLAYBOOK.md).

## [1.21.1] — 2027-01-01

- При повторном импорте вакансий изменение условий приостанавливает старое одобрение. Карточка, история, очередь и событие обновляются в одной транзакции. Закрытие позиции сохраняет историю уже отправленных откликов.
- [Импорт из файла](docs/operations.md) учитывает тесты работодателя, внешние формы и явный формат работы. Панель обрабатывает выгрузки локально и при повторной загрузке продолжает оценку после первых 64 вакансий.
- В проверке срока хранения часы зафиксированы. Тест охватывает последний момент до истечения 14 дней, саму границу и повторную очистку.
- **Суффиксный NegEx, списки с общим отрицанием, агентные навыки в HTML, экономия квоты Codex/MCP и `41/41` мутаций (`C-239`–`C-241`):**
  - В `nlp_guard.py` объединены суффиксный `is_negated(text, start, end)` и разбор списков с общим отрицанием справа `negated_lists()` (`«MCP не требуется»`, `«PHP и Java не требуются»`, `«Нужны Python и Docker, RAG и MCP не требуются»`, `«Go is not required»`, `«Rust не используем»` с сохранением положительной левой части и «не обязательно»); `requirements.py` использует единые `PARSER_TECH_TERMS`/`PARSER_SYNONYM_MAP`/`skill_tokens` из `skill_graph.py` и `_split_items()`, а в `site/try.js` исправлен браузерный NegEx на кириллице (`scripts/check_try.mjs`).
  - `parse_hh_jobposting_html()` (`radar_tools.py`) извлекает агентные навыки 2027 года из сохранённых HTML-страниц; в `monetization.py` добавлен fallback `evidence` для красных флагов в white-label досье.
  - Внедрён stdlib-контур экономии квоты ИИ-агентов: компактный JSON `_compact_json()` в `mcp_server.py`, прогрессивное раскрытие `examples/skills/hh-agent/SKILL.md` + `references/cli-recipes.md` + `scripts/check_skill_budget.py`, AST-карта символов `scripts/gen_repo_map.py`, единый параллельный шлюз `scripts/agent_gate.py` (`--tier fast|pr|release --json`), компактный `AGENTS.md`, сверки `lint_claims.py::check_mutation_counts()` и `check_doc_version_headers()`, и параллельный `scripts/check_mutations.py` (`--workers auto`, `--changed`, `--count`, `--json`, **`41/41`** мутаций).

## [1.21.0] — 2027-01-01

- **Закрыты 4 находки живого прогона Codex CLI и синхронизированы реалии 2027 года (`C-231`–`C-234`):**
  - `TelegramVacancyParser` (`radar_tools.py`, `skill_graph.py`) извлекает агентные навыки 2027 года (`mcp`, `rag`, `a2a`, `llm-agents`, `orchestration`) с соблюдением NegEx и без изменения SHA-256 снимка ESCO-RU (`129` узлов).
  - `vacancy_from_dict()` (`loaders.py`) нормализует сокращённое поле `salary.amount`, устраняя контрпример монотонности в `audit_system_seams`.
  - MCP `verify_with_notary` (`mcp_server.py`) принимает опциональный массив `drafts` для fail-closed проверки писем и ссылок на факты (`OFF == ON`, полная обратная совместимость).
  - `FunnelDiagnosticsEngine` (`precision_strategy.py`) исключает `WITHDRAWN` из `submitted_count`.
  - Обновлены `README.md`, `README.en.md`, `SECURITY.md`, `LIMITS.md`, `docs/05_*` (добавлен 9-ролевой триаж на `2027-01-01`), `docs/27_*`, `docs/release.md`, `site/copy.json` и `scripts/build_site.py` (`activeMrot2027`); `scripts/check_mutations.py` расширен с `32/32` до **`35/35`** мутаций.
- **Open-Core монетизация, автономные лицензии Ed25519 и OSINT Product Radar 2027 (`C-235`–`C-238`):**
  - Добавлен чистый stdlib-модуль `src/hh_agent/application/monetization.py`: автономные лицензии RFC 8032 Ed25519/JCS (`issue_commercial_entitlement`, `verify_commercial_entitlement`, fail-closed в `OSS_FREE` без сети с неизменяемым `ossCoreAlwaysFree=True`), каталог 7 каналов и детерминированный симулятор юнит-экономики/ROI консультанта (`model_simulation_not_actual_revenue`), а также печатное white-label HTML-досье консультанта со строгим CSP `default-src 'none'`.
  - Добавлены CLI-команды `hh-agent monetization-plan`, `hh-agent verify-entitlement`, `hh-agent consultant-dossier`, эндпоинты Web Control Center `GET /api/monetization/overview` и `GET /api/consultant-dossier/{vacancy_id}` и карточка в `#panel-profile` (число MCP-инструментов остаётся `28`).
  - Добавлено исследование `docs/28_COMPETITOR_OSINT_PRODUCT_RADAR_AND_MONETIZATION_2027.md`, обновлены `docs/market.md`, `docs/sources.csv` (`92–100`), `demo/monetization-plan.json` на GitHub Pages; `scripts/check_mutations.py` расширен до **`38/38`** граничных мутаций.

## [1.20.0] — 2026-12-31

- **Ускорение RFC 8785 JCS и однопроходная проверка Merkle (`jcs_merkle.py`, `storage_sqlite.py`, `web_dashboard.py`, `C-228`):** `_encode_jcs_string` переведён на C-реализацию `json.encoder.encode_basestring` с проверкой одиночных суррогатов, целые числа `|n| <= 2**53 - 1` сериализуются через `str(value)`, ASCII-ключи сортируются без кодирования UTF-16 (с сохранением `_utf16_key` для non-BMP). Добавлен однопроходный метод `SQLiteStateRepository.verify_audit_and_merkle()`, заменивший двойное чтение `state_events` в `get_state()`: на учебном замере (`2 000` карточек, `10 000` событий) медиана `Сборка данных панели` снизилась с `500,9` до **`138,2 мс`**.
- **Web Control Center: готовность 2027, журнал Art. 14 и загрузка фидов (`web_dashboard.py`, `C-229`):** добавлены `GET /api/readiness-2027` (МРОТ, пивот API `hh.ru` `2027-02-08`, происхождение модели 243-ФЗ, отраслевой арбитраж выборки, сводка Art. 14 и пробелы скрининга), `GET /api/export/oversight-log` (экспорт обезличенного журнала с `log_sha256` и `merkle_root_sha256`) и `POST /api/ingest/career-feed` (прямая загрузка `.json`/`.csv`/`.html`/`.htm` с лимитом `4 МиБ`, запретом NUL-байтов, строгим CSRF/CSP и сохранением двухшагового HITL).
- **Гигиена логов 152-ФЗ, телеметрия цикла и `32/32` мутаций (`notifiers.py`, `cli.py`, `scripts/auto_cycle.py`, `scripts/check_mutations.py`, `C-230`):** `ConsoleNotifier._format_card` маскирует ПДн в заголовке и имени компании через `PIIRedactor`, `hh-agent agent-card` пропускает ответ через `redact_public_fields()`, `scripts/auto_cycle.py` добавляет Zero-PII секцию `readiness_2027` (с мягким fallback для старых серверов), а `scripts/check_mutations.py` расширен с `29/29` до **`32/32`** граничных мутаций.

## [1.19.0] — 2026-12-31

- `VacancyInbox` автоматически принимает локальные карьерные фиды `.json` и `.csv` (наряду с `.html`/`.htm`/`.txt`/`.md`, `C-226`) с проверкой TOCTOU/ссылок/NUL, пропуском закрытых и устаревших записей и лимитом `_MAX_FEED_VACANCIES = 64`.
- Добавлен скрипт полного Zero-PII цикла `scripts/auto_cycle.py` (`--ensure-docker`, `--purge-expired`, `--restore-drill`, `C-227`) с проверкой цепочки Меркла, бэкапов, `ghost-jobs`, `manual_submission == true` (строгий HITL) и флагом `--client none` в `scripts/check_runtime.py`; `scripts/check_mutations.py` расширен с `28/28` до **`29/29`** мутаций.

## [1.18.3] — 2026-12-31

- Устранены 5 high-severity предупреждений CodeQL `py/polynomial-redos` (`#61`, `#82`, `#83`, `#84`, `#88`) и 3 смежных пути (`C-223`): разбор HTML JobPosting, очистка `strip_hh_html`, разбиение договора в `ContractCompanion` и маршруты `web_dashboard.py` переведены на линейные `HTMLParser` и строковые методы без backtracking.
- Исправлено определение `work_format` (`_detect_work_format`, `C-224`) в `TelegramVacancyParser` и `parse_hh_jobposting_html`: нормализация `ё → е` распознаёт «удалённо»/«удалённая работа»/«на удалёнке» как `remote` и исключает ложное срабатывание на «вакансия удалена»/«резюме удалено».
- В `site/try.js` исправлены кириллические регулярные выражения (`[а-яё]`), линейное извлечение JSON-LD/HTML и учёт премий/ДМС/годовых сумм при проверке потолка «до …» (`C-225`); `scripts/check_mutations.py` расширен с `25/25` до **`28/28`** граничных мутаций.

## [1.18.2] — 2026-12-31

- В `.dockerignore` явно разрешён файл `src/hh_agent/data/esco_ru_snapshot.csv`, а `deploy/Dockerfile` проверяет загрузку онтологии `EscoOntology.load_default()` на этапе сборки Docker-образа.

- При разборе постов Telegram оклад и надбавки рассматриваются отдельно. Для «оклад 210 000 руб., премия до 90 000 ₽» в карточку попадает оклад. Если указан только лимит ДМС или годовая ставка, [месячная зарплата остаётся пустой](docs/operations.md#проверка-зарплаты-в-тексте-вакансии).

- `blind-eval` маскирует контакты в свободном тексте анкет, проверяет исходные данные при сверке и оценке и объединяет версии резюме одного участника по `canonical_profile_id`. Для [нового формата разметки](docs/evaluation.md) нужно заново выгрузить анкеты. Добавлен учебный набор на две вакансии.

## [1.18.1] — 2026-12-31

- Исправлены находки живого прогона (`C-221`–`C-222`): в `PIIRedactor` (`pii.py`) границы `PHONE_RE`/`INTL_PHONE_RE` переведены на `_ID_CHAR`, что устраняет ложную маскировку hex-ID слотов в `hh-agent://profile/summary` и SHA-256; в `TelegramVacancyParser` (`radar_tools.py`) добавлен линейный ReDoS-безопасный разбор одиночной рублёвой суммы (`«300 000 руб. на руки»`, `«250к net»`); вывод CLI `career-os` дополнительно пропущен через `redact_public_fields()` (defense-in-depth); на витрине GitHub Pages (`site/index.html` / `site/copy.json`) захардкоженное `23/23` заменено на динамический плейсхолдер `{{mutations_count}}`, а `scripts/check_mutations.py` расширен до **`25/25`** граничных мутаций.

## [1.18.0] — 2026-12-31

- Добавлен пакет обновлений 2027-готовности, документации и витрины GitHub Pages (`PR #39`, `C-217`–`C-220`):
  - **Отраслевой арбитраж выборки и исправление квартилей (`market_intelligence.py`, `career_os.py`):** добавлены `classify_vacancy_sector()` и `compute_sector_arbitrage()` (`data_origin="input_batch_only"`, порог k-анонимности `min_cell`); в `career_os.py` исправлены ключи квартилей (`p25_net_rub`, `median_net_rub`, `p75_net_rub`) и проброшен `as_of=ref`.
  - **EU Pay Transparency и обезличенный журнал контроля Art. 14 (`radar_tools.py`, `site/try.js`, `attestation_export.py`, `storage_sqlite.py`, `cli.py`):** добавлен 9-й фактор `SALARY_HISTORY_QUESTION` (вопросы о прошлом/текущем окладе и 2-НДФЛ до оффера; в `try.js` исправлен кириллический regex `[а-яё]*`), публичный метод `SQLiteStateRepository.list_merkle_events()`, `build_human_oversight_log()` с жёстким allowlist метаданных `_OVERSIGHT_SAFE_META_KEYS` и CLI-команда `hh-agent export-oversight-log`.
  - **Происхождение модели (ориентир 243-ФЗ, `llm_providers.py`):** добавлены `classify_model_provenance()` и `OpenAICompatibleLLMProvider.usage_summary()["model_provenance"]` (`local_heuristic`, `local_loopback`, `ru_cloud_allowlisted`, `external_cloud`) без раскрытия ключей, пути и query-параметров URL.
  - **GitHub Pages, документация и мутации `23/23`:** добавлена [глава 27](docs/27_2027_REGULATORY_AND_MARKET_READINESS.md), расширен раздел `readiness-2027` (RU/EN), добавлены обезличенные артефакты `demo/readiness-2027.json` и `demo/oversight-log.json`, агентная таксономия в `site/try.js` (`mcp`, `a2a`, `rag`, `llm-agents`, `orchestration`), обновлён `site/assets/og-card.svg`, обновлены `LIMITS.md`, `SECURITY.md`, `ARCHITECTURE.md`, `docs/sources.csv` (`91` источник) и `scripts/check_mutations.py` (`21/21 → 23/23`).

## [1.17.0] — 2026-12-31

- Реализован пакет 2027-готовности (`C-213`–`C-216`): локальный импортёр подтверждений навыков (`src/hh_agent/infrastructure/credentials_import.py`, CLI `hh-agent import-credentials --preview/--confirm`) с нормализацией псевдонимов (`gosuslugi_etk`, `hh_certified`, `gosuslugi_skill`, `github`) на канонический `VerificationLevel` без дублей enum, криптографической проверкой W3C VC 2.0 `eddsa-jcs-2022` и fail-closed отказом на `self_declared`; оффлайн/opt-in `--live` скрипт диагностики пивота API `hh.ru` `2027-02-08` ([`scripts/check_api_pivot.py`](scripts/check_api_pivot.py)) и lint-правило `check_api_pivot_claims()` в `scripts/lint_claims.py`; агентная таксономия (`mcp`, `a2a`, `rag`, `llm-agents`, `orchestration`) с opt-in эвристическими весами `hh-agent career-gap --demand-weights` без изменения SHA-256 снимка ESCO-RU (`101/101`); расширение `scripts/check_mutations.py` до **`21/21`** граничных мутаций.

## [1.16.0] — 2026-12-31

- Закрыты аудит-находки целостности и регуляторные P0 (`C-210`–`C-212`): закреплён канонический LF SHA-256 (`059a4eae…e412`) и JCS SHA-256 (`b52eef44…b429`) holdout-набора в `.gitattributes`, `sandbox_eval.py::verify_holdout_bytes()`, CLI `eval-sandbox --holdout` и `scripts/lint_claims.py::check_holdout_sha_sync()`; добавлено календарное переключение МРОТ (`mrot_for_date`: `27 093 ₽` в 2026 / `28 935 ₽` с `2027-01-01`) во всех детекторах, квартилях, A2A, `calm_pace` и `site/try.js`; реализован API-пивот `hh.ru` `2027-02-08` (`hh_api_access_advisory()` в `doctor` и deprecation `sync-live`); устранены швы CSV `is_open=false`, `APPROVED → WITHDRAWN`, санитизации `.md`/URL в `career_page_import.py`, проброса intent-осей в `_load_blind_bundle()` и отрисовки `funnel_stage` в Web UI; расширен `scripts/check_mutations.py` до **`19/19`**, а на GitHub Pages добавлен вычисляемый артефакт `demo/holdout-eval.json` и счётчик мутаций.

- Реализован пакет улучшений по триажу Product Radar и конкурентного ландшафта (`C-205`–`C-209`): локальный импортёр публичных JSON/CSV фидов карьерных страниц без OAuth и скрапинга (`career_page_import.py`, `hh-agent import-career-feed`) с отчётом дедупликации и архивированием закрытых/устаревших ролей в `WITHDRAWN`, read-only отчёт неотвечаемых скрининг-вопросов (`build_screening_gap_report`, `hh-agent screening-gaps`), словарь стадий и причин `SKIP` на карточках Web UI (`describe_card_funnel_stage`), ортогональный intent-разрез `blind-eval` (`relocation_mode`, `salary_floor_mode`, `work_format_slice`), Zero-Secret манифесты плагинов `deploy/plugin-manifests/*.json`, еженедельный регламент аудита в `docs/05_*`, класс `Fail-Closed` и квартальный vendor bake-off в `docs/25_*`, датированная гипотеза OSWorld (`2027-06-30`) и строгая синхронизация всех активных счётчиков на `28` read-only MCP в `lint_claims.py`, `README`, `site/copy.json` и `site/index.html`.

- Добавлено академическое SOTA-ядро (`C-199`–`C-204`): парный TOST-тест эквивалентности и расчёт мощности выборки в `eval-sandbox --holdout` (`sandbox_eval.py`), [`datasheets/holdout.md`](datasheets/holdout.md), [`model_cards/judge.md`](model_cards/judge.md), закреплённый по SHA-256 оффлайн-снимок ESCO-RU (CC BY 4.0, 101/101 токенов `tech_taxonomy.json`) и метрика LCA (`skill_graph.py`), детерминированный планировщик FSRS-6 с Merkle-следом (`interview_prep.py`), исчерпывающий BFS 16-состоятельного FSM (`tests/test_fsm_model_check.py`), `spotlight_untrusted_text()` (`safety/prompt_guard.py`), модель угроз Dolev-Yao ([`docs/threat_model.md`](docs/threat_model.md)) и расширение `scripts/check_mutations.py` до **`17/17`**.

- Реализован контур **Post-Application Completeness** ([docs/26_POST_APPLICATION_COMPLETENESS.md](docs/26_POST_APPLICATION_COMPLETENESS.md), `C-189`–`C-198`): 5 stdlib-модулей (`story_bank.py`, `followup.py`, `reply_watch.py`, `ghost_jobs.py`, `offer_stage.py`), интеграция advisory-детектора `GHOST_JOB_RISK` в `Tier0Filter`, вкладка **«After Apply»** и 8 API-маршрутов в Web UI (строгий CSP, без `innerHTML`), команды CLI (`story-bank`, `followup`, `reply`, `ghost-jobs`, `offer`), расширение каталога read-only MCP с `24` до **`28`** инструментов (`adapt_interview_story`, `plan_followup_schedule`, `analyze_contract_clauses`, `compute_salary_gap`) и расширение `scripts/check_mutations.py` с `9/9` до **`15/15`** мутаций.

- Расширена защита supply-chain, резервных копий и мутационного тестирования (`C-186`–`C-188`): пошаговый чек-лист владельца в [docs/release.md](docs/release.md) и opt-in fail-closed проверка подписи тега в `.github/workflows/release.yml` (`vars.REQUIRE_SIGNED_TAGS=true`), опциональный `offhost_hook` + `offhost_status()` в `DailyBackups`, скрипт шифрования [`deploy/backup-offhost.sh`](deploy/backup-offhost.sh) (ключ вне тома, сеть выключена по умолчанию), изолированные учения [`scripts/restore_drill.py`](scripts/restore_drill.py) и расширение `scripts/check_mutations.py` с `5/5` до `9/9` (`daily_backups`, `backup`, `whole_net_rub`, `A2ASalaryProbeGuard`). В [docs/05_AUDIT_REDTEAM_MURDER_BOARD.md](docs/05_AUDIT_REDTEAM_MURDER_BOARD.md) добавлена отметка исторического снимка `v0.3.0`.

- Добавлен детерминированный селективный каскад (`TechTaxonomy`, `reorder_allowed`, `compute_batch_mixed_domain_flag` в [scoring.py](src/hh_agent/application/scoring.py) и [sandbox_eval.py](src/hh_agent/application/sandbox_eval.py), флаги `eval-sandbox --selective` и `--holdout`, `C-184`–`C-185`), пре-регистрация [docs/preregistration.md](docs/preregistration.md) (коммит `38e65959`) и независимый синтетический набор `data/fixtures/holdout_multidomain.json` (`n=48`, 8 доменов): на holdout `selective_cascade` (`0.8494 / 0.9445`, `100%` abstention) сохраняет уровень `filtered_tier1` и предотвращает обвал `tuned_cascade_judge` (`0.6351 / 0.6863`).

- Добавлен модуль [blind_eval.py](src/hh_agent/application/blind_eval.py) и команда `hh-agent blind-eval export|reconcile|evaluate` (`C-182`–`C-183`): валидация слепых наборов пар без двойного учёта версий профиля, экспорт обезличенных анкет без баллов программы, сверка двух независимых рецензентов с unweighted/quadratic-weighted Cohen's κ и арбитражем, однопроходная оценка стратегий с `tie_averaged_ndcg` (`null` при нулевом знаменателе) и строгое правило выбора порядка по профессиям (`C4`) с `reveal_receipt`.

## [1.15.0] — 2026-12-31

- Локальный Docker Compose хранит до семи проверенных копий профиля и базы в отдельном томе. `python scripts/check_runtime.py --require-backup` проверяет доступ к панели, мосты Codex и Antigravity и статус копии за текущие сутки UTC.
- Перед заменой ZIP выполняется пробное восстановление. Команда `verify-backup` позволяет повторить его без записи в рабочую базу. Изменение поведения `restore` требует новых путей к файлам. Существующая база и её WAL сохраняются.
- Рублёвые пороги отбора и согласия на передачу контактов проверяются до округления для показа. Локальный расчёт Нэша учитывает каждый рубль и требует обе границы вилки. Для передачи контактов через A2A нужна сумма в рублях. Приблизительного пересчёта валюты недостаточно.
- `python -I -S -B scripts/check_cycle.py` проверяет [путь от импорта до восстановления из копии](docs/operations.md#проверка-полного-цикла) на временной базе через веб-панель.
- `eval-sandbox --sweep-criteria` повторно использует один разбор каждой вакансии и сравнивает все точки изменения порядка. [Результаты на двух наборах](docs/evaluation.md) включают контроль с теми же фильтрами.
- В `connect-agents` можно выбрать одного клиента через `--client codex` или `--client antigravity`. [Проверка Codex](scripts/check_codex.py) сверяет регистрацию, запускает мост и разбирает учебную вакансию.
- Мост возвращает ошибку JSON-RPC с исходным идентификатором при пустом ответе прокси. Для HTTP 429 передаёт интервал повтора, для HTTP 401 повторяет запрос только при смене токена.
- В HTTPS-сборке для VPS Caddy ограничивает частоту запросов с одного адреса до 60 в минуту для `/mcp` и 120 для `/api`. Проверку двух клиентов и ответа HTTP 429 можно запустить через [scripts/check_edge.py](scripts/check_edge.py).
- Исправлена обработка отклонённых POST в панели и отдельном сервере MCP. После отказа сервер закрывает соединение, чтобы непрочитанное тело не мешало следующему запросу.
- `deploy-vps.sh` принимает домен аргументом или через `DOMAIN`, сохраняет действующий токен и ждёт готовности обоих контейнеров. Обновлена [инструкция для VPS](docs/operations.md#личный-247-https-сервер-vps--caddy).
- Синхронизированы версия `1.15.0` в 4 точках, реестр `CLAIMS_REGISTRY.md` (`C-175`, новые записи `C-177`–`C-181`), `README.md`, `README.en.md`, `ARCHITECTURE.md`, `docs/12_MCP_AGENT_INTEGRATION.md`, `docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md`, `docs/release.md`, `docs/roadmap.md`, витрина GitHub Pages (`localOnly` уточнение расчёта Нэша и подпись тега в футере), а тестовые проверки версии переведены на `hh_agent.__version__`.

## [1.14.0] — 2026-12-30

- **Синхронизация релиза с витриной GitHub Pages (P0-1):** `pages.yml` переведён на сборку и публикацию строго из релизного тега `v*` (PR в `main` проверяет сборку без деплоя); в `scripts/lint_claims.py` добавлена проверка `--evidence`/`--tag` (`evidence.version == tag` и `evidence.source_revision == sha(tag)`), версия синхронизирована в 4 точках на `1.14.0`.
- **Доказательная верификация Ed25519 и W3C VC 2.0 (P0-2):** добавлены `generate_ed25519_seed()` (`secrets.token_bytes(32)`), явное описание границ криптографии в `vc_eddsa_jcs.py` и `LIMITS.md` (локальная не constant-time подпись; cofactorless RFC 8032 §5.1.7 с проверкой `0 <= S < L` и отклонением `8 * A == O`), а также [`tests/test_ed25519_vc_proofs_v1140.py`](tests/test_ed25519_vc_proofs_v1140.py) с 4 официальными векторами RFC 8032 §7.1 (`TEST 1`, `2`, `3`, `SHA(abc)`), кросс-проверкой 100 случайных сообщений с `cryptography` (`dev`-extra, `dependencies = []` сохранён), `did:key` `0xed01`, порядком `SHA256(JCS(options)) || SHA256(JCS(doc))` и кодами ошибок `TrustedIssuerRegistry`.
- **Personal Career OS, облачные агенты и протокол A2A (вошли в релизный артефакт `v1.14.0`):** четыре жизненных режима (`career_os.py`), делегированные мандаты-конверты `PolicyEnvelopeMandate` (`mandate_outbox.py`), профили для `Claude Duet`, `OpenAI Dots`, `Meta Muse` и `xAI Grok Bot`, 4-фазное `Zero-PII` рукопожатие `a2a-hiring-handshake/2027-v1`, эскроу контактов, индекс сигнала Спенса и симметричный торг Нэша `ZOPA` с защитой `A2ASalaryProbeGuard` (`a2a_protocol.py`, `docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md`, витрина `demo/career-os.json`).
- **Честность про доменное смещение судьи (P1-1):** в `LIMITS.md`, `README.md` и `README.en.md` явно зафиксировано, что на мультидоменной выборке (`n=30`, 6 доменов) `tuned`-каскад уступает базовому `Tier1` (`0.584` против `0.861`, `promotion_approved=False`), а `--min-criteria-for-reorder 5` поднимает до `0.792` (`opt-in`, `default=0`; при значении `2` остаётся `0.584`).
- **Усиление CI-инвариантов, supply-chain и гигиены (P1-2, P1-3, P2):** расширен AST-запрет в `tests/test_architecture_boundaries.py` (`playwright`, `selenium`, `2captcha`, `twocaptcha`, `cloudscraper`, `undetected_chromedriver`, `subprocess`, `eval`, `exec`, `os.system`) и выделен `test_all_fixtures_are_fictitious()`; в `deploy/docker-compose.https.yml` образ `caddy:2.9-alpine` закреплён по `@sha256:`; в `deploy/Caddyfile` задан `request_body { max_size 16MB }` и инструкция по rate-limiting; в `docs/release.md` добавлен чек-лист владельца (Immutable Releases, Tag Protection Ruleset, `git tag -s`/`gitsign`); в `mcp_bridge.py` добавлен флаг `--prefer-env` для ротации токена.

- Добавлен контур [Personal Career OS, облачных агентов и протокола A2A](docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md): четыре жизненных режима карьеры (`career-os`) с индексом сигнала Спенса, проверка аттестаций **W3C VC 2.0 `eddsa-jcs-2022`** по **RFC 8032 Ed25519** с реестром доверенных эмитентов (`vc_eddsa_jcs.py`), делегированные мандаты-конверты `PolicyEnvelopeMandate`, четырёхфазное `Zero-PII` рукопожатие `a2a-handshake` с эскроу контактов, симметричным зарплатным торгом Нэша (`ZOPA`) и защитой `A2ASalaryProbeGuard`, профили для `Claude Duet`, `OpenAI Dots`, `Meta Muse` и `xAI Grok Bot` (`cloud-agent-config`, `C-166`–`C-170`), а также интерактивный раздел и артефакт `demo/career-os.json` на витрине GitHub Pages.
- Исправлены первый расчёт зарплаты и сброс суммы в браузере. Разбор HTML учитывает срок публикации, единицу оплаты и отметку о тестовом задании. При ошибке в датах нужен ручной просмотр объявления.

- Рабочая панель может разбирать сохранённые вакансии из [локальной папки](docs/operations.md#импорт-из-папки). Сценарии запуска Docker теперь используют выбранный в `.env` файл настроек.

- Подключение клиентов учитывает текущий каталог Antigravity и `CODEX_HOME`. Команда проверяет каталог инструментов и форматы файлов до записи. В Docker панель показывает команду для хоста.
- Исправлено описание `express --compact`. Сравнение размеров JSON приведено в [инструкции по MCP](docs/12_MCP_AGENT_INTEGRATION.md).

## [1.13.0] — 2026-12-29

- **Слияние нескольких резюме в Master Fact Ledger (`profile_merge.py`, `cli.py`, `web_dashboard.py`, задача `D2`):** добавлены `merge_candidate_profiles()`, CLI `hh-agent merge-resumes` (`--files ... --preview` / `--confirm REVISION`, `--include-current`) и Web `/api/profile/merge-preview` + `/api/profile/merge` — объединяют 2+ резюме без потери ролевых слотов, дедуплицируют факты с сохранением старшего `VerificationLevel`, явно показывают конфликты дат `DateConflict` и сохраняют атомарный снимок предыдущего профиля (`C-160`).
- **Zero-Fabrication CAR / STAR коуч формулировок и личной роли (`fact_coach.py`, `express.py`, `site/try.js`, задача `D3`):** добавлены `audit_fact_ledger_star_car()`, CLI `hh-agent coach-facts`, Web `POST /api/profile/coach-facts`, поле `fact_coach` в `analyze_vacancy_express()` и интерактивный разбор буллетов + склейка резюме без повторов на витрине GitHub Pages (`try.html`) — отделяют сильные CAR-достижения от размытого «участвовал/мы», пассивных обязанностей и голых процентов без базы строго без выдумывания цифр (`C-161`).
- **Круговая проверка читаемости `.docx` глазами ATS (`ats_templates.py`, задача `E2`):** добавлены `extract_docx_plain_text()`, `verify_ats_roundtrip()`, CLI `hh-agent verify-ats` и Web `GET /api/ats-verify/<id>?channels=...` — проверяют отсутствие таблиц и многоколоночности в `word/document.xml`, сохранность кириллицы и всех `exact_claim` в порядке чтения, отсутствие утечки скрытых контактов и строгий числовой whitelist (`C-162`).
- **Порог покрытия критериев в песочнице ранжирования (`sandbox_eval.py`, задача `C4`):** параметр `SandboxConfig.min_criteria_for_reorder` (`eval-sandbox --min-criteria-for-reorder`) защищает смешанные выборки от ложной пересортировки по единичному совпадению (`0.584 → 0.792` на мультидоменной выборке при сохранении `1.000` на основной, `C-163`); добавлена глава [`docs/24_SOTA_2026_FACT_LEDGER_MERGE_STAR_AND_ATS_ROUNDTRIP.md`](docs/24_SOTA_2026_FACT_LEDGER_MERGE_STAR_AND_ATS_ROUNDTRIP.md), обновлён UX GitHub Pages (`index.html`, `en.html`, `try.html`).
- **Инженерные практики экосистемы `github.com/topics/headhunter` 2026 (`radar_tools.py`, `salary_tax.py`, `express.py`, `examples/skills/hh-agent/SKILL.md`):** добавлены разбор HTML-страниц `hh.ru` через `schema.org/JobPosting` + `validThrough` (`parse_hh_jobposting_html`, CLI `check-vacancy-html`, Web и браузерный `try.js` — устойчивы к ложной шаблонной фразе «Вакансия в архиве», `C-164`), детектор спорных вилок «только потолок (`до X` без `от`)» (`CEILING_ONLY_SALARY_FORK`), оффлайн-пересчёт валют СНГ (`KZT`, `BYN`, `USD`, `EUR` → `RUB` gross/net с прогрессивным НДФЛ), компактный режим `hh-agent express --compact` (~75% экономии токенов для агентов) и переносимый `SKILL.md` (`C-165`).
- **Атомарная история профиля (`profile_history.py`, `PR #13`):** исправлено сохранение истории профиля — ошибка записи снимка больше не приводит к замене рабочего файла, откат проверяет содержимое выбранной версии по контрольной сумме, а снимки за одну секунду упорядочиваются с микросекундной точностью (`C-137`).
- **Единые проверки `Express` и очереди (`express.py`, `draft_review.py`, `PR #12`):** архив отсекается до оценки; при тесте, внешней форме, высоком риске, недостатке сведений или слабом совпадении письмо не формируется (`cover_letter.status`, `decision_reason`, `evidence`, `C-157`).
- **Укрепление жизненного цикла Автопилота (`autopilot.py`, `PR #11`):** повторное нажатие «Запустить автопилот» сохраняет расписание, разовый поиск не пересекается с фоновым, после ошибки OAuth или `UNCERTAIN` планировщик ждёт ручного перезапуска, а при остановке поздние результаты поиска отбрасываются (`C-151`).

## [1.12.0] — 2026-12-29

- **Однопроходный экспресс-анализ вакансии (`express.py`, `cli.py`, `web_dashboard.py`):** добавлен фасад `analyze_vacancy_express()`, команда `hh-agent express` (`--vacancy-id` / `--vacancy-file`), эндпоинт `POST /api/express` и карточка 1-кликового разбора во вкладке **«Старт и Автопилот»** (`#btn-express-run`), которые за один проход объединяют Tier 0/1, `MirrorHHJudge`, 3 папки ИИ hh.ru (`HH8ReaderDigitalTwin`), красные флаги, 3-корзинный `keyword_gap_diff`, ATS `/10` и Zero-Fabrication письмо без повторных прогонов судьи и слот-селектора (`C-157`).
- **Ускорение SQLite WAL и личный 24/7 HTTPS-сайт (`storage_sqlite.py`, `deploy/docker-compose.https.yml`, `deploy/Caddyfile`, `deploy/deploy-vps.sh`):** в `SQLiteStateRepository` включены `PRAGMA synchronous=NORMAL`, `temp_store=MEMORY` и `busy_timeout=5000` для снижения задержек записи и блокировок при совместной работе Web, MCP и Автопилота; добавлен 1-командный стек с Caddy (авто-TLS Let's Encrypt, HSTS, `--allowed-host`, обязательный Bearer `/mcp`, `C-158`).
- **Онлайн-приложение без установки на GitHub Pages (`site/try.html`, `site/try.js`, `scripts/build_site.py`, `scripts/verify_site.py`):** добавлена полностью клиентская страница экспресс-разбора (`< 15 КБ`, `connect-src 'none'`, без inline `<script>` и без `innerHTML`), рассчитывающая совпадение навыков и графа смежных технологий, прогноз 3 папок ИИ hh.ru, НДФЛ 13–22%, красные флаги и Anti-Slop прямо во вкладке браузера (`C-159`).
- **Архитектура упрощения и 3-уровневая лестница запуска (`docs/23_SIMPLIFICATION_LAUNCH_ARCHITECTURE_AND_OPTIMIZATION.md`):** зафиксированы три точки входа (5 секунд в браузере → 20 секунд локально → 2 минуты личный 24/7 HTTPS-сервер), версия синхронизирована в 4 точках на `1.12.0`, реестр расширен до `C-159`.

## [1.11.0] — 2026-12-29

- **Режим «из коробки» для пользователей без опыта (`web_dashboard.py`, `runtime_config.py`, `launch.py`, `start.ps1`):** добавлена вкладка **«Старт и Автопилот»** в Web Control Center (загрузка `.docx`/`.txt`/`.md`/`.json` файлом прямо в браузере через `POST /api/profile/upload-file`, управление OAuth 2.0, автопилотом и агентами без inline `<script>` и `innerHTML`), а `bootstrap_workspace()` при первом запуске автоматически генерирует локальный `HH_AGENT_MCP_TOKEN` (`C-152`, `C-153`).
- **Официальный OAuth 2.0 `hh.ru` и автообновление токена (`hh_oauth.py`, `hh_api_adapter.py`, `submitter_hitl.py`):** реализован `HHOAuthClient` (`hh.ru/oauth/authorize` → `api.hh.ru/token` с одноразовым CSRF `state`, сохранением `TokenStore` и автообновлением `refresh_token`), Web-эндпоинты `/api/hh/oauth/{status,start,callback}`, CLI `hh-oauth-status` / `hh-oauth-url` и документированный `POST /negotiations` в `OfficialApiSubmitter` (строго fail-closed по умолчанию и при `403`/CAPTCHA/`test_required`/сетевых обрывах, `C-149`, `C-150`).
- **Фоновый автономный цикл (`AutopilotController`, `autopilot.py`):** добавлены `POST /api/autopilot/{start,run-once,stop}`, `GET /api/autopilot/status` и CLI `hh-agent autopilot` с автообновлением OAuth-токена, соблюдением `WorkWindow`/лимитов и автоматической паузой с понятной подсказкой при ограничениях `api.hh.ru` (`C-151`).
- **Подключение Antigravity и OpenAI Codex CLI в 1 клик (`agent_connect.py`):** добавлены `connect_all_agents()`, CLI `hh-agent connect-agents`, флаг `start.bat -ConnectAgents` и кнопка в Web UI — автоматически обновляют `mcp_config.json` (Antigravity) и `~/.codex/config.toml` (Codex) без записи секрета в конфиги и проверяют живое рукопожатие `/mcp` (`24` инструмента, `C-152`).
- **Оркестрация Gemini 4 Agents (`Neon` / `Hydrogen` / `Carbon`) и экономия токенов (`llm_providers.py`, `docs/22_GEMINI4_MULTI_ROLE_ORCHESTRATION_AND_TOKEN_OPTIMIZATION.md`):** добавлены ролевой роутинг задач (`resolve_task_route`, `LLM_EXECUTOR_MODEL`/`LLM_PLANNER_MODEL`/`LLM_DEEP_MODEL`), защита от `HTTP 400` (`minimal -> low`, запрет `xhigh` для `carbon`, без `temperature` на Gemini 4, `response_format=json_object`), порядок промптов под Implicit Prefix Caching (`>= 4096` токенов), стоп после 2 подряд ошибок (`max_consecutive_failures=2`) и учёт стоимости `usage_summary()` (`C-154`–`C-156`); версия синхронизирована в 4 точках на `1.11.0`, реестр расширен до `C-156`.

## [1.10.0] — 2026-12-29

- **Зеркало 3 папок ИИ-помощника работодателя hh.ru (`EmployerAIAssistantAudit`):** в `HH8ReaderDigitalTwin` (CLI `hh-twin`, MCP `simulate_hh_8_readers`, Web `/api/analyze/twin`) добавлен предполётный прогноз категории (`«Подходит»` / `«Можно рассмотреть»` / `«Не сейчас»`), детектор «навыков-тегов без контекста в опыте» (`unbacked_skill_tags`), список триггеров авторазбора и рекомендательный флаг суточной свежести (`same_day_bump_recommended` / 4ч окно) по итогам публикаций `hh.ru` и Habr 2026 (`C-144`).
- **Типизированная таксономия `403 / negotiations` (`hhru/api/docs/errors.md`):** добавлен детерминированный разбор `classify_hh_api_error()` (`captcha_required`, `test_required`, `already_applied`, `resume_visibility_conflict`, `in_a_row_limit`, `limit_exceeded`, `invalid_vacancy`, `api_access_payment` и др.) с `retryable=False` и точными подсказками человеку внутри `OfficialHHApiClient` (`C-145`).
- **Детектор «ИИ-раздутых» автосгенерированных вакансий + доверие `employer.trusted` (Госуслуги 2026):** `detect_ai_inflated_vacancy()` помечает многодоменные автосгенерированные JD мягким advisory-флагом `AI_INFLATED_UNICORN_JD` (`VacancyRedFlagDetector`) и `ai_inflated_jd` (`EmployerOSINTEngine`), а поля `employer_trusted` / `employer_accredited_it` извлекаются из карточек API и дают ограниченный сигнал доверия (`C-146`).
- **Аудит галлюцинаций цитат LLM-судьи и усиленный анти-слоп 2026:** `JudgeReport.ungrounded_quotes_rejected` + `audit_judge_quote_grounding()` фиксируют отбракованные выдуманные цитаты внешних LLM (урок №1 `habr.com/ru/articles/1074382/`, `C-147`), а `AntiSlopLinter` расширен актуальными русскими ИИ-штампами писем 2026 года (`C-148`).
- **OSINT-документация и управление версией:** добавлена глава [`docs/21_HH_OSINT_2025_2026_PUBLICATIONS_AND_SOTA.md`](docs/21_HH_OSINT_2025_2026_PUBLICATIONS_AND_SOTA.md), пополнены `docs/sources.csv` (77 источников) и `CLAIMS_REGISTRY.md` (`C-01`–`C-148`), версия синхронизирована в 4 точках на `1.10.0`.

## [1.9.0] — 2026-12-29

- **Портативный WAL-safe бэкап и верифицированное восстановление (`backup.py`, практики Reactive Resume / JobOps):** добавлены `export_workspace_backup()` / `restore_workspace_backup()`, CLI `backup` / `restore` и Web `GET /api/workspace/backup` с онлайн-копированием SQLite Backup API, манифестом SHA-256, сверкой корня Меркла и защитой от Zip-Slip (`C-140`).
- **Синхронизированный пакет отклика (`E1`, практики `AienTech/dossier`):** `build_application_submission_bundle()`, CLI `export-bundle` и Web `GET /api/applications/{id}/bundle?channels=...` собирают в один ZIP-пакет `resume.docx`, `resume.html`, `resume.json`, `cover_letter.txt` и `bundle_manifest.json` с общими `review_revision`/`approval_revision`, SHA-256 и fail-closed отказом (`409`) при изменении профиля (`C-141`).
- **3-корзинный Keyword Gap Diff и `title_alignment` (практики `Resume-Matcher` / `OpenResume`):** `compute_keyword_gap_diff()` разделяет точные совпадения, переносимые навыки через граф `SKILL_IMPLIES` и реальные пробелы плюс совпадение заголовка роли; выводится в `adapt-resume` и Web `/api/ats-preview` (`C-142`).
- **Единая Go/No-Go проверка запуска `hh-agent readiness` и обновление Web UI:** добавлена Zero-PII самопроверка перед запуском (guard-флаги, аудит профиля, целостность SQLite/Merkle, нотариус `OFF == ON`), а в веб-панель добавлены кнопки скачивания `.docx`, `.zip`-бэкапа и выбор режима `calm_pace` (`C-143`); версия синхронизирована в 4 точках на `1.9.0`, реестр расширен до `C-143`.

## [1.8.0] — 2026-12-29

- **Одноколоночный экспорт `.docx` на чистом stdlib (`E2`):** `export_adapted_resume_docx()`, CLI `adapt-resume --out-docx` и Web `GET /api/resume-docx/<id>?channels=...` создают детерминированный OOXML-файл с поддержкой кириллицы, XML-экранированием и строгой фильтрацией выбранных контактов (`C-136`).
- **Версионные снимки и обратимый откат профиля (`D2`):** при замене профиля через `save_profile_json()` автоматически сохраняется снимок предыдущей версии (после успешного `os.replace`); добавлены CLI `profile-snapshots` / `rollback-profile` и Web API `GET /api/profile/snapshots` + `POST /api/profile/rollback` с проверкой `snapshot_id` от path traversal (`C-137`).
- **Режим «Спокойный темп» (`SearchRegime.CALM_PACE` / `calm_pace`):** пресет бережного поиска для соискателей без работы и под нагрузкой (до `5` вакансий и `<= 45` минут ревью в день, автоматический блок вакансий с `PAYMENT_FROM_CANDIDATE` и `BELOW_MROT_2026`) в CLI `plan-day`, Web и MCP `plan_daily_portfolio` (`C-138`).
- **Гибридное смешивание Tier 1 + судья в `eval-sandbox`:** добавлен валидируемый параметр `SandboxConfig.tier1_blend_weight` и этап `+ гибрид T1+судья 0.5` в `eval-sandbox --explain` (на основной выборке устраняет разброс равных баллов `0.950 → 1.000`, на мультидоменной поднимает `nDCG@5` с `0.584 → 0.792`, `C-135`).
- **Детерминированный security-fuzzing и фикс парсинга `Host`/`Origin`:** добавлен оффлайн fuzz-контур (`510+` входов) для парсеров, JCS/Merkle, MCP framing и HTTP/URL-гвардов (`C-139`); найден и закрыт fail-closed краш `ValueError` при некорректных IPv6-скобках в `is_host_allowed()`/`is_origin_allowed()` (`mcp_http.py`), расширен детектор `PAYMENT_FROM_CANDIDATE` на «оплатить обучение/стажировку/медосмотр/форму»; версия синхронизирована в 4 точках на `1.8.0`, реестр расширен до `C-139`.

## [1.7.0] — 2026-12-29

- Устранены замечания статического анализа безопасности (CodeQL и OpenSSF Scorecard): исключён полиномиальный ReDoS в разборе рублёвой зарплаты (`TelegramVacancyParser`), добавлена защита от HTTP Response Splitting (`sanitize_http_header()` + allowlist `MCP-Protocol-Version`) в обоих HTTP-серверах, сужены права верхнего уровня в `.github/workflows/codeql.yml` до `contents: read`, а `tests/conftest.py` изолирует оффлайн-тесты от локального `.env` разработчика.
- В `OpenAICompatibleLLMProvider` и `load_runtime_settings()` добавлена опциональная настройка `reasoning_effort` (`LLM_REASONING_EFFORT` / `[llm].reasoning_effort`) для OpenAI-совместимых и Gemini thinking-моделей с раздельными ключами `llm_cache`.
- Версия синхронизирована в 4 точках (`pyproject.toml`, `src/hh_agent/__init__.py`, `mcp_server.py`, `CITATION.cff`) на `1.7.0`; реестр утверждений расширен до `C-134`.

- До ручной отправки [одобрение можно отозвать](docs/operations.md). Мандат привязан к версии карточки. Для веб-методов `confirm-sent` и `revoke` передайте `approval_revision` из одобренной карточки. Старые черновики без версии профиля нужно обновить перед одобрением.

- [Сравнение резюме до импорта](docs/operations.md) показывает повторы, утрачиваемые сведения и различия в датах. Для замены существующего профиля через CLI теперь нужны `--preview` и `--confirm REVISION`. Веб-метод импорта требует `revision` из предварительного просмотра.

- На русской и английской страницах можно сравнить три требования к образованию и два ответа на вопрос интервью. Примеры [вычисляются при сборке](docs/release.md).

- [Сравнение поиска](docs/evaluation.md) в очереди и команде `search-lab` показывает, какие вакансии добавили навыки и описание, сколько проверок потребовалось и сколько обязательных требований подтверждено.

- В панели можно [планировать собеседования](docs/interview.md), замечать пересечения, выгружать встречи в календарь, сравнивать условия и разбирать воронку поиска по двум группам.

- [История карточки](docs/operations.md) показывает изменения условий и последовательность оценок. Веб-план дня исключает закрытые и приостановленные позиции до ранжирования.

- При неполных сведениях о квалификации и нераспознанных требованиях в очереди можно уточнить данные и повторить проверку. В API в этих случаях итоговая оценка равна `null`. При изменении условий старый черновик блокируется.
- В [тренажёре](docs/interview.md) появились четыре роли, вопросы к работодателю, сравнение попыток и шесть задач по инженерии ИИ. Команда `/prep` доступна в личном чате владельца.
- Сверка статусов с журналом и загрузка списка вакансий выполняются без отдельного запроса на каждую запись. Добавлен [локальный замер](scripts/benchmark_local.py).

- Карточка хранит цитаты, роль кандидата и вопросы по требованиям. В панели можно убрать отдельные примеры из письма. Проверка отклоняет добавленные утверждения и устаревшую версию.
- **Изменение API.** CLI `approve` всегда записывает `APPROVED`. Веб-метод требует `revision`. Старые письма без снимка нужно обновить. [Переход со старых клиентов](docs/operations.md).
- Пересборка проходит через автомат состояний. Ошибка записи файлов или транзакции восстанавливает прежнюю карточку. Мандат расходуется в транзакции одобрения.
- Для stdio MCP установлен предел 16 МиБ, добавлено чтение фрагментированных сообщений. Мост требует HTTPS вне loopback и отклоняет перенаправления. Фильтр адресов блокирует дополнительные адреса облачных метаданных.
- `eval-sandbox --explain` сравнивает этапы отбора и усредняет равные оценки. [Результаты по двум выборкам](docs/evaluation.md).
- Проверки выпуска включают пять мутаций правил, проверку состава обоих архивов и их контрольных сумм. Для новых тегов сборка, аттестация и публикация разделены. [Порядок проверки](docs/release.md).

- Локальный запуск из исходников больше не требует установки пакетов. Учебная база отделена от рабочей. Проверка профиля и журнала доступна без сетевых запросов.
- Создание карточки не отмечает отклик отправленным. В Telegram команды `/approve` и `/sent` разделены. Веб-панель теперь предлагает подтверждение отправки только после одобрения.
- Политика отклоняет строковые флаги и отключение пауз при тестах или внешних ссылках. `run --live` использует текущие дату и время.
- Исправлена потеря должностей и описаний опыта в LaTeX и JSON Resume. Выбор контактов распространяется на HTML. При импорте удалены подставные город, дата начала работы и работодатель.
- В разделе «Резюме» видны исходные факты и их метки. Экспорт утверждений помечен как неподписанный.
- Для Docker ограничен контекст сборки. Локальные настройки исключены из образа. Исправлены пути для запуска без прав администратора.

## [1.6.0] — 2026-12-27

### Добавлено
- **Интеграция `codex-live`:** добавлен профиль `hh-agent mcp-config --client codex-live` и готовый шаблон [`examples/mcp/codex_live_mcp.toml`](examples/mcp/codex_live_mcp.toml) для подключения ChatGPT Codex CLI к живому `hh-agent mcp-bridge` без хранения секретов.
- **Мультидоменный синтетический корпус:** [`data/fixtures/sandbox_multidomain.json`](data/fixtures/sandbox_multidomain.json) (`30` синтетических вакансий в `6` доменах, включая `gross/net`, `NegEx`, омоглифы, `prompt injection`, `has_test`, внешний `response_url` и архив).
- **Property-based, mock-HTTP и MCP-контракт тесты:** [`tests/test_properties_and_contracts_v160.py`](tests/test_properties_and_contracts_v160.py) (рандомизированные инварианты JCS/Merkle, Prefix Guard, PAVA, Conformal, НДФЛ, Bandit; локальный mock `/v1/chat/completions` и `OfficialHHApiClient`; контрактная проверка `24` MCP-инструментов, `6` Zero-PII ресурсов и `4` промптов).
- **Гексагональная AST-проверка всех слоёв:** `test_hexagonal_layer_boundaries()` в `tests/test_architecture_boundaries.py`.
- **CI Coverage Gate и Release Workflow:** `--cov-fail-under=82` в `.github/workflows/ci.yml` (Python 3.12) и `.github/workflows/release.yml` на теги `v*` (сборка + проверка `py.typed`/`tech_taxonomy.json` + `SHA256SUMS.txt` + `gh release create`).
- [Словарь](docs/GLOSSARY.md) и [сравнение ранжирования на учебных данных](docs/evaluation.md).

### Изменено
- Унифицированы дефолты CLI (`DEFAULT_POLICY_PATH = "config/config.example.toml"`, `DEFAULT_DB_PATH = "outputs/hh_agent.db"`, `DEFAULT_DEMO_DB_PATH = "outputs/demo.db"`).
- Версия синхронизирована в 4 точках (`pyproject.toml`, `src/hh_agent/__init__.py`, `mcp_server.py`, `CITATION.cff`) на `1.6.0`.

## [1.5.0] — 2026-12-27

### Исправлено
- **`A-01` / `S-10` (честная атрибуция бандита и миграция v2):** добавлена схема `PRAGMA user_version = 2` (`applications.letter_style`, `applications.bandit_pull_counted`); `ThompsonSamplingRouter.update_arm_incremental()` учитывает первый переход из `SUBMITTED` ровно один раз (`pull_already_counted`); Web UI обновляет реально сохранённую руку `rec.letter_style` атомарно.
- **`A-02` (`upsert_vacancy`):** `ON CONFLICT(vacancy_id) DO UPDATE SET` обновляет `employer_id`, `employer_name`, `salary_currency`, `salary_gross` и `published_at`.
- **`A-03` (единые правила профиля):** выделен чистый доменный модуль `src/hh_agent/domain/profile_rules.py`, используемый одновременно `UnifiedProfileAuditor` и `HH8ReaderDigitalTwin`.
- **`A-04` (мультидоменная таксономия):** `KNOWN_TECH_TERMS`, `SYNONYM_MAP` и `TECH_DOMAINS` вынесены во встроенный `src/hh_agent/data/tech_taxonomy.json` (7 доменов, включая `ros2`, `stm32`, `lightgbm`, `pytest`, `pydantic`, `prometheus`).
- **`A-05` (`redraft_awaiting`):** добавлены опциональные `letter_style` и `reselect_slot=True` с сохранением выбранной руки и слота.
- **`S-01` / `S-02` / `S-03` / `S-04` / `S-05` / `S-07` / `S-08` / `S-09`:** единый `parse_dotenv_lines()` (`utf-8-sig`), скрыт `db_path` из `/api/state` (`db_name`), в Web UI добавлены `employer_name`, `letter_style` и кнопка «Перегенерировать», выделены общие `handle_mcp_http_post()`/`handle_mcp_http_delete()`, дедуплицирован `safe_equal_str()`, заменён хардкод версии на `__version__`, усилена валидация `SplitConformalClassifier.fit()` (`{0, 1}` + `low_sample_warning`) и добавлена проверка схемы `http`/`https` в `StreamableHTTPBridge`.

### Добавлено
- **`mypy --strict` (`strict = true`) + PEP 561 `src/hh_agent/py.typed`** (исправлены все `9` строгих ошибок в 6 файлах) и `[tool.setuptools.package-data]` (`py.typed`, `data/*.json`).
- Флаг **`hh-agent --version`**.
- `ignore` для минорных/мажорных обновлений `python` выше `3.12` в `.github/dependabot.yml`.
- [`ARCHITECTURE.md`](ARCHITECTURE.md), [`docs/18_AUDIT_FIXES_AND_STRICT_TYPING_V150.md`](docs/18_AUDIT_FIXES_AND_STRICT_TYPING_V150.md), `tests/test_audit_fixes_v150.py` и утверждения `C-95`–`C-104`.

### Изменено
- Версия синхронизирована в 4 точках (`pyproject.toml`, `src/hh_agent/__init__.py`, `mcp_server.py`, `CITATION.cff`) на `1.5.0`.

## [1.4.1] — 2026-12-27

### Безопасность и надёжность
- **Trailing-dot SSRF-фикс (`url_guard.py`):** нормализация `parts.hostname.lower().rstrip(".")` закрывает обход `metadata.google.internal.` / `localhost.` через замыкающую точку FQDN (`C-91`).
- **UTF-8 BOM в `mcp_bridge.py`:** `read_mcp_token()` использует `encoding="utf-8-sig"`, чтобы `.env` с BOM на Windows читался корректно (`C-92`).

### Добавлено
- **Атомарная перегенерация черновиков (`redraft_awaiting`):** `ApplicationPipeline.redraft_awaiting()` (с общим helper `_run_in_tx()`), `POST /api/applications/{id}/redraft` и CLI `hh-agent redraft --vacancy-id ... | --all` — безопасно обновляют черновик и карточку ревью только для `AWAITING_APPROVAL` с повторным `AntiSlopLinter` + `PalermoVetoGate` + `Notary OFF == ON`, без смены статуса и без списания квоты (`C-93`).
- **Контроль синхронности счётчика MCP (`scripts/lint_claims.py`):** `check_mcp_tool_count_sync()` проверяет отсутствие устаревшего `21` вместо `24` в `README.md`, `README.en.md`, `ADR-004`, `docs/13` и `mcp_server.py` (`C-94`).
- Шаблон [`examples/mcp/antigravity_live_mcp.json`](examples/mcp/antigravity_live_mcp.json) и `5` новых глубоких тестов в `tests/test_deep_hardening_v141.py` (всего `124` теста, `0` пропусков, `94` утверждения).

### Документация
- В `README.md` добавлен краткий блок «Простыми словами» и исправлена Mermaid-диаграмма (`21 → 24 read-only MCP tools`).
- Актуализированы `docs/12_MCP_AGENT_INTEGRATION.md`, `docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md`, `docs/adr/ADR-004-read-only-mcp-and-zero-pii-boundaries.md`, `docs/README.md` и `docs/17_LIVE_HH_RU_DEPLOYMENT_AND_OLLAMA_V140.md`.

### Изменено
- Версия синхронизирована в 4 точках (`pyproject.toml`, `src/hh_agent/__init__.py`, `mcp_server.py`, `CITATION.cff`) на `1.4.1`.

## [1.4.0] — 2026-12-27

### Добавлено (по итогам живой эксплуатации `hh.ru` + Docker + Ollama)
- **Официальный мост `hh-agent mcp-bridge` (`src/hh_agent/interfaces/mcp_bridge.py`):** чистый Python 3.12+ stdlib stdio ↔ Streamable HTTP (`2025-11-25`) мост для подключения Antigravity, Claude Desktop, Cursor и VS Code к живому Docker `/mcp` без хранения Bearer-токена в JSON-конфигах (`NDJSON` + `Content-Length`, авто-переинициализация сессии при `HTTP 404`, перечитывание `.env` при `HTTP 401`, чистый `DELETE /mcp` на `EOF`). Добавлен профиль `mcp-config --client antigravity-live`.
- **Новые проверки в `UnifiedProfileAuditor` (`src/hh_agent/application/freshness.py`):** `MISSING_DESIRED_SALARY` (незаполненная зарплата снижает полноту резюме) и `CROSS_SLOT_METRIC_CONFLICT` (противоречивые счётчики платформ/рейтингов между фактами профиля).
- **Документация и тесты:** [`docs/17_LIVE_HH_RU_DEPLOYMENT_AND_OLLAMA_V140.md`](docs/17_LIVE_HH_RU_DEPLOYMENT_AND_OLLAMA_V140.md) (строго Zero-PII), утверждения `C-86`–`C-90` (всего `90`) и `6` регрессионных оффлайн-тестов в `tests/test_live_deployment_v140.py` (всего `119` тестов, `0` пропусков).

### Исправлено и улучшено
- **Локальная Ollama в Docker (`url_guard.py`, `docker-compose.yml`, `.env.example`):** точечно разрешён `host.docker.internal` строго при `allow_private=True` с обязательной DNS-проверкой частного/loopback IP (при сохранении жёсткой блокировки `metadata.google.internal` и любых других `*.internal`); добавлен `extra_hosts: ["host.docker.internal:host-gateway"]` для Linux Docker Engine.
- **Точность `MULTI_ROLE_TITLE` (`freshness.py`):** устранены ложные срабатывания на запятые внутри скобок со стеком (например, `Инженер-программист (Python, C++, ROS 2)`), добавлена проверка слишком длинных SEO-заголовков (`> 70` символов).
- **Web API и Zero-PII черновики:** в `review_items` (`/api/state`) добавлен `employer_name`; `_safe_signature()` в `llm_providers.py` подставляет `[Ваше имя]` вместо пустого имени или плейсхолдеров (`"Кандидат"`, `"candidate"`, `"user"`, `"demo"`).
- **Синхронизация fallback-текста MCP:** в `_LIMITS_FALLBACK_MD` (`mcp_server.py`) исправлено `21` → `24` инструмента.

### Изменено
- Версия синхронизирована в 4 точках (`pyproject.toml`, `src/hh_agent/__init__.py`, `mcp_server.py`, `CITATION.cff`) на `1.4.0`.

## [1.3.1] — 2026-12-27

### Безопасность и исправления (остаточные замечания верификации `v1.3.0`)
- **MCP `2025-11-25` (`#4`):** `POST /mcp` (кроме `initialize`) и `DELETE /mcp` без заголовка `Mcp-Session-Id` теперь строго возвращают `HTTP 404` (`-32001` на `POST`) на обоих HTTP-серверах (`mcp_http.py`, `web_dashboard.py`).
- **Синхронизация квоты (`#5`):** `ApplicationPipeline.confirm_submitted()` обновляет in-memory `RollingDailyLimiter`, а `_check_budgets()` проверяет его вместе с SQLite, исключая дрейф суточного лимита в долгоживущем процессе.
- **Гигиена фикстур (`#3`):** `employer_id` в `sample_vacancies.json` и `sample_vacancies_osint.json` переименован из `emp_csp_fmba_03` в `emp_biomed_demo_03`; hygiene-тест расширен на регистронезависимую проверку `фмба`, `цсп`, `fmba`, `emp_csp`.
- **Реестр утверждений (`#1`):** шапка `CLAIMS_REGISTRY.md` актуализирована до `C-01`–`C-85`, в `scripts/lint_claims.py` добавлена автоматическая проверка `check_claims_registry_range()`.
- **Docker digest и статус подписи тегов (`#6`):** базовый образ в `deploy/Dockerfile` обновлён на проверенный multi-arch OCI digest `python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76`; статус неподписанных git-тегов (`verified: false`) честно зафиксирован в `LIMITS.md` и `SECURITY.md`.
- **Описание GitHub-репозитория (`#2`):** обновлено с `21` до `24 read-only MCP tools`.

### Добавлено
- Регрессионный тест `test_confirm_submitted_syncs_in_memory_daily_limiter_and_enforces_cap` в `tests/test_security_audit_hardening_v130.py` (всего `113` тестов, `0` пропусков).
- Утверждения `C-84` и `C-85` в `CLAIMS_REGISTRY.md` (всего `85`).

### Изменено
- Версия синхронизирована в 4 точках (`pyproject.toml`, `src/hh_agent/__init__.py`, `mcp_server.py`, `CITATION.cff`) на `1.3.1`.

## [1.3.0] — 2026-12-26

### Безопасность и исправления (закрытие внешнего аудита P0/P1/P2)
- **H-1 (DNS-rebinding / `Host`):** `is_host_allowed()` + `_check_host()` в `mcp_http.py` и `web_dashboard.py` (loopback + явный allowlist / `--allowed-host`), отклонение чужого `Host` с `HTTP 421 Misdirected Request`; из публичного `/health` убран `db_path`; добавлен таймаут чтения `15.0s`.
- **H-2 (обязательные мандаты):** `ApplicationPipeline` по умолчанию создаёт `MandateAuthority` и требует проверку/погашение `nonce` на всех путях одобрения (`approve_draft`, `approve_and_submit`). При явном `mandate_authority=None` срабатывает fail-closed `MandateError("MANDATE_AUTHORITY_MISSING")`.
- **M-1 (не-ASCII заголовки):** `safe_equal_str()` (UTF-8 `surrogatepass` перед `hmac.compare_digest`) во всех проверках Bearer/CSRF и Telegram callback.
- **M-2 (нотариус):** `verify_application_package()` проверяет `UNKNOWN_VACANCY_IN_PACKAGE` и `UNKNOWN_CITED_FACT` (при переданном `profile` или `known_fact_ids`), сохраняя `OFF == ON`.
- **M-3 (двухшаговый HITL):** добавлены `ApplicationPipeline.approve_draft()` (`AWAITING_APPROVAL -> APPROVED` без списания суточной квоты), `confirm_submitted()` (`APPROVED -> SUBMITTED`), `POST /api/applications/{id}/confirm-sent`, CLI `confirm-sent` и `approve --approve-only`, а также две явные кнопки в Web UI.
- **M-4 / P2 #13 (Telegram authz, `caption`, polling lock):** проверка `from.id` и `admin_user_id`, запрет approval/reject в группах (`require_private=True`), поддержка `message.caption` для фото-постов и `_poll_lock` (`AlreadyRunningError` вместо `409 Conflict`).
- **M-5 / P2 #6–#8 (`hh_api_adapter.py`):** `threading.Lock` в `TokenBucketRateLimiter`, удаление HTML-тегов до `html.unescape()` в `strip_hh_html()`, создание файла токена с `0o600` через `os.open()`, парсинг RFC 7231 HTTP-date в `Retry-After`.
- **M-6 / P2 #1–#5, #9–#12 (честность, спецификация MCP, упаковка, Docker):**
  - MCP Streamable HTTP (`2025-11-25`): `GET /mcp -> 405`, отклонение JSON-RPC batch-массивов (`400`, `-32600`), валидация `Mcp-Session-Id` (`404` для неизвестной/удалённой сессии).
  - Типизированный маппинг ошибок в `web_dashboard.py` (`404`/`403`/`409`/`400`/`500` без утечки внутренних деталей).
  - Актуализированы `README.md`, `README.en.md`, `LIMITS.md`, `docs/01`, `docs/13` (закрытие applicant API `15.12.2025`, закрытие неавторизованного поиска `04.2026`, статус лекции `22.11.2026`, `blind_spray_200`).
  - В фикстурах реальная организация заменена на синтетическую «ФГБУ БиоМед Пример» (и синтетический валидный ИНН `7700000016`).
  - Убрана ссылка на ст. 1334 ГК РФ из комментариев к TTL ПДн; удалены неиспользуемые extras (`api`, `llm`, `mcp`) из `pyproject.toml`; обновлён `description`.
  - В `deploy/Dockerfile` базовый образ запинен по `@sha256:`; в `deploy/docker-compose.yml` добавлена переменная `HH_AGENT_CONFIG_FILE`.

### Добавлено
- Документация [`docs/16_EXTERNAL_SECURITY_AUDIT_HARDENING_V130.md`](docs/16_EXTERNAL_SECURITY_AUDIT_HARDENING_V130.md).
- 8 регрессионных оффлайн-тестов в `tests/test_security_audit_hardening_v130.py` (всего `112` тестов, `0` пропусков).
- Утверждения `C-74..C-83` в `CLAIMS_REGISTRY.md` (всего `83`).

### Изменено
- Версия синхронизирована в 4 точках (`pyproject.toml`, `src/hh_agent/__init__.py`, `mcp_server.py`, `CITATION.cff`) на `1.3.0`.

## [1.2.0] — 2026-12-26

### Добавлено
- **Направленный граф навыков, `career_gap` и `neighbor_edge`** (`src/hh_agent/application/skill_graph.py`, портировано из `KonkovDV/fsp-talent`): асимметричные рёбра `SKILL_IMPLIES`, веса доверия по силе доказательства (`verified_badge=1.00`, `fact_quoted=0.80`, `self_declared=0.55`), `analyze_career_gap()` и `explain_neighbor_edge()`.
- **Рыночная аналитика и 6-мерный `A–F` scorecard** (`src/hh_agent/application/market_intelligence.py`, из `fsp-talent` + `santifer/career-ops`): `compute_employer_responsiveness()` (нижняя граница Уилсона `z=1.64`, right-censoring `<7д`), `compute_salary_quartiles()` (`MIN_CELL=5`, МРОТ 2026 `27 093 ₽`, `fork_span > 3.5×`, `below_market`/`suspicious`), `compute_funnel_pulse()`, `select_contact_scope()` (152-ФЗ минимизация каналов), `score_vacancy_multidim()` и `compare_offers()`.
- **ATS-экспорт LaTeX / JSON Resume v1 и прозрачность `model_text`** (`src/hh_agent/application/ats_templates.py`, из `srbhr/Resume-Matcher` + `fsp-talent`): `escape_latex()`, `export_adapted_resume_latex()`, `export_adapted_resume_json_resume()`, `preview_llm_payload()`.
- **Расширенный `VacancyRedFlagDetector`** (`src/hh_agent/application/radar_tools.py`): правила `PAYMENT_FROM_CANDIDATE`, `BELOW_MROT_2026` (429-ФЗ) и `WIDE_SALARY_FORK` (`>3.5×`).
- **3 новых read-only MCP-инструмента (всего 24)**: `analyze_career_gap`, `get_market_pulse_and_quartiles`, `compare_offers_and_scorecard`.
- **Новые CLI-команды и Web API**: `career-gap`, `market-pulse`, `compare-offers`, `prompt-preview`, флаги `adapt-resume --out-tex --out-json-resume --contact-scope`; эндпоинты `/api/career-gap`, `/api/market-pulse`, `/api/scorecard`, `/api/prompt-preview`, `/api/ingest/batch`, `/api/resume-tex/{id}`, `/api/resume-json/{id}`.
- **Документация и тесты**: [`docs/15_FSP_TALENT_GITHUB_AND_PRODUCT_RADAR_SOTA.md`](docs/15_FSP_TALENT_GITHUB_AND_PRODUCT_RADAR_SOTA.md), `tests/test_fsp_talent_and_competitor_sota_v120.py` (6 тестов).

### Изменено
- Версия синхронизирована в 4 точках (`pyproject.toml`, `src/hh_agent/__init__.py`, `mcp_server.py`, `CITATION.cff`) на `1.2.0`.

## [1.1.0] — 2026-12-26

### Добавлено
- **Замкнутая Personal Career OS в Web Control Center** (`src/hh_agent/interfaces/web_dashboard.py`): 6 вкладок (`Mission & Queue`, `Kanban & Funnel`, `Multi-Source Ingest`, `Twin, ATS & Recourse`, `Interview Prep & Chat`, `Profile, Import & System`), браузерная разблокировка Bearer-токеном в `sessionStorage` и авторизованные Blob-выгрузки.
- **Новые API-маршруты (все защищены `Origin` / Bearer / `X-HH-Agent-CSRF`)**: `POST /api/demo/seed`, `POST /api/ingest/jd`, `POST /api/plan-day`, `POST /api/recourse`, `POST /api/prep/pack`, `POST /api/prep/evaluate`, `GET/POST /api/clarifications`, `POST /api/profile/import`, `GET /api/export/csv`, `GET /api/export/sarif`.
- **Интерактивные FSM-переходы на канбан-доске** с атомарной записью в `state_events` и инкрементальным обновлением `ThompsonSamplingRouter`.
- **Zero-Fabrication импорт из текста** (`import_resume_text_to_profile` в `src/hh_agent/infrastructure/runtime_config.py`) и сохранение профиля в Docker volume (`--fallback-profile`).
- **Docker-стек и одношаговые лаунчеры**: `deploy/Dockerfile` (копирует `data/fixtures`, добавляет `HEALTHCHECK` на `/health`, непривилегированный пользователь `hhagent`), обновлённый `deploy/docker-compose.yml` (`hh-agent-web`, профиль `telegram` для `hh-agent-bot`, профиль `cli`), `start-docker.ps1` и `start-docker.sh` с автогенерацией `HH_AGENT_MCP_TOKEN` без вывода в консоль.
- **Документация в стиле `KonkovDV/*`**: [`README.en.md`](README.en.md), [`AGENTS.md`](AGENTS.md), [`SUPPORT.md`](SUPPORT.md), [`CITATION.cff`](CITATION.cff), двусторонние SVG-логотипы `docs/assets/logo*.svg`, Diátaxis-хаб [`docs/README.md`](docs/README.md), [`docs/adr/ADR-001..004`](docs/adr/README.md) и [`docs/14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md`](docs/14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md).
- **Тесты**: `tests/test_career_os_v110.py` (4 оффлайн-теста Career OS и Docker-артефактов).

### Изменено
- Версия проекта синхронизирована в 4 точках (`pyproject.toml`, `src/hh_agent/__init__.py`, `src/hh_agent/interfaces/mcp_server.py`, `CITATION.cff`) на `1.1.0` и проверяется в `scripts/lint_claims.py`.
- `scripts/build_site.py` считает все технические документы в `docs/` (кроме индексных `README.md`) — 18 документов (14 глав + 4 ADR).

## [1.0.0] — 2026-12-26

### Добавлено
- **Загрузчик `.env`, bootstrap и Zero-Fabrication импорт резюме** (`src/hh_agent/infrastructure/runtime_config.py`): `load_dotenv_file`, `RuntimeSettings`, `load_runtime_settings`, `build_llm_provider` (с безопасным fallback на `LocalHeuristicLLMProvider`), `bootstrap_workspace`, `import_resume_to_profile` (hh.ru JSON / Markdown / TXT) и `save_profile_json`.
- **Локальный Web Control Center** (`src/hh_agent/interfaces/web_dashboard.py`, точка входа `hh-agent-web`): 5 вкладок (`Review Queue`, `Kanban & Funnel`, `Live Ingest`, `8-Reader Twin & ATS`, `Profile & System`), строгий CSP без inline `<script>`, безопасные DOM API (без `innerHTML`), `X-HH-Agent-CSRF` (`hmac.compare_digest`), проверка `Origin`, fail-closed Bearer-токен для не-loopback хостов и опциональный совмещённый `/mcp` + `/.well-known/agent.json` на общей SQLite WAL БД.
- **Реальный Telegram HITL Bot API на stdlib** (`src/hh_agent/infrastructure/notifiers.py`): `TelegramNotifier` с inline-кнопками, одноразовыми nonce, `hmac.compare_digest`, проверкой `admin_chat_id`, маскированием токена в ошибках и `TelegramInteractiveBot` (`/start`, `/help`, `/stats`, `/queue`, `/profile`, `/approve`, `/reject`, пересылка постов и ссылок `hh.ru/vacancy/<id>`).
- **2-стадийная живая загрузка `api.hh.ru`** (`src/hh_agent/infrastructure/hh_api_adapter.py`): `fetch_vacancies_hydrated()` и `health_check()`, а также `get_vacancy()` / `list_vacancies()` в `src/hh_agent/infrastructure/storage_sqlite.py`.
- **Новые команды CLI** (`src/hh_agent/interfaces/cli.py`): `init`, `import-resume`, `sync-live`, `serve --with-mcp`, `bot-telegram`, `doctor --live`, расширенные флаги `run` (`--live`, `--query`, `--area`, `--per-page`, `--hydrate`, `--llm-mode`, `--telegram`), автозагрузка `.env` в `main()`.
- **Одношаговые лаунчеры и preflight**: `start.ps1`, `start.bat`, `start.sh`, `check-launch.bat`, `check-launch.sh`, сервис `hh-agent-web` в `deploy/docker-compose.yml` (требует `HH_AGENT_MCP_TOKEN` для `--host 0.0.0.0`).
- **Документация и тесты**: [`docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md`](docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md) и `tests/test_live_operations_v100.py`.

### Изменено
- Версия проекта синхронизирована на `1.0.0` в `pyproject.toml`, `src/hh_agent/__init__.py`, `src/hh_agent/interfaces/mcp_server.py`, `src/hh_agent/interfaces/attestation_export.py`, `config/config.example.toml`, `SECURITY.md`, `LIMITS.md`, `README.md` и витрине `site/`.
- В `.gitignore` добавлен `config/config.local.toml`.

## [0.10.0] — 2026-12-26

### Добавлено
- Полноценный MCP-сервер (`2025-11-25`, совместимость с `2025-06-18`, `2025-03-26`, `2024-11-05`) в `src/hh_agent/interfaces/mcp_server.py`: согласование версий, корректное молчание на уведомления (`notifications/initialized`, `notifications/cancelled`), `annotations.readOnlyHint=True`, строгие `inputSchema` (все массивы с `items`), `structuredContent`, ошибки инструментов через `isError=True`.
- 6 статических Zero-PII ресурсов (`hh-agent://profile/summary`, `policy/current`, `a2a/agent-card`, `funnel/stats`, `kanban/board`, `governance/limits`), шаблон `hh-agent://slots/{resume_id}` и 4 готовых промпта (`triage_vacancy`, `plan_precision_day`, `prepare_for_interview`, `audit_hh_profile_8_readers`).
- Бинарный framing (`Content-Length` + NDJSON), точка входа `hh-agent-mcp` и логирование строго в `stderr`.
- Streamable HTTP транспорт (`src/hh_agent/interfaces/mcp_http.py`): `POST /mcp`, `DELETE /mcp`, `GET /health`, `GET /.well-known/agent.json`, `Mcp-Session-Id`, проверка `Origin` (anti-DNS-rebinding), fail-closed Bearer-аутентификация для не-loopback хостов и лимит тела 16 МиБ.
- CLI `mcp-config --client {claude-desktop,cursor,vscode,antigravity,codex,http}` и шаблоны в `examples/mcp/` (включая `streamable_http_client.py`).
- Документация [`docs/12_MCP_AGENT_INTEGRATION.md`](docs/12_MCP_AGENT_INTEGRATION.md) и тесты `tests/test_mcp_agents.py`.

## [0.9.0] — 2026-12-26

### Добавлено
- Цифровой двойник всех 8 «читателей» движка `hh.ru` (`src/hh_agent/application/hh_engine_twin.py`): `CitationAtomicityAuditor`, `ReverseDeepSearchSimulator` (5 волн и 59% обрыв бюджета судьи), `ProfessionTenureEstimate`, `PreviewCardAudit`, антифрод Единого профиля и контрфактический рейтинг `highest_leverage_actions`.
- CLI `hh-twin` и 21-й MCP-инструмент `simulate_hh_8_readers`.
- Документация [`docs/11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md`](docs/11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md) и тесты `tests/test_hh_engine_twin.py`.
- Полная подготовка репозитория к публикации на GitHub (`LICENSE`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `.github/` с SHA-pinned `ci.yml`, `codeql.yml`, `scorecard.yml`, `pages.yml`, `dependabot.yml`).
- Генератор статического доказательного сайта GitHub Pages (`site/`, `scripts/build_site.py`, `scripts/verify_site.py`) с интерактивным симулятором 8 читателей, RU/EN и light/dark темами.
- Проверка Markdown-ссылок (`scripts/check_markdown_links.py`), конфигурация `ruff` и `mypy` в `pyproject.toml`, трёхсторонняя синхронизация версий в `scripts/lint_claims.py`.

### Исправлено
- Исправлены 20 замечаний `mypy` и 98 замечаний `ruff`; синхронизированы `__version__`, `config/config.example.toml`, `SECURITY.md`, `LIMITS.md`.
- Все 39 локальных ссылок (с префиксом локальной файловой системы) и абсолютных путей Windows в `docs/` переведены в относительные ссылки репозитория.

## [0.8.0] — 2026-12-26

### Добавлено
- Модули по разбору «К Собесу!» и экосистемы Product Radar: `ZeroFabricationResumeAdapter` (ATS `/10` + одноколоночный Markdown/HTML), `InterviewPrepEngine` (Topic Map, STAR-банк, мок-вопросы, бриф по ЗП), `TelegramVacancyParser`, 8-факторный `VacancyRedFlagDetector`, `KanbanTrackerEngine` с XSS-безопасным HTML.
- CLI `adapt-resume`, `prep-interview`, `parse-tg`, `kanban` и 4 MCP-инструмента (`adapt_resume_ats`, `build_interview_prep`, `parse_telegram_vacancy`, `get_kanban_board`).
- Документация [`docs/10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md`](docs/10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md).

## [0.7.0] — 2026-12-26

### Добавлено
- Закрыты 14 архитектурных швов: ACID `commit_transition_atomic`, `verify_state_event_consistency`, Zero-PII `state_events`, crypto-shredding `retention_hmac_key`, Discounted/Incremental `ThompsonSamplingRouter`, `wilson_interval` и `SplitConformalClassifier`, симметричный Dual Mirror Descent, `plan_shards_audited`, нормализация live `api.hh.ru`, `EmployerGroupResolver`, детектор сигналов ТК РФ и `OutputLeakGuard` в `AntiSlopLinter`.
- CLI `verify-consistency`, `audit-seams` и MCP-инструмент `audit_system_seams`.
- Документация [`docs/09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md`](docs/09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md).

## [0.6.0] — 2026-12-26

### Добавлено
- Интеграция 8 SOTA-механизмов из `KonkovDV/*`: RFC 8785 JCS + RFC 6962/9162 Merkle-лог (`jcs_merkle.py`), `MandateAuthority` + Outbox (`mandate_outbox.py`), независимый нотариус `OFF == ON` (`notary.py`), Dual Mirror Descent + Prefix Guard + `ActionableRecourseEngine` + проверка монотонности (`online_quota.py`), `ClaimVerifier` + `OutputLeakGuard` + таблица `clarifications` (`claim_verifier.py`), OASIS SARIF 2.1.0 и in-toto Statement v1 (`attestation_export.py`), `scripts/lint_claims.py`, `BANNED_CLAIMS.txt` и AST-проверка границ слоёв (`tests/test_architecture_boundaries.py`).
- Документация [`docs/08_KONKOVDV_SOTA_INTEGRATION.md`](docs/08_KONKOVDV_SOTA_INTEGRATION.md).

## [0.5.0] — 2026-12-26

### Добавлено
- Precision-First ядро теории решений (`precision_strategy.py`): `PrecisionPortfolioPlanner`, `StrategySimulator` (`blind_spam_200` vs `precision_first_18` vs `pure_sniper_3`), `FunnelDiagnosticsEngine`.
- CLI `plan-day`, `simulate-strategy`, `diagnose-funnel` и MCP-инструменты `plan_daily_portfolio`, `diagnose_funnel`.
- Документация [`docs/07_PRECISION_FIRST_STRATEGY_2026_2028.md`](docs/07_PRECISION_FIRST_STRATEGY_2026_2028.md).

## [0.4.0] — 2026-12-26

### Добавлено
- OSINT-движок работодателя (`employer_osint.py`, `inn.py`), Okapi BM25 + 4-сигнальный RRF (`rrf_ranker.py`), изотоническая калибровка PAVA (`calibration.py`), `ThompsonSamplingRouter` (`bandit.py`), SHA-256 `llm_cache`, zero-PII A2A Agent Card и W3C VC 2.0 (`protocol_2027.py`).
- Документация [`docs/06_OSINT_SOTA_2027_MASTERPLAN.md`](docs/06_OSINT_SOTA_2027_MASTERPLAN.md).

## [0.3.0] — 2026-12-26

### Добавлено
- Результаты 6-ролевого Red-Team аудита и Murder Board: прогрессивный НДФЛ (НК РФ ст. 224), DNS-rebinding-safe SSRF и `ru_cloud_only`, защита от prompt injection (OWASP LLM01), `PalermoVetoGate`, NegEx и homoglyph folding, SHA-256 хэш-цепочка `state_events`, CSV formula injection guard, 95% Bootstrap CI и paired sign-flip test в `SandboxEvaluator`.
- Документация [`docs/05_AUDIT_REDTEAM_MURDER_BOARD.md`](docs/05_AUDIT_REDTEAM_MURDER_BOARD.md).

## [0.2.0] — 2026-12-26

### Добавлено
- SOTA safety harness (`dual_guard`, FSM `UNCERTAIN`, `CircuitBreaker`, `RollingDailyLimiter`, `WorkWindow`, `ChallengeCooldown`, `PacingController`, кроссплатформенный `instance_lock`, TOML-конфигурация, `manual_queue`).

## [0.1.0] — 2026-12-26

### Добавлено
- Первоначальный гексагональный MVP-скелет на чистом Python 3.12 stdlib: `Tier 0 → Tier 1 → ResumeSlotSelector → MirrorHHJudge → AntiSlopLinter → ChatCoPilot → HITL`, SQLite WAL, CLI, реестр MCP и базовые документы `docs/01`–`docs/04`.
