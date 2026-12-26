---
title: "03. Алгоритмы, формулы, псевдокод и краевые случаи"
doc_id: "03"
status: active
version: "1.0.0"
last_updated: "2026-12-26"
---

[← Карта документов](README.md) · [README](../README.md) · [← 02](02_ARCHITECTURE_AND_SCHEMAS.md) · [04 →](04_MVP_ROADMAP_2027_2028.md)

# 03. Алгоритмы, формулы, псевдокод и краевые случаи

В этом документе зафиксирована точная математика и логика всех 9 алгоритмов, реализованных в [src/hh_agent/application/](../src/hh_agent/application/).

---

## 1. Query Sharding (`query_sharding.py`)

**Проблема**: жёсткий лимит глубины выдачи hh.ru API — **2 000 записей** на один запрос (`page * per_page <= 2000`). При `total_found > 2000` хвост выдачи теряется.

**Алгоритм**:
1. Если `total_found <= max_depth` (по умолчанию `2000`), возвращается текущий запрос без дробления.
2. Если временное окно `[date_from, date_to]` больше `min_window_minutes` (по умолчанию `60`), оно делится пополам:
   - `mid = date_from + (date_to - date_from) / 2`
   - Порождаются два шарда: `[date_from, mid]` и `[mid, date_to]`.
   - При наличии функции оценки `count_fn` деление выполняется рекурсивно до `count <= 2000`.
3. Если окно уже достигло минимума, а `total_found > 2000`, включается fallback-дробление по **зарплатным бакетам** (`[(None, 100k), (100k, 180k), (180k, 280k), (280k, 450k), (450k, None)]`) с сохранением `only_with_salary=false` для бакета не указанной зарплаты и дедупликацией по `vacancy_id`.
4. **Краевой случай**: `date_from`/`date_to` равны или некорректны → немедленный переход к зарплатному шардингу без бесконечной рекурсии (жёсткий предохранитель `max_recursion_depth`).

---

## 2. Tier 0 Deterministic Gate (`filters.py`)

**Цель**: бесплатно отсеять заведомо неподходящие или требующие ручного вмешательства вакансии до любых скоринговых и LLM-вызовов.

**Порядок проверок (строгий short-circuit)**:
1. `vacancy.archived == True` → `HARD_FILTERED (ARCHIVED)`.
2. `employer_name` или `employer_id` в `blacklisted_employers` (case-insensitive) → `HARD_FILTERED (BLACKLISTED_EMPLOYER)`.
3. **Дедупликация**: если `vacancy_id` уже обработан в терминальном или активном состоянии → пропуск (`SKIP_DUPLICATE`).
4. **Employer Cooldown**: если в `employer_cooldowns` есть активная запись для `employer_id` с `cooldown_until > now` → `COOLDOWN_DEFERRED` (защита от склейки спам-откликов в Talantix/Huntflow!).
5. **Зарплатный фильтр** (при `policy.min_salary_rub > 0`):
   - Конвертация `gross -> net` (`* 0.87` для RUR при `gross == True`).
   - Пересчёт только для известной валюты `RUR`/`RUB` (иные валюты в MVP пропускаются с предупреждением, чтобы не отбросить ошибочно валютные оферы).
   - Если указана верхняя граница `salary_to_net < min_salary_rub` → `HARD_FILTERED (SALARY_BELOW_MIN)`.
   - Если указан только `salary_from_net` и `salary_to` отсутствует, вакансия **не** отбрасывается (вилка может быть выше).
6. **Формат работы и регион**: если `vacancy.work_format` не входит в `policy.allowed_work_formats` (и для не-удалёнки город не совпадает с `profile.city`, если `require_city_match_for_onsite=True`) → `HARD_FILTERED (WORK_FORMAT_MISMATCH)`.
7. **Маршрутизация ручного вмешательства (НЕ отказ!)**:
   - `vacancy.has_test == True` и `policy.pause_on_test` → `PAUSED_HUMAN_ACTION (EMPLOYER_TEST_REQUIRED)`.
   - `vacancy.response_url` не пуст и `policy.pause_on_external_url` → `PAUSED_HUMAN_ACTION (EXTERNAL_RESPONSE_URL)`.

