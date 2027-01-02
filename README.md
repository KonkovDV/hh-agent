# hh-agent

[English](README.en.md) · [Документация](docs/README.md) · [Ограничения](LIMITS.md) · [Изменения](CHANGELOG.md)

**Персональная карьерная ОС (`Personal Career OS`) для `hh.ru` и агентской среды.** Вставьте описание вакансии, чтобы сверить требования с реальными записями опыта (`Master Fact Ledger`), посчитать зарплату на руки (НДФЛ 13–22%), увидеть прогноз 3 папок ИИ `hh.ru` и подготовить одноколоночное резюме `.docx` и черновик письма без штампов. В каждой карточке видно, какие факты из профиля использованы. По умолчанию отклик на сайте работодателя отправляете вы (`HITL`), а изолированный нотариус `OFF == ON` отсекает неподтверждённые утверждения независимо от внешних моделей. Перед [запуском автопилота](docs/operations.md#как-управлять-автопилотом) панель показывает, разрешена ли в настройках автоматическая отправка.

Проект на стадии альфа. Требуется Python 3.12 или новее. Для локальной работы достаточно стандартной библиотеки. Лицензия [MIT](LICENSE).

## Кому и зачем это нужно

- **Соискателю:** сверяет требования вакансии с реальными записями резюме, показывает спорные даты и пробелы до отправки, пересчитывает зарплату с учётом прогрессивного НДФЛ 13–22%, сравнивает офферы и помогает отрепетировать сложные вопросы до встречи.
- **Человеку в сложном поиске без работы:** работает полностью локально без платных подписок, ключей LLM и API hh.ru; включает режим «Спокойный темп» (`calm_pace`: до 5 вакансий и `<= 45` мин/день с блоком МРОТ и мошенничества); при нераспознанных требованиях честно просит уточнение вместо ложного «0/10».
- **HR и работодателю:** убирает массовый спам и шаблонные ИИ-письма, выделяет личный вклад кандидата (отделяя участие в команде от руководства) и соблюдает паузы по холдингу.
- **Консультанту, локальным и облачным ИИ-агентам (`MCP` / `A2A`):** даёт единую карточку оснований, 28 строго read-only инструментов MCP (`2025-11-25`) без раскрытия ПДн, делегированные бюджетные мандаты-конверты `PolicyEnvelopeMandate` для облачных VM-агентов (`Claude Duet`, `OpenAI Dots`, `Meta Muse`, `xAI Grok Bot`) и четырёхфазное `Zero-PII` рукопожатие `Agent-to-Agent (A2A)`.

## Три осознанные позиции

- **Крайний HITL (3 конверта согласия):** по умолчанию `hh-agent` не отправляет отклики без подтверждения (двойной opt-in guard `enable_real_apply` + `auto_apply_enabled` выключен по умолчанию); отправка, раскрытие контактов A2A и принятие целочисленного зарплатного порога требуют явного согласия и криптографического мандата.
- **Локальность (`0 байт в сеть` при разборе):** в браузерном `try.html` действует `connect-src 'none'`, а локальное ядро работает без аккаунта, ключей и облака.
- **Двухступенчатая воронка на фактах:** отбор `filtered_tier1` → допуск улучшений только после независимой проверки; каждое утверждение письма опирается на `EvidenceFact`, а не на адаптацию под фильтры без доказательств.

## Академическая доказуемость, полный цикл после отклика и готовность к 2027 году

Начиная с `v1.16.0` добавлены:

- **Пре-регистрированный holdout, TOST и слепая разметка (`C-182`–`C-185`, `C-199`, `C-208`, `C-210`):** независимый 8-доменный holdout (`n=48`) с закреплённым каноническим LF SHA-256 (`059a4eae…e412`) и JCS SHA-256 (`b52eef44…b429`) в `eval-sandbox --holdout`, парный тест эквивалентности TOST и анализ мощности выборки, [`datasheets/holdout.md`](datasheets/holdout.md), [`model_cards/judge.md`](model_cards/judge.md) и `hh-agent blind-eval` (Cohen's κ, правило `C4` и 3 ортогональные оси намерения).
- **Формальная верификация и безопасность (`C-202`–`C-204`, `C-211`, `C-216`, `C-220`–`C-246`):** [модель угроз Dolev-Yao](docs/threat_model.md) для `MandateAuthority` и `PolicyEnvelopeMandate`, исчерпывающий BFS 16-состоятельного FSM (`tests/test_fsm_model_check.py`), datamarking `spotlight_untrusted_text()`, **`52/52`** граничных мутаций (`scripts/check_mutations.py`) и действующий федеральный МРОТ-2027 (`mrot_for_date`: **`28 935 ₽` с `2027-01-01`**, `27 093 ₽` для записей 2026 года).
- **Онтология ESCO-RU, FSRS-6 и Post-Application Completeness (`C-189`–`C-201`):** закреплённый по SHA-256 оффлайн-снимок ESCO-RU (CC BY 4.0, 101/101 токенов, метрика LCA), детерминированный планировщик повторений FSRS-6 с Merkle-следом и 5 модулей после отклика ([глава 26](docs/26_POST_APPLICATION_COMPLETENESS.md): `story-bank`, `followup`, `reply`, `ghost-jobs`, `offer` с вкладкой Web UI **«After Apply»** и 28 read-only инструментами MCP).
- **Готовность к 2027 году (`v1.17.0`–`v1.18.0`, `C-213`–`C-220`, [глава 27](docs/27_2027_REGULATORY_AND_MARKET_READINESS.md)):** локальный импортёр подтверждений (`hh-agent import-credentials`, маппинг на канонический `VerificationLevel` и проверка W3C VC Ed25519 без дублей enum), оффлайн-диагностика пивота `2027-02-08` (`scripts/check_api_pivot.py` + `lint_claims.py::check_api_pivot_claims()`), агентная таксономия (`mcp`, `a2a`, `rag`, `llm-agents`, `orchestration`) и opt-in эвристические веса спроса (`hh-agent career-gap --demand-weights`), отраслевой арбитраж выборки (`compute_sector_arbitrage`, фикс квартилей `career_os.py`), флаг Pay Transparency `SALARY_HISTORY_QUESTION`, обезличенный журнал контроля `hh-agent export-oversight-log` (ориентир EU AI Act Art. 14) и метаданные происхождения модели `classify_model_provenance` (ориентир 243-ФЗ).
- **Реалии 2027 года и живая эксплуатация (`v1.19.0`–`v1.21.1`, `C-226`–`C-246`):** автоприём локальных фидов `.json`/`.csv`/`.html`/`.htm` в `VacancyInbox` и напрямую через Web Control Center (`POST /api/ingest/career-feed`, `GET /api/readiness-2027`, `GET /api/export/oversight-log`), приостановка старого одобрения при изменении условий вакансии на повторном импорте, сквозной Zero-PII оркестратор `scripts/auto_cycle.py`, C-ускоренная сериализация RFC 8785 JCS + однопроходный `verify_audit_and_merkle()` (сборка панели на `2 000` карточек: `500,9 → 138,2 мс`), извлечение агентных навыков (`mcp`, `rag`, `a2a`, `llm-agents`, `orchestration`) в `TelegramVacancyParser` и `parse_hh_jobposting_html()` с объединённым суффиксным NegEx и списками с общим отрицанием (`nlp_guard.py`, `requirements.py`), компактный JSON в MCP, профили `core|scout|analyst|prep|full`, единый шлюз `scripts/agent_gate.py`, дистиллятор логов `scripts/log_distill.py` и AST-навигатор `scripts/code_slice.py`, психометрика `C1` (`Gwet's AC1/AC2`, α Криппендорфа), проверка опциональных `drafts` в MCP `verify_with_notary` (`OFF == ON`), нормализация `salary.amount` в `vacancy_from_dict` и исключение `WITHDRAWN` из `submitted_count` в `FunnelDiagnosticsEngine`.
- **Open-Core монетизация без paywall на MIT-ядро и white-label досье (`C-235`–`C-238`, [глава 28](docs/28_COMPETITOR_OSINT_PRODUCT_RADAR_AND_MONETIZATION_2027.md)):** автономные лицензии RFC 8032 Ed25519/JCS без сетевой телеметрии (`hh-agent verify-entitlement`, fail-closed в `OSS_FREE`, `ossCoreAlwaysFree=True`), каталог 7 каналов + симулятор юнит-экономики (`model_simulation_not_actual_revenue`, `hh-agent monetization-plan`, `GET /api/monetization/overview`) и печатное white-label HTML-досье консультанта со строгим CSP `default-src 'none'` (`hh-agent consultant-dossier`, `GET /api/consultant-dossier/{vacancy_id}`).
- **Оффлайн-каналы к изменению API `hh.ru` `2027-02-08` (`C-205`–`C-207`, `C-209`, `C-212`):** локальный импортёр JSON/CSV фидов карьерных страниц без OAuth и сети (`hh-agent import-career-feed`), отчёт скрининг-пробелов без фабрикации ответов (`hh-agent screening-gaps`), словарь стадий карточек в Web UI, Zero-Secret манифесты плагинов ([Antigravity](deploy/plugin-manifests/antigravity-plugin.json), [Codex](deploy/plugin-manifests/codex-mcp-manifest.json)) и предупреждение об устаревании `sync-live` в `hh-agent doctor`.

## Четыре жизненных режима и агентная архитектура (2026–2028)

В отличие от скриптов разовой рассылки откликов, `hh-agent` сопровождает специалиста на всём цикле карьеры ([глава 25 документации](docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md)):

1. **Четыре режима жизненного цикла (`hh-agent career-os`):**
   - `passive_radar` (когда вы работаете): `0` исходящих откликов, анонимный радар квартилей зарплат и поиск одного навыка с наибольшим зарплатным рычагом (`career-gap`);
   - `selective_upgrade` (точечный рост Tier-S): до `3` откликов в день с порогом `+15%` на руки и эскроу контактов до приглашения;
   - `active_precision` (активная смена работы): снайперский портфель до `18` адресных откликов в день вместо массового спама;
   - `calm_recovery` (бережный поиск без выгорания): до `5` вакансий и `<= 45` минут ревью в день с автоматической блокировкой объявлений ниже МРОТ и схем с оплатой от кандидата.
2. **Детерминированное управление облачными ИИ-агентами (`hh-agent cloud-agent-config`):** постоянно живущие облачные агентские компьютеры (`Anthropic Claude Duet`, `OpenAI Dots`, `Meta Muse`, `xAI Grok Bot`) и локальные клиенты (`Antigravity`, `OpenAI Codex CLI`) работают через 28 read-only инструментов MCP и бюджетный конверт `PolicyEnvelopeMandate`, привязанный к SHA-256 реестра фактов кандидата. Любая правка опыта или неясное требование (трёхзначная логика Клини) переводит обработку в паузу до решения человека.
3. **Запрос работодателя и зарплата.** Команда `hh-agent a2a-handshake` сверяет требования с профилем и выдаёт ответ без контактов. Библиотека поддерживает проверку подписанных утверждений W3C VC и отдельный локальный [расчёт зарплаты по Нэшу](docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md). Результат расчёта остаётся у кандидата.

Подробный системный разбор с 7 позиций и поэтапный план развития `v1.8.0`–`v2.0.0` описаны в [стратегии и плане SOTA 2026–2028](docs/20_AGI_FIRST_PRINCIPLES_AND_SOTA_PLAN_2026_2028.md), разбор публикаций hh.ru, Habr, Talantix и `hhru/api` за 2025–2026 годы — в [OSINT-обзоре `v1.10.0`](docs/21_HH_OSINT_2025_2026_PUBLICATIONS_AND_SOTA.md), 3-уровневая архитектура упрощённого запуска и ускорения — в [документе `v1.12.0`](docs/23_SIMPLIFICATION_LAUNCH_ARCHITECTURE_AND_OPTIMIZATION.md), а контур Personal Career OS, облачных агентов и протокола A2A — в [главе 25](docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md).

## Быстрый старт (3 варианта запуска)

1. **За 5 секунд прямо в браузере (без установки и сервера):** откройте `https://konkovdv.github.io/hh-agent/try.html` — политика браузера `connect-src 'none'` запрещает сетевые запросы; локально в вкладке считаются совпадение навыков, прогноз 3 папок ИИ hh.ru, НДФЛ 13–22%, риски и Anti-Slop.
2. **За 20 секунд на вашем ПК (полная версия: DOCX, SQLite, Автопилот, Antigravity + Codex MCP):** выполните команду из корня репозитория. Для знакомства не нужны аккаунт hh.ru, ключи или языковая модель.
3. **Личный HTTPS-сервер на VPS.** Настройте DNS и запустите `bash deploy/deploy-vps.sh your-domain.example`. При первой сборке Docker компилирует Caddy с ограничением частоты запросов. [Требования и проверка](docs/operations.md#личный-247-https-сервер-vps--caddy).

```powershell
# Windows (рабочий режим «из коробки» + автоподключение Antigravity и Codex)
.\start.bat -ConnectAgents

# Windows (деморежим на учебных данных)
.\start.bat -SeedDemo
```

```bash
# Linux и macOS (рабочий режим + автоподключение Antigravity и Codex)
./start.sh --connect-agents

# Linux и macOS (деморежим)
./start.sh --demo
```

Откройте `http://127.0.0.1:8787/` (вкладка **«Старт и Автопилот»** позволяет в 4 клика загрузить файл резюме `.docx`/`.txt`, подключить официальный OAuth 2.0 `hh.ru`, запустить фоновый цикл и связать Antigravity + Codex). В Windows браузер запускается автоматически. Если панель запрашивает токен, введите значение `HH_AGENT_MCP_TOKEN` из локального `.env`. Для остановки нажмите `Ctrl+C` в терминале.

Деморежим хранит базу, карточки и изменения учебного профиля в `outputs/demo/`. При повторном запуске записи сохраняются. Для работы со своим резюме остановите демо и запустите `start.bat` или `./start.sh` без параметров. Другие варианты есть в [руководстве по запуску](docs/operations.md).

### Работа из Codex

Если панель и оба клиента уже настроены, запустите `python scripts/check_runtime.py`. Для проверки одного клиента добавьте `--client codex` или `--client antigravity`. В [описании диагностики](docs/operations.md#проверка-подключений) разобраны поля отчёта.

Запустите панель с MCP. На компьютере с Codex CLI в корне проекта выполните команды ниже. Если `hh-agent` отсутствует в PATH, сначала установите его командой `python -m pip install -e . --no-deps`.

```bash
hh-agent connect-agents --client codex --dry-run
hh-agent connect-agents --client codex
python scripts/check_codex.py
```

Вторая команда настраивает только Codex. Проверка запускает мост из отдельного каталога и разбирает учебное объявление. Она не вызывает языковую модель. После первой настройки откройте новую сессию Codex и попробуйте такой запрос.

> Сверь вакансию ниже с моим профилем через hh-agent. Покажи подтверждённые совпадения, пробелы и три вопроса для собеседования. Ссылайся на факты резюме. Ничего не отправляй.

Добавьте текст вакансии. Данные, которые инструменты вернут в чат, станут доступны клиенту Codex. [Настройки, проверка и ошибки подключения](docs/12_MCP_AGENT_INTEGRATION.md#проверка-codex).

### Автоматический разбор сохранённых вакансий

Чтобы работать без OAuth, создайте папку `data/private/vacancies`, добавьте `HH_AGENT_INBOX_ENABLED=true` в локальный `.env` и перезапустите рабочую панель. Для Docker используйте `.\start-docker.ps1` или `./start-docker.sh`. Сохраните свой профиль в панели.

Кладите в папку по одной вакансии на файл TXT, MD, HTML, JSON или CSV (включая локальные карьерные фиды). Программа сверит требования с профилем и покажет результат в очереди или на доске. Разбор работает локально, отправка остаётся за вами. Файл `.pause` в папке приостановит импорт. [Форматы и диагностика](docs/operations.md#импорт-из-папки).

## Как проверить без установки и аккаунта

Скачайте ZIP ветки `main` в меню **Code** или возьмите уже распакованный каталог. Команда ниже работает без pip. Нужен Python 3.12+.

```bash
python -S scripts/check_offline.py
```

Проверка дважды запускает `compare-offers`, сравнивает JSON, проверяет влияние переезда на отдельной офисной вакансии и читает список инструментов MCP. В учебной подборке смена готовности к переезду не меняет рейтинг. В контрольном примере с офисом в другом городе оценка формата и локации меняется с 1,5 до 3,8 из 5.

Для [проверки всего пути](docs/operations.md#проверка-полного-цикла) от импорта резюме до тренировки интервью и восстановления из копии запустите ещё одну команду. Она поднимает временную панель и имитирует отправку на учебных данных. Рабочая база остаётся без изменений.

```bash
python -I -S -B scripts/check_cycle.py
```

Два других сценария можно запустить из исходников. В PowerShell задайте `$env:PYTHONPATH = "src"`, в Bash выполните `export PYTHONPATH=src`.

```bash
python -S -m hh_agent compare-offers --relocation-ready
python -S -m hh_agent search-lab --k 5 --budget 20
```

`compare-offers` сравнивает условия всех переданных вакансий. Архив и тест могут попасть в это сравнение. В [эксперименте с поиском](docs/evaluation.md) они исключаются до ранжирования. В очереди кнопка **Сравнить способы поиска** показывает, какие позиции добавили навыки и описание и для скольких есть подтверждение всех обязательных требований.

На [странице проекта в документации](docs/README.md) есть ссылки на сценарии и проверки. Витрина GitHub Pages доступна из раздела **About** репозитория по адресу `konkovdv.github.io/hh-agent/`. Примеры собраны из последнего релизного тега. Изменения после последнего тега перечислены в [истории](CHANGELOG.md).

### Как сверить ранжирование с мнением людей

В [учебном наборе](examples/blind-eval/bundle.json) есть одно резюме и две вакансии. Следуя [инструкции для двух рецензентов](docs/evaluation.md), можно выгрузить анкеты без баллов программы и сравнить решения. По одному участнику программа оставит исходную сортировку при стандартном пороге.

## Первый отклик

Чтобы сначала сверить одну вакансию без сохранения, откройте **Старт и Автопилот → Экспресс-разбор вакансии**. Вставьте текст и нажмите **Разобрать вакансию**. Панель покажет пробелы, причину решения и, если черновик прошёл проверку, факты из резюме. Кнопка **Перенести текст в «Вакансии»** заполняет форму для проверки. [Как читать результат](docs/operations.md#экспресс-разбор-без-сохранения).

1. В разделе **Профиль** вставьте резюме в формате JSON hh.ru, Markdown или обычного текста. Для DOCX используйте команду ниже. Нажмите **Сравнить с профилем**. Проверьте, какие факты исчезнут и где различаются даты. После проверки выберите **Заменить профиль**.
2. В разделе **Вакансии** добавьте текст объявления или пост из Telegram. Укажите город и формат работы. Поиск через API доступен только при соответствующих правах.
3. В **Очереди** выберите **Сверить с резюме**. Сопоставьте требования с фактами из профиля. Если навык отсутствует, проверьте, есть ли у вас подходящий пример. При экспорте выберите, какие контакты включить в файл.
4. Раскройте **Факты в письме**. Проверьте формулировку и личную роль в каждом примере. Если примеров несколько, можно убрать лишние и нажать **Сохранить выбор**. Перечитайте письмо и нажмите **Одобрить черновик**. До отправки можно выбрать **Отозвать одобрение** и вернуть письмо на проверку. После ручной отправки на hh.ru нажмите **Я отправил отклик на hh.ru**. Эта отметка учитывается в статистике.
5. В [истории карточки](docs/operations.md) проверьте изменения условий и оценок. Если описание изменилось, сверьтесь с актуальным объявлением.
6. В разделе **Отклики** отмечайте ответы работодателей. В разделе **Собеседование** выберите собеседника, [составьте план встречи и повторите сложный вопрос](docs/interview.md).

В разделе **Встречи и сравнение** запишите условия, вопросы и впечатления. Панель предупредит о пересечении встреч и выгрузит событие в календарь. Для сравнения двух периодов введите свои счётчики. Оставьте поле пустым, если данных нет.

Если в очереди появился вопрос об образовании или опыте, дополните профиль. Когда программа не нашла требований, выберите точную фразу из объявления. Нажмите **Проверить заново**. Пока сведений недостаточно, карточка остаётся без итоговой оценки и письма.

Если открыта старая карточка без источников, обновите черновик. [Руководство по проверке](docs/operations.md) описывает версии карточек и переход со старого API. Метка источника берётся из профиля. Подлинность опыта у работодателя программа не проверяет.

## Работа из терминала

После установки из корня репозитория доступны команды `hh-agent`, `hh-agent-web` и `hh-agent-mcp`.

```bash
python -m pip install -e . --no-deps
hh-agent init
hh-agent import-resume --file resume.docx --preview
```

Сверьте даты и формулировки. Чтобы заменить профиль, укажите полученное значение `revision` вместо `REVISION`.

```bash
hh-agent import-resume --file resume.docx --confirm REVISION
hh-agent check-profile --profile data/private/candidate_profile.json
hh-agent serve --with-mcp --policy config/config.local.toml --profile data/private/candidate_profile.json
```

`init` сохраняет существующие настройки. [Сравнить два резюме](docs/operations.md) без записи можно командой `hh-agent import-resume --compare-with earlier.docx --file resume.docx`, а объединить 2–3 резюме без потери ролевых слотов — командой `hh-agent merge-resumes --files cv1.docx cv2.docx --preview` ([архитектура SOTA 2026 `v1.13.0`](docs/24_SOTA_2026_FACT_LEDGER_MERGE_STAR_AND_ATS_ROUNDTRIP.md)). Исходник резюме держите вне репозитория или в `data/private/`.

Для отдельной проверки на [учебных данных](data/fixtures/) можно выполнить следующие команды.

```bash
hh-agent demo --db outputs/demo.db --review-dir outputs/demo_review
hh-agent express --vacancy-id osint_fintech_fresh
hh-agent stats --db outputs/demo.db
hh-agent verify-audit --db outputs/demo.db
hh-agent verify-consistency --db outputs/demo.db
hh-agent adapt-resume --vacancy-id osint_fintech_fresh --contact-scope email --out-html outputs/resume.html --out-docx outputs/resume.docx
hh-agent verify-ats --vacancy-id osint_fintech_fresh --contact-scope email
hh-agent coach-facts --vacancy-id osint_fintech_fresh
hh-agent plan-day --regime calm_pace
hh-agent readiness --db outputs/demo.db
hh-agent career-os --mode passive_radar --current-net-rub 240000
hh-agent import-credentials --input creds.json --preview
hh-agent career-gap --demand-weights
hh-agent export-oversight-log --db outputs/demo.db --out outputs/oversight-log.json
hh-agent a2a-handshake --morning-brief
hh-agent cloud-agent-config --platform claude-duet
hh-agent connect-agents --url http://127.0.0.1:8787/mcp --env-file .env
hh-agent backup --db outputs/demo.db --profile data/fixtures/candidate_profile.example.json --out outputs/demo_backup.zip
hh-agent verify-backup --file outputs/demo_backup.zip
```

При создании копии программа проверяет её временным восстановлением. Для [восстановления из ZIP](docs/operations.md) выберите новые пути к базе и профилю. Архив содержит личные данные, храните его отдельно от публичных файлов.

### Ежедневная копия Docker

Локальный Compose хранит до семи копий базы и профиля в отдельном томе `hh-agent-backups`. Команда `python scripts/check_runtime.py --require-backup` проверяет, что панель успешно проверила сегодняшнюю копию по UTC. [Где искать ZIP и как восстановиться](docs/operations.md#ежедневные-копии-панели).

## Что можно проверить

| Вопрос | Где посмотреть |
|---|---|
| Почему вакансия отсеяна? | Причина в выводе `demo` и [правила отбора](src/hh_agent/application/filters.py) |
| Откуда взялась фраза в резюме? | Раздел **Резюме** и поле `evidence` команды `adapt-resume`. Идентификатор `fact_id` ведёт к записи `evidence_facts` в профиле |
| Повлиял ли совет на итоговую проверку? | [Проверяющий модуль](src/hh_agent/safety/notary.py) и [границы его решения](docs/adr/ADR-001-verdict-ownership-and-notary-off-equals-on.md) |
| Сходятся ли состояния и журнал? | `verify-audit` проверяет цепочку событий, `verify-consistency` сверяет её с состояниями откликов |
| Как влияют пороги пересортировки? | [Сравнение на двух синтетических наборах](docs/evaluation.md). На 30 вакансиях из шести направлений после обновления парсера `2027-01-02` базовая сортировка дала `0,7226` (`tie_averaged_ndcg = 0,8030`), чистая пересортировка — `0,5796` (`0,6754`), смешивание 50/50 — `0,6629`, порог 5 критериев — `0,8016` (исторический до-обновления замер был `0,8613` / `0,5839` / `0,7920`). Воспроизведение через `hh-agent eval-sandbox --sweep-criteria --dataset data/fixtures/sandbox_multidomain.json`. |
| Как устроена формальная защита мандатов, holdout SHA-256 и post-application? | [Модель угроз Dolev-Yao](docs/threat_model.md), [пре-регистрация](docs/preregistration.md), [Datasheet holdout](datasheets/holdout.md), [Model Card судьи](model_cards/judge.md) и [Post-Application Completeness](docs/26_POST_APPLICATION_COMPLETENESS.md) |
| Как работают W3C VC `eddsa-jcs-2022`, эскроу контактов A2A и зарплатный торг Нэша? | Команды `hh-agent career-os`, `hh-agent a2a-handshake` и [описание протокола A2A](docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md) |

Метка источника в профиле не удостоверяет опыт кандидата. Оценка соответствия не предсказывает решение работодателя. Результаты демонстрации и симуляций получены на синтетических данных.

## Данные и интеграции

- Локальная база находится в `outputs/hh_agent.db`, карточки содержат текст письма. Рабочий профиль хранится в `data/private/candidate_profile.json`. Docker использует отдельный том.
- Настройки задаются в `config/config.local.toml` и `.env`. Сверьтесь с [примером политики](config/config.example.toml) и [переменными окружения](.env.example). Telegram и внешний провайдер модели передают данные за пределы компьютера. Маскировка контактов снижает риск раскрытия.
- Панель запускает [MCP](docs/12_MCP_AGENT_INTEGRATION.md) на `/mcp`. Все 28 инструментов доступны только для чтения. Подключайте доверенные клиенты.
- При CAPTCHA, HTTP 403, тесте или внешней форме требуется участие человека. [Условия доступа к вакансиям и ограничения](LIMITS.md) стоит проверить до подключения API.

## Разработка

Актуальный релиз `v1.21.1` (и все выпуски начиная с `v1.7.0`) публикуется через трёхэтапный процесс сборки с контрольными суммами `SHA256SUMS.txt` и подписанным происхождением SLSA Provenance v1 ([порядок проверки выпуска](docs/release.md)).

[План работ на 12 недель](docs/roadmap.md) · [Стратегия SOTA 2026–2028](docs/20_AGI_FIRST_PRINCIPLES_AND_SOTA_PLAN_2026_2028.md) · [Gemini 4 и экономия квоты](docs/22_GEMINI4_MULTI_ROLE_ORCHESTRATION_AND_TOKEN_OPTIMIZATION.md) · [Экономия токенов и логов](docs/29_TOKEN_AND_QUOTA_OPTIMIZATION_PLAYBOOK.md) · [Архитектура запуска v1.12](docs/23_SIMPLIFICATION_LAUNCH_ARCHITECTURE_AND_OPTIMIZATION.md) · [SOTA 2026 Fact Ledger v1.13](docs/24_SOTA_2026_FACT_LEDGER_MERGE_STAR_AND_ATS_ROUNDTRIP.md) · [Personal Career OS и A2A 2027](docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md) · [Готовность к 2027](docs/27_2027_REGULATORY_AND_MARKET_READINESS.md) · [SOTA-обзор открытых решений и Product Radar](docs/30_OPEN_SOURCE_AND_PRODUCT_RADAR_SOTA_2027.md) · [Синтез SOTA-практик KonkovDV](docs/31_CROSS_REPO_SOTA_SYNTHESIS_2027.md) · [Семь взглядов на архитектуру](docs/32_PRODUCT_ARCHITECTURE_REVIEW_2027.md) · [Архитектура](ARCHITECTURE.md) · [ADR](docs/adr/README.md) · [Реестр проверок](CLAIMS_REGISTRY.md) · [Вклад в проект](CONTRIBUTING.md) · [Безопасность](SECURITY.md) · [Поддержка](SUPPORT.md) · [Цитирование](CITATION.cff)
