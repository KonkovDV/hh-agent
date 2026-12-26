---
title: "06. Интернет-OSINT, SOTA-алгоритмы и Мастер-план 2027"
doc_id: "06"
status: active
version: "1.0.0"
last_updated: "2026-12-26"
---

[← Карта документов](README.md) · [README](../README.md) · [← 05](05_AUDIT_REDTEAM_MURDER_BOARD.md) · [07 →](07_PRECISION_FIRST_STRATEGY_2026_2028.md)

# 06. Интернет-OSINT, SOTA-алгоритмы и Мастер-план 2027 (`hh-agent v0.4.0`)

> Синтез веб-OSINT (декабрь 2026), корпоративного блога `hh.ru` на Habr, аналитики ATS (`Talantix`, `Huntflow`, `Potok`, `Skillaz`), исследований ArXiv 2025–2026 (`BM25 + RRF`, `LLM-as-a-Judge Consistency-Bias Paradox`, `Isotonic Calibration / PAVA`), анализа группы открытых вакансий одного работодателя и архитектур 2027 (`Thompson Sampling`, `MCP`, `A2A`, `W3C Verifiable Credentials 2.0`).

---

## 1. Макро-OSINT рынка труда IT РФ (конец 2026 → 2027)

| Показатель / факт | Значение (OSINT, дек. 2026) | Стратегический вывод для `hh-agent` в 2027 |
|---|---|---|
| **`hh.индекс` в IT** | **26–32.6** резюме на 1 вакансию (норма прошлых лет 4–7; общий рынок ~8.5–9.6) | Массовый спам-отклик математически мёртв. Выигрывают **Tier S Sniper** (OSINT + точное совпадение) и **окно первой волны (0–24ч)**. |
| **Динамика вакансий / резюме** | Вакансий **−30–34% г/г**, резюме **+10–12% г/г**; >60% компаний нанимают на замену/точечно | Требуется адаптивное перераспределение усилий по **Expected Value (`EV`)**, а не равномерный обстрел всего списка. |
| **Срок поиска / зарплаты** | Поиск **3–6 мес.**; рост предлагаемых IT-зарплат замедлился до **+4% г/г** (медиана ~190–195 тыс. ₽) | Встроен точный **5-ступенчатый НДФЛ (НК РФ ст. 224)** и долгосрочный трекер конверсии воронки (`bandit_arms` + `state_events`). |
| **Ghost Jobs (Greenhouse / Ashby / Revelio Labs)** | **18–22%** квартальных вакансий — фантомные (замороженные бюджеты, «вечный пул», `hires/postings < 0.5`) | Одного фильтра по возрасту (`> 30 дн.`) мало: нужно отличать **`GHOST_RISK`** от **`CHRONIC_NICHE_DEFICIT`** (реального дефицита редких инженеров)! |
| **Сторонние автоотклики (`OfferStream`, `XAGO`, `НейроКарьера`)** | Сотни тысяч автооткликов → встречные анти-бот фильтры работодателей и риск заморозки/верификации | Никакого обхода защиты/cookie-спама. Только **HITL Assisted Co-Pilot**, честный `HH-User-Agent`, `PalermoVetoGate` и `AntiSlopLinter`. |
| **Блог `hh.ru` на Habr (2025–2026)** | On-prem vLLM/SGLang, KV-кэш, правило **«лучший запрос к LLM — не отправленный»**; план дистилляции судьи в Cross-Encoder в 2027 | Внедрён content-hash **`llm_cache`** в SQLite + каскад `Tier 0 → BM25+RRF → Tier 1 → Mirror Judge` (с точкой замены `Tier 1` на Cross-Encoder). |
| **ATS (`Talantix`, `Huntflow`, `Potok`, `Skillaz`)** | Стоп-фильтры → ИИ-скоринг → реактивация базы → консенсус **«ИИ сортирует, отказывает человек»** | `Employer Cooldown` (14 дней), отсутствие размытия профиля (`ResumeSlotSelector`), честный `VerificationLevel`. |

---

## 2. Суть и смысл работы в 2027 году: Two-Speed Adaptive Career Intelligence

Главный вывод OSINT: **в 2027 году нельзя строить систему как «автокликер»**. Единственная работающая архитектура — **двухскоростная адаптивная система разведки и откликов**:

```mermaid
flowchart TD
    SRC["Вакансии + Соседние роли employer_id + ИНН"] --> OSINT["EmployerOSINTEngine (inferred_infra, hidden_constraints, Ghost vs Chronic Deficit)"]
    OSINT --> RRF["BM25CorpusScorer + 4-Signal RRF (k=60)"]
    RRF --> T0["Tier 0 Gate (ReDoS regex, Cooldown, Progress. NDFL, has_test/URL)"]
    T0 --> T1["Tier 1 Scorer (NegEx, Homoglyphs, Seniority, Additive Contributions)"]
    T1 --> JUDGE["MirrorHHJudge (Canonical Order / Position-Bias Fix, OWASP LLM01, Verification Lift, PAVA Calibration)"]
    JUDGE --> BANDIT["ThompsonSamplingRouter (resume_id x letter_style)"]
    BANDIT --> CL["CoverLetterGenerator (3 стиля + LLM Cache) + 5-check Anti-Slop"]
    CL --> VETO["PalermoVetoGate (Independent Red-Team Veto)"]
    VETO --> HITL["HITL Review Queue (MD + JSON + NotChecked + A2A/W3C VC)"]
    HITL --> FEEDBACK["Фактические исходы воронки (INVITED / CHAT / VIEWED / REJECTED)"]
    FEEDBACK --> BANDIT
    FEEDBACK --> JUDGE
```

1. **Поток `TIER_S_SNIPER` (ручной снайперский выстрел с OSINT)**: редкие/стратегические роли (`CHRONIC_NICHE_DEFICIT` или высокий `EV` с обязательным тестом, который **отсекает 90% спам-ботов**!). Здесь `EmployerOSINTEngine` даёт `sniper_brief`: скрытый стек из DevOps/Data-вакансий компании, скрытые ограничения (гражданство, закрытый контур) и валидность ИНН.
2. **Поток `TIER_A_PRECISION` / `TIER_B_EXPLORE` (адаптивный калиброванный контур)**: `BM25 + RRF` выводит наверх лучшие и самые свежие вакансии (окно 0–24ч), `MirrorHHJudge` с **PAVA-калибровкой** оценивает `P(invite | score)` и сигнализирует о пограничной зоне (`abstain_borderline`), `ThompsonSamplingRouter` учится на реальных ответах рекрутеров, какие связки `(resume_id, letter_style)` дают максимальную конверсию!
3. **Поток `TIER_C_SKIP` (`GHOST_RISK`)**: «кадровый резерв», пулы резюме и одиночные старые роли без зарплаты отбрасываются до траты времени человека и токенов.

---

## 3. Математика 5 новых алгоритмов `hh-agent v0.4.0`

### 3.1. Okapi BM25 + 4-сигнальный Reciprocal Rank Fusion ([rrf_ranker.py](../src/hh_agent/application/rrf_ranker.py))
- Okapi BM25 ($k_1 = 1.5, b = 0.75$) автоматически поднимает вес редких высокосигнальных навыков (`CWL`, `WGS`, `Slurm`, `FastAPI`), в отличие от плоского подсчёта ключевых слов.
- `RRF` объединяет 4 ортогональных канала (`bm25`, `skill_role`, `first_wave`, `comp_health`) без ручной подгонки масштабов:
  $$\text{RRF}(v) = \sum_{m \in M} \frac{w_m}{k + \text{rank}_m(v)}, \quad k = 60$$

### 3.2. Isotonic Calibration (PAVA) + Selective Abstention ([calibration.py](../src/hh_agent/application/calibration.py))
- Исследования ArXiv 2025–2026 (*Consistency-Bias Paradox*): LLM-судьи имеют высокую воспроизводимость ($>0.95$), но страдают от **position bias** и **переуверенности**.
- В `MirrorHHJudge` внедрена каноническая сортировка требований `(not is_mandatory, not is_cutoff, criterion_id)` (устраняет position bias).
- `IsotonicCalibrator` реализует **Pool Adjacent Violators Algorithm (PAVA)** → монотонное отображение `score → P(invite | score)` + расчёт **Brier Score** и **ECE (5 бинов)** + флаг **`abstain_borderline`** для зоны `0.35 <= P <= 0.55`.