---

## 3. Tier 1 Fast Local Hybrid Scorer (`scoring.py`)

**Цель**: дешёвый локальный пре-ранкер (точка будущей замены на Cross-Encoder 2027), отсеивающий ~75–85% нерелевантных вакансий **до вызова LLM**.

### 3.1. Технический токенизатор и синонимы
Обычный regex `\w+` ломает критичные IT-термины (`C++` → `c`, `C#` → `c`, `CI/CD` → `ci`/`cd`, `RNA-seq` → `rna`/`seq`). Наш `tokenize_tech(text)` сохраняет:
- `c++`, `c#`, `f#`, `ci/cd`, `rna-seq`, `node.js`, `vue.js`, `.net`, `a/b`, составные дефисные термины.
- Канонизация через двуязычный словарь `SYNONYM_MAP`: `питон/python3 → python`, `докер → docker`, `постгрес/postgres → postgresql`, `кубер/кубернетес/k8s → kubernetes`, `баш/shell → bash`, `линукс → linux`, `гит → git`, `фастапи → fastapi`, `джанго → django`, `биоинформатика/биоинформатик → bioinfo`, `пайплайн/пайплайны → pipeline`, `микросервисы → microservice`, `кластер/slurm → cluster/slurm`, `алгоритмы → algorithm` и др.

### 3.2. Взвешенная формула
$$S_{\text{tier1}} = 0.35 \cdot S_{\text{skills}} + 0.25 \cdot S_{\text{text}} + 0.15 \cdot S_{\text{fresh}} + 0.15 \cdot S_{\text{salary}} + 0.10 \cdot S_{\text{loc}}$$

- $S_{\text{skills}}$: доля совпавших `key_skills` вакансии с канонизированным пулом навыков кандидата (если `key_skills` пуст, считается по токенам заголовка).
- $S_{\text{text}}$: гибрид Recall-покрытия уникальных тех-токенов описания/заголовка и Jaccard/TF-пересечения (плюс буст за совпадение заголовка вакансии с заголовком одного из `ResumeSlot`).
- $S_{\text{fresh}} = \exp(-\text{age\_days} / 14.0)$ (свежая вакансия 0–3 дня получает `0.81–1.00`, месячная — `0.12`).
- $S_{\text{salary}}$: `1.0`, если верхняя граница ≥ цели или не указана и не конфликтует; линейная интерполяция при частичном пересечении.
- $S_{\text{loc}}$: `1.0` для удалёнки или совпадения города, `0.6` для гибрида/смешанного варианта.

---

## 4. Resume-Slot Selector (`scoring.py`)

Зеркально учитывает **ML-штраф hh.ru за размытие профиля** (читатель №3) и **профессиональные роли** (читатель №6).

Для каждого `ResumeSlot` из Единого профиля считается:
$$S_{\text{slot}} = R_{\text{match}} - \lambda \cdot D_{\text{dilution}} + B_{\text{role}} + B_{\text{title}} + B_{\text{fresh}}$$

где:
- $R_{\text{match}}$ — доля навыков и токенов вакансии, покрытых только `EvidenceFact` и `key_skills` данного слота.
- $D_{\text{dilution}} = \frac{|K_{\text{slot}} \setminus K_{\text{vacancy\_context}}|}{|K_{\text{slot}}|}$ — доля «лишних» навыков резюме, размывающих отклик ($\lambda = 0.20$).
- $B_{\text{role}} = +0.12$ при совпадении `professional_role` вакансии и слота.
- $B_{\text{title}} = +0.15 \cdot \text{overlap}(\text{title}_{\text{vac}}, \text{title}_{\text{slot}})$.
- $B_{\text{fresh}} = +0.05$, если резюме обновлено не позже 42 дней назад (входит в окно платной выборки).

---

## 5. Tier 2 Mirror HH-Judge (`mirror_judge.py`)

Точно воспроизводит публично описанную механику ИИ-помощника hh.ru и 10 рубрик судьи.

