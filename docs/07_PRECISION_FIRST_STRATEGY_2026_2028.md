---
title: "07. Precision-First стратегия откликов на hh.ru (2026–2028)"
doc_id: "07"
status: active
version: "1.0.0"
last_updated: "2026-12-26"
---

[← Карта документов](README.md) · [README](../README.md) · [← 06](06_OSINT_SOTA_2027_MASTERPLAN.md) · [08 →](08_KONKOVDV_SOTA_INTEGRATION.md)

# Precision-First стратегия откликов на hh.ru (2026–2028)

Этот документ формализует вывод: **«в 2026–2028 выигрывает precision-first стратегия (10–25 высокорелевантных адресных откликов в день вместо 200 слепых)»** — не как лозунг, а как задачу теории решений с измеримыми ограничениями, формулами и кодом ([precision_strategy.py](../src/hh_agent/application/precision_strategy.py)).

---

## 1. Разрешение наивного парадокса (почему 200 × 3.1% ≠ победа)

На первый взгляд простая арифметика возражает против precision-first:

- Слепой спам: `200 × 3.1% = 6.2` сырых приглашений/день.
- Адресный поиск: `15 × 7.3% = 1.1` приглашений/день.

Ошибка этого сравнения в **четырёх скрытых нелинейностях** рынка hh.ru 2026–2028 (`hh.index` 26–32.6, доля ghost-вакансий 18–22%, нейро-скрининг 2M+ откликов/мес, 90–180-дневная память работодательских ATS `Talantix`/`Huntflow`):

1. **Конечный поток релевантных вакансий $M_{\text{rel}}$.** Вероятность попадания падает экспоненциально с рангом внутри дня:
   $$p_{(i)} = \min\Big(0.35,\; \mu_{\pi} \cdot \big(p_{\max} e^{-i / M_{\text{rel}}} + \varepsilon_{\text{spam}}\big)\Big)$$
   Вакансии с рангом $i \gg M_{\text{rel}}$ дают в основном нерелевантные/массовые приглашения и токсичные отказы.
2. **Риск потери аккаунта (функция выживания).** При ежедневной интенсивности $N$ с дневной интенсивностью инцидентов $\lambda(N)$ вероятность дожить без ограничений до дня $T$:
   $$S(N, T) = \exp\big(-T \cdot \lambda(N)\big), \qquad \mathbb{E}[T_{\text{active}}] = \frac{1 - S(N, T)}{\lambda(N)}$$
3. **Узкое горлышко интервью и ИИ-чата (SLA < 15 мин).** Кандидат не может качественно проходить больше `~6–7` собеседований в неделю (`daily_interview_cap = 1.2/день`) и мгновенно отвечать в десятках чатов `hasAiAssistantProperty`. Избыток сырых приглашений обрушивает посещаемость и конверсию в оффер.
4. **Выгорание базы работодателей в ATS.** Каждый нерелевантный отклик ($\text{fit} < 0.45$) фиксируется в истории компании (`Talantix` / `Huntflow` / `Potok`) и снижает шансы на будущие целевые позиции в той же компании на 90–180 дней.

Полная целевая функция полезности, реализованная в `StrategySimulator`:

$$U(\pi, N) = 100 \cdot \mathbb{E}[\text{Offers}_{\text{quality}}] - 0.14 \cdot \text{BurnedEmployers} - 0.22 \cdot \text{HumanHours} + 12 \cdot S(N, T)$$

где вероятность качественного оффера после приглашения зависит от точности мэтча и глубины подготовки:

$$P(\text{Offer}_{\text{quality}} \mid \text{Invite}, i) = 0.065 \cdot \omega_{\pi} \cdot \big(0.20 + 0.80 \cdot e^{-i / M_{\text{rel}}}\big)$$

---

## 2. Воспроизводимые результаты симуляции (горизонт 60 дней, `p_max = 0.14`)

### 2.1 Основной IT-рынок (`M_rel = 18` релевантных вакансий/день)

Команда:

```powershell
$env:PYTHONPATH="src"; python -m hh_agent simulate-strategy --days 60 --supply 18
```

Фактический вывод CLI:

| Стратегия | N/д | Откликов за активные дни | InvRaw | InvAtt | Rate | Offers | Survival | Burned ATS | Hours | `U(pi, N)` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`precision_first_18`** | **18** | **1054** | **109.8** | **68.2** | **10.4%** | **3.982** | **95.3%** | **14.8** | **109.1** | **383.61** |
| `pure_sniper_3` | 3 | 179 | 30.4 | 30.4 | 17.0% | 2.563 | 99.4% | 0.0 | 55.1 | 256.11 |
| `semi_filtered_60` | 60 | 2981 | 118.4 | 48.9 | 4.0% | 1.514 | 67.7% | 405.7 | 111.2 | 78.25 |
| `blind_spray_200` | 200 | 6662 | 135.1 | 24.8 | 2.0% | 0.353 | 26.7% | 420.0 | 71.9 | **-36.06** |

> **Главный факт:** даже с учётом риска блокировки `blind_spray_200` действительно набирает **больше сырых приглашений** (`135.1` > `109.8`) — это и порождает иллюзию выгодности спама. Но по **качественным офферам** `precision_first_18` обходит его в **11.3 раза** (`3.982` против `0.353`), сохраняя аккаунт с вероятностью `95.3%` вместо `26.7%` и выжигая в **28 раз меньше** работодателей (`14.8` против `420.0`).

### 2.2 Узкая ниша (`M_rel = 3` релевантные вакансии/день)

Команда:

```powershell
$env:PYTHONPATH="src"; python -m hh_agent simulate-strategy --days 60 --supply 3
```

Фактический вывод CLI:

| Стратегия | N/д | Откликов за активные дни | InvRaw | InvAtt | Rate | Offers | Survival | Burned ATS | Hours | `U(pi, N)` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`pure_sniper_3`** | **3** | **179** | **23.9** | **23.9** | **13.4%** | **1.757** | **99.4%** | **0.0** | **50.1** | **176.57** |
| `precision_first_18` | 18 | 1054 | 34.7 | 33.6 | 3.3% | 1.667 | 95.3% | 342.7 | 83.2 | 111.88 |
| `semi_filtered_60` | 60 | 2981 | 38.7 | 31.7 | 1.3% | 0.758 | 67.7% | 419.3 | 98.3 | 3.64 |
| `blind_spray_200` | 200 | 6662 | 94.5 | 24.8 | 1.4% | 0.230 | 26.7% | 420.0 | 71.9 | **-48.40** |

> **Честная граница тезиса:** формула «10–25/день» оптимальна только при `M_rel ≈ 10–25` (массовый IT-стек: Python/Go/Java/Frontend/Data). В редкой нише (`M_rel ≤ 5`, например биоинформатика + системная инженерия) **выигрывает `NICHE_SNIPER` (2–6/день)**, потому что попытка «добрать 18» начинает жечь нерелевантных работодателей (`342.7` против `0.0`).

---

## 3. Матрица 4 режимов и правила переключения

Реализована в `REGIME_PRESETS` (`SearchRegime`):

| Режим | Диапазон/день | Доли S / A / B | Порог `min_marginal_ev` | Лимит интервью/нед | Лимит pending HITL | Когда включать |
|---|---:|---:|---:|---:|---:|---|
| **`NICHE_SNIPER`** | 2–6 | 50% / 40% / 10% | `0.35` | 5 | 8 | Редкий стек (`M_rel ≤ 6`), гос/НИИ/R&D, много `CHRONIC_NICHE_DEFICIT` |
| **`CORE_PRECISION`** | 10–25 | 15% / 65% / 20% | `0.25` | 7 | 12 | Базовый режим IT-рынка 2026–2028 |
| **`COLD_START_EXPLORE`** | 20–45 | 10% / 55% / 35% | `0.18` | 10 | 18 | Первые 10–14 дней (калибровка `ThompsonSamplingRouter` и гипотез ролей) |
| **`PASSIVE_UPGRADE`** | 1–5 | 70% / 30% / 0% | `0.55` | 3 | 5 | Текущая работа есть; интересны только редкие роли высокого EV |