### 3.3. Thompson Sampling Contextual Router ([bandit.py](../src/hh_agent/application/bandit.py))
- Каждая рука = `(resume_id, letter_style)` (`direct_tech_bullets`, `osint_problem_fit`, `concise_star`) с распределением `Beta(alpha, beta)`.
- Выбор: $\theta_a \sim \text{Beta}(\alpha_a, \beta_a)$, побеждает $\arg\max_a \theta_a$.
- Обновление по реальной воронке: `INVITED: +1.0 α`, `CHAT_AI_FOLLOWUP: +0.4 α`, `VIEWED: +0.15 α`, `REJECTED: +1.0 β`. Состояние персистируется в SQLite (`bandit_arms`).

### 3.4. Neighbor-Vacancy Employer OSINT ([employer_osint.py](../src/hh_agent/application/employer_osint.py))
- Методика анализа группы открытых вакансий одного работодателя:
  - `inferred_infra_stack = terms(sibling_vacancies) − terms(target_vacancy)`.
  - `hidden_constraints`: извлечение требований гражданства, закрытого контура, брони, испытательного срока, политики чата.
  - `inn_valid`: оффлайн-проверка контрольной суммы ИНН по алгоритму ФНС ([inn.py](../src/hh_agent/domain/inn.py)).
  - Различение `GHOST_RISK` vs `CHRONIC_NICHE_DEFICIT` vs `ACTIVE_FRESH`.

### 3.5. Content-Hash LLM Cache & 2027 Протоколы ([protocol_2027.py](../src/hh_agent/interfaces/protocol_2027.py))
- Таблица `llm_cache` в SQLite с ключом `SHA256(model | system | redacted_user)` и TTL.
- **`build_a2a_agent_card`**: zero-PII 2027 Agent Card (`capabilities`, `protocols`, `verifiedSkills`, `humanInTheLoop: true`; ни одного ФИО, email, телефона или Telegram).
- **`build_vc_claim_bundle`**: W3C Verifiable Credentials 2.0 с RFC 8785-совместимым каноническим JSON и SHA-256 `claimDigest` (только подтверждённые уровни `etk_verified`, `gosuslugi_skill`, `hh_test`, `github_public`).

---

## 4. Поквартальная дорожная карта на 2027 год

| Квартал | Цель | Ключевые внедрения | Измеримый KPI | Стоп-критерий |
|---|---|---|---|---|
| **Q1 2027** | Боевой личный пилот | Подключить GigaChat / YandexGPT / Ollama через `RU_LLM_ALLOWLIST_HOSTS`, Telegram approval UI (`permit_token`), личные `data/private/candidate_profile.json`, еженедельный OSINT-срез работодателей | 100+ целевых откликов, конверсия в приглашение **≥ 7–10%**, время ответа в ИИ-чате **≤ 15 мин** | 0 блокировок, 0 галлюцинаций, 0 утечек ПДн |
| **Q2 2027** | Калибровка и бандиты | Запустить `IsotonicCalibrator` на реальных исходах `INVITED`/`REJECTED`, включить `ThompsonSamplingRouter` на 3 стилях писем, регулярный `SandboxEvaluator` (`nDCG@K`, 95% CI, `p < 0.05`) | Снижение Brier Score на ≥ 15%, рост конверсии топ-руки бандита ≥ +2 п.п. | Не промотировать новые веса при `promotion_approved=False` |
| **Q3 2027** | Дистилляция (как план hh.ru 2027) | Заменить эвристический `Tier 1` на локальный **Cross-Encoder / LightGBM LambdaRank** (паттерн `hh-but-it-works/train_ltr.py`), перенос на PostgreSQL (`SKIP LOCKED`) | Экономия вызовов LLM **≥ 85–90%**, задержка оценки < 50 мс/вакансия | Обязательное превосходство над `Tier 1` в оффлайн-песочнице |
| **Q4 2027** | Экосистема 2027–2028 | Полноценный **MCP + A2A** шлюз с подписью `Ed25519` для `W3C VC 2.0` (`eddsa-jcs-2022`, по `KonkovDV/fsp-talent` ADR 0007), мультиплатформенность (Хабр Карьера, прямые ATS-порталы) | Автоматический zero-PII handshake с совместимыми ATS и карьерными агентами | Только при подтверждённом согласии пользователя на раскрытие контактов |