### 5.1. Этапы
1. **Извлечение критериев** (`VacancyRequirement`): обязательные (`is_mandatory=True`), желательные (`False`), пороговые (`is_cutoff=True` — стаж в годах, образование, очный формат/город), составные (`is_compound=True`, `sub_parts`).
2. **Оценка каждого критерия** относительно фактов выбранного `ResumeSlot` (`EvidenceFact` с дословным текстом):
   - `YES` (`1.0`), `PARTIALLY` (`0.45`), `NO` (`0.0`).
   - Для `YES`/`PARTIALLY` **обязаны** присутствовать непустые `cited_fact_ids` и подстрока `verbatim_quote`, реально найденная в тексте `EvidenceFact`.
3. **Детерминированный скор в Python-коде** (LLM **не** считает баллы!):
   $$S_{\text{det}} = \frac{\sum_{i} w_i \cdot v_i}{\sum_{i} w_i}, \quad w_i = \begin{cases} 2.0 & \text{mandatory} \\ 1.0 & \text{desirable} \end{cases}, \quad v_i \in \{1.0, 0.45, 0.0\}$$
4. **Правило `cutoff`-вето**:
   - Если существует хотя бы один критерий с `is_mandatory=True`, `is_cutoff=True` и `verdict == NO` → `cutoff_failed = True`, итоговый бакет **принудительно** понижается до `SKIP` (независимо от высокого `S_det` по остальным пунктам!).
5. **Классификация бакетов**:
   - `cutoff_failed == True` → `SKIP`
   - `S_det >= strong_fit_threshold (0.75)` и `mandatory_pass_ratio >= 0.70` → `STRONG_FIT`
   - `S_det >= consider_threshold (0.55)` → `CONSIDER`
   - иначе → `SKIP`
6. **Самоаудит по рубрикам hh.ru**:
   - `precision`: если вердикт `YES`/`PARTIALLY`, но цитата не найдена дословно в `exact_claim` → принудительный downgrade до `NO` + предупреждение `PRECISION_UNGROUNDED_QUOTE`.
   - `classification`: если цитата содержит слабые глаголы (`участвовал`, `помогал`, `знаком`, `присутствовал`, `наблюдал`) без сильного глагола действия → предупреждение `CLASSIFICATION_WEAK_VERB`.
   - `logic`: если составной критерий (`AND`) получил `YES`, но одна из `sub_parts` не покрыта → предупреждение `LOGIC_PARTIAL_COMPOUND` + downgrade до `PARTIALLY`.
   - `attribution`: если у цитируемого факта пусто поле `personal_role` → предупреждение `ATTRIBUTION_MISSING_ROLE`.
   - `cutoff`: явная фиксация порогового вето.
7. **Проактивный Chat Kit**: все критерии с вердиктом `PARTIALLY` попадают в `proactive_chat_gaps` — заготовку ответов на случай уточняющего вопроса от ИИ-помощника hh.ru в чате.
8. **Саммари**: строго ограничивается ≤ **50 словами** (как в проде hh.ru).

---

## 6. Anti-Slop Cover Letter Generator + 4-ступенчатый линтер (`cover_letter.py`)

**Структура письма**:
1. Короткое адресное приветствие с указанием роли/компании (без лести).
2. 2–3 доказанных совпадения из `JudgeReport` с опорой на `EvidenceFact` (конкретные глаголы действия + цифры, без копирования формулировок JD).
3. При наличии `PARTIALLY` — честное указание зоны роста/близкого опыта без приписывания отсутствующих навыков.
4. Спокойное приглашение к короткому техническому диалогу.

**4 детерминированные проверки `AntiSlopLinter`**:
1. **AI-Slop словарь**: блокирует штампы (`«с огромным интересом ознакомился»`, `«уникальная синергия»`, `«динамично развивающаяся»`, `«командный игрок»`, `«стрессоустойчивый»`, `«буду рад внести вклад»`, `«я — идеальный кандидат»`, `«нацелен на результат»` и др.).
2. **Детектор копипасты JD (4-gram Jaccard / Overlap)**:
   $$\text{Overlap}_4 = \frac{|\text{ngrams}_4(\text{letter}) \cap \text{ngrams}_4(\text{jd})|}{\max(1, |\text{ngrams}_4(\text{letter})|)}$$
   Если $\text{Overlap}_4 > \text{policy.max\_jd\_ngram\_overlap}$ (по умолчанию `0.28`) → `passed = False`.