**Правила переходов между режимами:**
- `COLD_START_EXPLORE` → `CORE_PRECISION`: после накопления `≥ 100` отправок и стабильного разброса рук Thompson Sampling (или спустя 14 дней).
- `CORE_PRECISION` → `NICHE_SNIPER`: если медиана найденных валидных вакансий после Tier 0 + Tier 1 + OSINT составляет `< 8/день` за 7 дней подряд.
- Любой режим → `PASSIVE_UPGRADE`: после получения оффера или при целевом росте компенсации `+30%+`.
- Любой режим → **Пауза (`pause_sending`)**: при срабатывании `LOW_VIEW_TO_INVITE_PAUSE_AND_AUDIT`.

---

## 4. Четыре динамических правила остановки дня и контур обратной связи

Вместо жёсткого «обязательно отправить 25» `PrecisionPortfolioPlanner` останавливает день, как только срабатывает **первое** из 4 правил:

1. **`DAILY_QUOTA_REACHED`** — достигнут потолок `daily_max` выбранного режима.
2. **`MARGINAL_EV_CUTOFF`** — все оставшиеся вакансии имеют `marginal_ev < spec.min_marginal_ev` (добирать мусор ради цифры запрещено).
3. **`INTERVIEW_BANDWIDTH_SATURATED`** — `active_interviews_week >= spec.weekly_interview_capacity`: квота сжимается до `≤ 2` и разрешён **только `TIER_S_SNIPER`**.
4. **`REVIEW_QUEUE_BACKPRESSURE`** — `active_pending_reviews >= spec.max_active_pending_reviews`: генерация новых черновиков полностью останавливается, пока человек не разберёт очередь HITL.

Формула маржинальной полезности кандидата на вакансию:

$$\text{marginal\_ev} = p_{\text{fit}} \cdot f_{\text{salary}} \cdot h_{\text{employer}} \cdot b_{\text{wave}} - c_{\text{effort}} - r_{\text{burn}}$$

где $b_{\text{wave}} = 1.15$ для первой волны (`≤ 12 ч`), $1.06$ для свежих (`≤ 48 ч`), $1.04$ для `CHRONIC_NICHE_DEFICIT`, $c_{\text{effort}} \in \{0.04, 0.06, 0.14\}$ (с учётом теста и обязательного письма), $r_{\text{burn}} = \max(0, (0.65 - p_{\text{fit}}) \cdot 0.25)$.

```mermaid
flowchart TD
    A["Сбор вакансий и соседних ролей (OSINT)"] --> B["Tier 0 / Tier 1 / Ghost Filter / RRF"]
    B --> C{"Backpressure Check (интервью и очередь HITL)"}
    C -->|"Переполнена очередь HITL"| S1["STOP: REVIEW_QUEUE_BACKPRESSURE"]
    C -->|"Календарь интервью полон"| S2["Только TIER_S_SNIPER (до 2/день)"]
    C -->|"Есть запас"| D["Расчёт marginal_ev и квот тиров S/A/B"]
    S2 --> D
    D --> E{"marginal_ev >= min_ev и слот свободен?"}
    E -->|"Нет"| S3["STOP: MARGINAL_EV_CUTOFF / DAILY_QUOTA_REACHED"]
    E -->|"Да"| F["Mirror HH-Judge + Anti-Slop письмо + HITL карточка"]
    F --> G["SQLite воронка + AI-чат SLA (< 15 мин)"]
    G --> H["FunnelDiagnosticsEngine + Thompson Sampling"]
    H -->|"Утечка / коллапс конверсии"| S4["PAUSE_SENDING и аудит профиля"]
    H -->|"Норма"| A
```

---

## 5. Операционный ритм дня (3 волны МСК) и недельная калибровка

```mermaid
flowchart LR
    W1["Волна 1: 09:30–11:30 МСК (свежие вакансии и утренние ответы AI-чата)"] --> W2["Волна 2: 14:00–16:00 МСК (добор Tier S/A и SLA < 15 мин)"]
    W2 --> W3["Волна 3: 18:30–19:30 МСК (проверка очереди и вечерние тесты)"]
    W3 --> SUN["Воскресенье: диагностика, sandbox и калибровка Thompson Sampling"]
```