3. **Truth-Grounding проверка**: из письма извлекаются все известные технические термины из канонического словаря/списка технологий (`KNOWN_TECH_TERMS`); каждый термин обязан присутствовать в фактах/навыках кандидата (`CandidateProfile`), иначе попадает в `ungrounded_skills` и `passed = False`.
4. **Длина**: `cover_letter_min_chars <= len(letter) <= cover_letter_max_chars` (по умолчанию `250..1100` символов — читается рекрутером за 6–8 секунд).

---

## 7. Employer AI-Chat Co-Pilot (`chat_copilot.py`)

1. **Детектор эскалации (чувствительные темы)**: вопросы про зарплату/ожидания/торг, дату выхода, гражданство/медицину/юридические обязательства, тестовое задание, график вне политики → **немедленно** `needs_human_escalation = True`, `sla_minutes = 60` (черновик не генерируется автоматически).
2. **Поиск подтверждающих фактов**: токенизация вопроса → скоринг каждого `EvidenceFact` по пересечению канонических токенов и навыков → отбор top-2 фактов с релевантностью `>= threshold`.
3. **Запрет галлюцинаций**: если подходящих фактов нет → `needs_human_escalation = True` (`NO_VERIFIED_FACT_FOUND`).
4. **Формирование ответа**: короткий самодостаточный абзац от первого лица на базе дословного `exact_claim` + `personal_role`, без слов «это/там/см. выше», чтобы ИИ-помощник hh.ru мог **процитировать его дословно** и перевести критерий из `partially` в `yes`. Рекомендуемый SLA: **15 минут**.

---

## 8. Freshness Scheduler & Unified Profile Auditor (`freshness.py`)

### 8.1. `ResumeFreshnessScheduler`
- Минимальный интервал бесплатного поднятия: **4 часа**.
- Пиковые окна активности рекрутеров (МСК): `09:30–11:30` и `14:00–16:00` (будни).
- Контроль окна платной выборки: warning при `age_days >= 35`, critical при `age_days >= 42` (резюме выпадает из выборки до 1 200 резюме!).

### 8.2. `UnifiedProfileAuditor` (6 правил по устройству Единого профиля hh.ru)
1. `FRESHNESS_AT_RISK` / `FRESHNESS_EXPIRED` (> 35 / > 42 дней без обновления).
2. `MULTIPLE_OPEN_DIVERSE_ROLES` — 2+ резюме с `visible_to_all=True` и разными `professional_role` (красный флаг для рекрутера, который видит все открытые резюме).
3. `MULTI_ROLE_TITLE` — несколько ролей в одном заголовке (`/`, `|`, `,` с несвязанными словами).
4. `WEAK_VERB_CLASSIFICATION` — слабые глаголы (`участвовал`, `помогал`, `знаком`) в `EvidenceFact`.
5. `SHARED_EXPERIENCE_VARIANT` — один `variant_id` используется в нескольких `ResumeSlot` с разными `professional_role` (риск кросс-мутации в Едином профиле с августа 2026!).
6. `MISSING_VERIFIED_SKILLS` — отсутствие подтверждённых навыков уровня `hh_test` / `gosuslugi_skill`.

---

## 9. Offline Sandbox Evaluation Harness (`sandbox_eval.py`)

Реализует подход hh team со слайдов 10–15 на стороне соискателя: сравнение конфигураций `baseline` vs `tuned` на одной и той же размеченной выборке вакансий (`sandbox_dataset.json`).

- Целевые метки (ground truth utility): `invited = 1.0`, `considered = 0.5`, `rejected = 0.1`, `irrelevant = 0.0`.
- **`Q@K`**:
  $$Q@K = \frac{1}{K} \sum_{i=1}^{K} u_{(i)}$$
  где вакансии отсортированы по предсказанному скору конфигурации; если отобрано меньше $K$, пустые позиции дают `0`.
- **`Precision@K`**: доля релевантных (`invited` или `considered`) среди top-K отобранных.
- **`Recall@K`**: доля найденных среди всех релевантных в датасете.
- **`LLMTokenSavingsRatio`**: доля вакансий, корректно отсеянных на `Tier 0 + Tier 1` без вызова LLM-судьи.
- Попарная дельта: `Δ = metric(tuned) - metric(baseline)`.

---

## 10. Runtime Safety Harness (v0.2.0 — механики `hh-pilot` / `hh-ai-agent` / `hh-apply-assistant`)

1. **Двойная защита отправки (`_send_guarded`)**:
   - Режимы: `dry_run` (только превью) → `approval` (очередь подтверждения) → `auto`.
   - Автоматическая отправка невозможна, пока одновременно не выполнены **три условия**: `enable_real_apply = true`, `auto_apply_enabled = true`, `deterministic_score >= auto_min_score`.
2. **Инвариант неопределённого исхода (`UNCERTAIN`)**:
   - При сетевом обрыве/таймауте после `POST` система не знает, создался ли отклик на стороне hh.ru.
   - `UncertainSubmissionError` немедленно: переводит запись в `UNCERTAIN` (`counts_toward_limit = 1`), списывает слот в `RollingDailyLimiter`, ставит `Employer Cooldown`, помечает `seen` (TTL 30 дней), добавляет задачу проверки в `manual_queue`, открывает `CircuitBreaker` и выставляет `stop_cycle = True`.
3. **Трёхсостоятельный `CircuitBreaker`**:
   - `CLOSED` → `OPEN` после `failure_threshold` обычных ошибок подряд **или** немедленно после 1 `record_uncertain()`.
   - `OPEN` → `HALF_OPEN` после `reset_after_sec`; одна успешная попытка возвращает `CLOSED`, повторная ошибка вновь открывает `OPEN`.
4. **Скользящее 24-часовое окно (`RollingDailyLimiter`) + `BatchLimiter` + `WorkWindow`**:
   - Лимит считается за последние `86 400` секунд (не по полуночи) и восстанавливается из SQLite после рестарта процесса.
5. **Эскалация пауз `ChallengeCooldown` (12-часовое окно)**:
   - `0` событий → `×1.0`; `1` событие (`429`/CAPTCHA) → `×1.5`; `2+` событий → `×2.0` + немедленная остановка цикла.
6. **Детерминированный `PacingController`**:
   - Не вызывает `time.sleep()` напрямую; возвращает длительность паузы (базовая 3.5–6.5 с, редкая длинная 14–36 с, микро-отдых каждые 25–40 вакансий, длинный отдых 3–5 мин после 10–12 откликов), умноженную на `ChallengeCooldown`. Спит вызывающий `CycleRunner` через инъектируемый `sleeper`.
7. **Двухуровневый TTL-кэш `seen`**: 30 дней для отправленных/очереди/`UNCERTAIN`, 7 дней для отфильтрованных (`HARD_FILTERED`/`TIER1_REJECTED`/`JUDGE_REJECTED`).
8. **Кроссплатформенный `instance_lock`**: `msvcrt.locking` (Windows) / `fcntl.flock` (POSIX) гарантирует строго один экземпляр процесса.

---

## 11. Терпимый JSON-парсер LLM и проверка №5 линтера

1. **`extract_json_object(raw, required_keys)`** ([llm_providers.py](../src/hh_agent/infrastructure/llm_providers.py)): использует `json.JSONDecoder().raw_decode` для безопасного извлечения первого валидного JSON-объекта из markdown/прозы, при неудаче выбрасывает `LLMParseError`.
2. **Anti-Slop проверка №5** ([cover_letter.py](../src/hh_agent/application/cover_letter.py)): блокирует любые незаполненные плейсхолдеры вида `{vacancy_title}` / `{company}` (`UNFILLED_PLACEHOLDER`) и любые нераскрытые PII-токены вида `[PII_NAME_1]` (`PII_TOKEN_LEAK`).