- **Волна 1 (`09:30–11:30 МСК`)**: обработка первой волны публикаций (`first_wave_bonus = 1.15`), проверка утренних вопросов `hasAiAssistantProperty`, поднятие профильных слотов (4-часовое окно).
- **Волна 2 (`14:00–16:00 МСК`)**: добор остатка квоты из `TIER_S_SNIPER` и `TIER_A_PRECISION`, разбор `hh-agent queue` и быстрые ответы в чатах (`SLA < 15 мин`).
- **Волна 3 (`18:30–19:30 МСК`)**: закрытие ручных тестовых заданий для Tier S (пока свежая голова и низкая конкуренция) и подготовка карточек к следующему утру.
- **Воскресный цикл калибровки**:
  1. `python -m hh_agent diagnose-funnel --db outputs/demo.db`
  2. `python -m hh_agent check-profile --profile data/fixtures/candidate_profile.example.json`
  3. `python -m hh_agent eval-sandbox` (только если менялись веса/промпты)
  4. `python -m hh_agent bandit-status --db outputs/demo.db` (пересмотр весов стилей писем и слотов)
  5. `python -m hh_agent purge --retention-days 14` и `verify-audit`

Пример фактического плана на фикстуре `sample_vacancies_osint.json` (`plan-day --regime core_precision`):

- Выбрано `4` из `6` (`allocated_by_tier = {"TIER_S_SNIPER": 3, "TIER_A_PRECISION": 1, "TIER_B_EXPLORE": 0}`, `ожидаемые приглашения/день = 0.472`, `оценка времени ревью = 24.0 мин`):
  1. `osint_fintech_fresh` (`TIER_A_PRECISION`, `EV=0.9026`, `T1=1.00`, `P(inv)=0.1513`)
  2. `osint_csp_bio` (`TIER_S_SNIPER`, `EV=0.7264`, `T1=0.85`, `P(inv)=0.1311`)
  3. `osint_csp_senior` (`TIER_S_SNIPER`, `EV=0.7044`, `T1=0.73`, `P(inv)=0.1154`)
  4. `osint_csp_data` (`TIER_S_SNIPER`, `EV=0.2853`, `T1=0.42`, `P(inv)=0.0743` — отсекается в `niche_sniper`, где `min_marginal_ev = 0.35`)
- Отброшены: `osint_ghost_reserve` (`GHOST_RISK`), `osint_php_noise` (`IRRELEVANT_STACK`).

---

## 6. Таблица диагностики утечек по 8 «читателям» hh.ru

| Симптом / Код `FunnelDiagnosticsEngine` | Порог срабатывания | Вероятный «читатель» / узел | Точная команда устранения |
|---|---|---|---|
| `INSUFFICIENT_SAMPLE_KEEP_COLLECTING` | `submitted < 10` | Статистический шум (слишком мало данных) | Продолжить сбор (`plan-day --regime core_precision`) |
| `LOW_VIEW_RATE` | `submitted >= 15` и `viewed/submitted < 25%` | Поисковый индекс (42-дн. свежесть, 4 ч), заголовок резюме, опоздание за первой волной | `hh-agent check-profile`, `hh-agent rank-rrf` |
| **`LOW_VIEW_TO_INVITE_PAUSE_AND_AUDIT`** | `viewed >= 10` и `invited/viewed < 4%` | **Пауза!** LLM-судья (10 рубрик), размытие `ResumeSlot`, AI-штампы в письме или неадекватная вилка ЗП | Стоп откликов → `hh-agent eval-sandbox`, `hh-agent check-profile` |
| `SLOW_AI_CHAT_SLA` | `CHAT_AI_FOLLOWUP >= 3` и (`SLA > 30 мин` или `invited/chat < 25%`) | ИИ-ассистент работодателя (`hasAiAssistantProperty`) | `hh-agent chat-draft --question "..."` (цель `< 15 мин`) |
| `MANUAL_QUEUE_BOTTLENECK` | `PAUSED_HUMAN_ACTION / total > 40%` | Оператор (пробка на `has_test`, `response_url`, `CAPTCHA`) | `hh-agent queue` и ужесточение фильтров Tier 0 |
| Высокий `burned_employers` в `simulate-strategy` | Несоответствие режима потоку `M_rel` | Неправильный дневной объём (`N > M_rel`) | Переключиться на `niche_sniper` (`plan-day --regime niche_sniper`) |
