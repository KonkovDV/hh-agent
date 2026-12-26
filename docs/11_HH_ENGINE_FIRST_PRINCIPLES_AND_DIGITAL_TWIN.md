---
title: "11. Фундаментальные смыслы движка hh.ru и цифровой двойник 8 читателей"
doc_id: "11"
status: active
version: "1.0.0"
last_updated: "2026-12-26"
---

[← Карта документов](README.md) · [README](../README.md) · [← 10](10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md) · [12 →](12_MCP_AGENT_INTEGRATION.md)

# 11. Фундаментальные смыслы движка hh.ru и цифровой двойник 8 читателей (`v0.9.0`)

Документ фиксирует first-principles модель работы движка HeadHunter (`hh.ru`) конца 2026 года на основе первичных материалов (техническая документация движка hh.ru и материалы лекции команды hh.ru «Глубокий поиск» от 22.11.2026) и описывает архитектуру цифрового двойника [`hh_engine_twin.py`](../src/hh_agent/application/hh_engine_twin.py).

## 1. Пять структурных законов движка hh.ru

1. **Двусторонний конвейер (Inbound Pull vs Outbound Push).**
   Резюме никогда не оценивается «одной нейросетью». 5 из 8 механизмов читают резюме **на входящем поиске работодателя** (`Pull`: Base Boolean, Smart Search 42 дня, Deep Search Agent, затем LLM-судья и карточка 6–8 сек), и только 3+ общих звена участвуют при **исходящем отклике** (`Push`: Response ML Sorting → LLM Neuro-Screening → Experience in Profession → Human Preview Card → Antifraud). Скрытый слот (`visible_to_all=false`) или устаревшее резюме (`> 42 дн.`) не просто теряют «немного очков», а обнуляют весь Pull-канал.
2. **Мультипликативное выживание (Zero-Link Collapse).**
   Если звено $i$ пропускает кандидата с вероятностью $p_i \in [0, 1]$, то вероятность прохода канала равна произведению, а не среднему. Идеальный Python-код и сильное письмо не спасают при одном нулевом фильтре (`NOT_VISIBLE_TO_ALL`, `FRESHNESS_GT_42D`, `AREA_MISMATCH`, `WORK_FORMAT_MISMATCH`, `cutoff_failed`).
3. **Разделение «Условий» и «Требований» + 59% обрыв бюджета судьи.**
   Deep Search Agent hh.ru (медиана **16 поисковых запросов**, $Q@60 = 0.884$ против $0.536$ у одиночного запроса) сначала строит жёсткий SQL/индексный срез (`Conditions`: видимость, город, формат, свежесть ≤ 42 дн.), а затем прогоняет найденных кандидатов через LLM-судью (~80% стоимости пайплайна). По данным команды hh.ru **59% сессий исчерпывают бюджет судьи** до конца выборки — поэтому позиция внутри очереди (свежесть + точность слота + число покрытых поисковых волн) критична.
4. **Атомарность дословного цитирования.**
   LLM-судья извлекает короткую дословную цитату без соседних абзацев и **не переходит по внешним ссылкам** (GitHub/GitLab/сайт). Анафоры («это», «там», «см. выше», «в данном проекте»), факты за URL, абзацы > 260 символов, слабые глаголы («участвовал», «помогал»), отсутствие личной роли (`personal_role`) и разнесение составных пар `A и B` по разным пунктам опыта бьют по рубрикам `precision`, `recall`, `logic`, `classification`, `attribution`.
5. **Механизм слайда 5 «Глубокого поиска»: история должностей и бренды-аналоги.**
   При нехватке релевантных кандидатов агент расширяет выборку не только синонимами заголовка, но и: (а) **названиями должностей внутри истории работы** (`ExperienceVariant.role_title`), а не только верхним заголовком резюме; (б) **доменными терминами и сопоставимыми компаниями-аналогами** (например, сети магазинов в примере команды hh.ru, где расширение `4 → 48 → 374 → 6652 → 441` подняло проход с `1/20` до `15/20`).

```mermaid
flowchart LR
    C["CandidateProfile + ResumeSlot"] --> HC{"Hard Conditions (Conditions)"}
    HC -->|"Fail"| Z["Pull = 0.0 (Zero-Link Collapse)"]
    HC -->|"Pass"| P1["#1 Base Boolean Search"]
    P1 --> P2["#2 Smart Search (42d, 700+ features)"]
    P2 --> P5["#5 Deep Search Agent (5 waves, 59% budget cliff)"]

    C --> S3["#3 Response ML Sorting (Push)"]

    P5 --> J4["#4 LLM Neuro-Screening (10 rubrics, atomic quotes)"]
    S3 --> J4
    J4 --> E6["#6 ML Experience in Profession (YYYY-MM tenure)"]
    E6 --> H7["#7 Human 6-8s Preview Card"]
    H7 --> A8["#8 Antifraud & Unified Profile"]
```

## 2. Математика мультипликативной выживаемости и контрфактических рычагов

Пусть $p_i \in [0, 1]$ — оценка прохождения читателя $i \in \{1,\dots,8\}$:

- **Push-канал (исходящий отклик):**
  $$P_{\text{push}} = p_3 \cdot p_4 \cdot p_6 \cdot p_7 \cdot p_8$$
- **Pull-канал (входящий поиск работодателя):**
  $$P_{\text{pull}} = \begin{cases} 0, & \text{если не пройдено хотя бы одно жёсткое условие} \\ p_1 \cdot p_2 \cdot p_5 \cdot p_4 \cdot p_6 \cdot p_7 \cdot p_8, & \text{иначе} \end{cases}$$
- **Суммарная выживаемость (OR двух независимых входов):**
  $$P_{\text{combined}} = 1 - (1 - P_{\text{push}})(1 - P_{\text{pull}})$$

### Контрфактическое ранжирование `highest_leverage_actions`

Интуитивная ошибка — всегда чинить звено с минимальным $p_i$. На деле более высокий прирост даёт звено, которое **умножает оба канала** (`#4`, `#6`, `#7`, `#8`) либо **разблокирует единственный хард-блокер Pull**. Для каждого читателя с $p_i < 0.90$ вычисляется точная дельта:

$$\Delta_i = P_{\text{combined}}(p_i \leftarrow 0.95) - P_{\text{combined}}(p)$$

```mermaid
flowchart TD
    B["Baseline scores p_1..p_8"] --> L["Simulate lifting reader i to 0.95"]
    L --> U{"Single hard blocker owned by i?"}
    U -->|"Yes"| UN["Unlock Pull channel in counterfactual"]
    U -->|"No"| KP["Keep current Pull gate"]
    UN --> D["delta_i = P_combined_new - P_combined_old"]
    KP --> D
    D --> R["Rank descending by delta_i + effort label"]
```

## 3. Архитектура [`hh_engine_twin.py`](../src/hh_agent/application/hh_engine_twin.py)

Модуль реализован на чистом Python 3.12 stdlib без обязательных внешних зависимостей и интегрирован с `ResumeSlotSelector`, `Tier1HybridScorer`, `MirrorHHJudge` и `LocalHeuristicLLMProvider`:

| Компонент | Что делает | Ключевые коды / метрики |
|---|---|---|
| `CitationAtomicityAuditor` | 6 проверок устойчивости фактов к дословному цитированию судьёй | `UNRESOLVED_ANAPHORA`, `FACT_BEHIND_UNFETCHED_LINK`, `LONG_UNSTRUCTURED_BLOCK` (> 260 симв.), `WEAK_VERB_CLASSIFICATION`, `MISSING_PERSONAL_ATTRIBUTION`, `COMPOUND_AND_UNPAIRED` |
| `ReverseDeepSearchSimulator` | Обратная симуляция 4 жёстких условий и 5 поисковых волн Deep Search | `NOT_VISIBLE_TO_ALL`, `FRESHNESS_GT_42D`, `AREA_MISMATCH`, `WORK_FORMAT_MISMATCH`; волны `strict_title_and_core`, `history_role_search`, `short_1_2_word_query`, `domain_or_peer_workplace`, `verified_skills_filter`; `estimated_budget_cliff_survival` |
| `ProfessionTenureEstimate` | Парсинг `YYYY-MM`/`YYYY-MM-DD` с объединением пересекающихся интервалов | `total_months`, `relevant_months`, `own_project_months`, `own_project_only_risk` |
| `PreviewCardAudit` | Аудит визуальной карточки рекрутера за 6–8 сек | `headline_single_role`, `headline_matches_vacancy`, `salary_aligned`, `fresh_within_42d`, `has_verified_badge`, `top_3_skills_hit`, `estimated_scan_score` |
| `HH8ReaderDigitalTwin` | Сборка всех 8 `ReaderScore`, антифрод-проверка Единого профиля, `push/pull/combined`, `not_checked` и `highest_leverage_actions` | `weakest_link`, `highest_leverage_actions`, `not_checked` |

### Важные доменные ограничения (`not_checked`)

Двойник честно перечисляет то, что нельзя наблюдать извне без данных hh.ru:
- `employer_hidden_boolean_filters_not_public`
- `judge_budget_queue_position_not_public`
- `external_portfolio_links_not_fetched`
- `actual_recruiter_response_sla_not_observed`

## 4. Фактические результаты CLI `hh-twin` (`v0.9.0`)

### 4.1. `osint_fintech_fresh` (`res_python_backend`)

Показательный кейс: **самое слабое звено** — `#3 Response ML Sorting (0.8171)`, но **наибольший рычаг роста** — `#4 LLM Neuro-Screening` (`+0.0564` против `+0.0322`), потому что `#4` участвует сразу в Push и Pull, и в фикстуре нашлись разорванные пары `fastapi+postgresql` и `docker+redis` плюс слабый глагол в `fact_k8s_partial`.

```json
{
  "vacancy_id": "osint_fintech_fresh",
  "resume_id": "res_python_backend",
  "resume_title": "Python-разработчик",
  "readers": [
    {
      "reader_id": 1,
      "reader_name": "Base Boolean Search",
      "channel": "pull",
      "score": 1.0,
      "status": "strong",
      "bottlenecks": [],
      "evidence": [
        "short_query=True",
        "strict_match=True",
        "skill_recall=1.00"
      ],
      "fix_hint": "Выровняйте 1–2 словный заголовок и добавьте только реальные термины стека в key_skills."
    },
    {
      "reader_id": 2,
      "reader_name": "Smart Search & 42d Selection",
      "channel": "pull",
      "score": 0.9079,
      "status": "strong",
      "bottlenecks": [],
      "evidence": [
        "visible_to_all=True",
        "age_days=6.3",
        "skills=11"
      ],
      "fix_hint": "Откройте видимость целевого слота всем работодателям и поднимайте его раз в 4 ч (окно 42 дня)."
    },
    {
      "reader_id": 3,
      "reader_name": "Response ML Sorting",
      "channel": "push",
      "score": 0.8171,
      "status": "strong",
      "bottlenecks": [
        "HIGH_DILUTION:0.45"
      ],
      "evidence": [
        "dilution=0.45",
        "tier1=1.00",
        "role_match=1.00"
      ],
      "fix_hint": "Уберите нерелевантные навыки из слота (оставьте 15–20 фокусных) и совпадите по professional_role."
    },
    {
      "reader_id": 4,
      "reader_name": "LLM Neuro-Screening (10 Rubrics)",
      "channel": "both",
      "score": 0.82,
      "status": "strong",
      "bottlenecks": [
        "COMPOUND_AND_UNPAIRED",
        "WEAK_VERB_CLASSIFICATION"
      ],
      "evidence": [
        "judge_score=1.00",
        "mandatory_ratio=1.00",
        "atomicity_warnings=3"
      ],
      "fix_hint": "Сделайте каждый пункт опыта атомарным (без анафор и ссылок) с сильным глаголом, личной ролью и метрикой."
    },
    {
      "reader_id": 5,
      "reader_name": "Deep Search Agent (16-Query & Budget Cliff)",
      "channel": "pull",
      "score": 0.9457,
      "status": "strong",
      "bottlenecks": [],
      "evidence": [
        "waves=5/5",
        "cliff_survival=0.95"
      ],
      "fix_hint": "Усильте совпадение по истории должностей (role_title), доменным терминам и подтверждённым навыкам."
    },
    {
      "reader_id": 6,
      "reader_name": "ML Experience in Profession",
      "channel": "both",
      "score": 1.0,
      "status": "strong",
      "bottlenecks": [],
      "evidence": [
        "relevant_years=4.33",
        "required_est=2.0",
        "own_project_months=0"
      ],
      "fix_hint": "Уточните название роли внутри профильных периодов опыта и отделите коммерческий стаж от пет-проектов."
    },
    {
      "reader_id": 7,
      "reader_name": "Human 6–8s Preview Card",
      "channel": "both",
      "score": 1.0,
      "status": "strong",
      "bottlenecks": [],
      "evidence": [
        "top3_skills_hit=3/3",
        "salary_aligned=True",
        "fresh_42d=True"
      ],
      "fix_hint": "Оставьте одну целевую должность в заголовке, вынесите 3 ключевых навыка вакансии в топ и сверьте ЗП."
    },
    {
      "reader_id": 8,
      "reader_name": "Antifraud & Unified Profile",
      "channel": "both",
      "score": 1.0,
      "status": "strong",
      "bottlenecks": [],
      "evidence": [
        "gosuslugi_verified=True",
        "verified_badges=3",
        "open_roles=1"
      ],
      "fix_hint": "Выровняйте даты работы между слотами, разведите ExperienceVariant по ролям и подтвердите навыки тестом/Госуслугами."
    }
  ],
  "reverse_deep_search": {
    "hard_conditions_passed": true,
    "hard_blockers": [],
    "waves": [
      {
        "wave_index": 1,
        "wave_name": "strict_title_and_core",
        "query_preview": "(backend OR developer) AND (docker AND fastapi)",
        "matched": true,
        "hard_blocked": false,
        "match_signals": ["developer", "fastapi", "postgresql", "docker", "fastapi"]
      },
      {
        "wave_index": 2,
        "wave_name": "history_role_search",
        "query_preview": "experience.position IN (backend, developer, fastapi)",
        "matched": true,
        "hard_blocked": false,
        "match_signals": ["backend", "developer", "python"]
      },
      {
        "wave_index": 3,
        "wave_name": "short_1_2_word_query",
        "query_preview": "python fastapi",
        "matched": true,
        "hard_blocked": false,
        "match_signals": ["python", "fastapi"]
      },
      {
        "wave_index": 4,
        "wave_name": "domain_or_peer_workplace",
        "query_preview": "domain/peer: api OR backend OR финтех",
        "matched": true,
        "hard_blocked": false,
        "match_signals": ["api", "backend"]
      },
      {
        "wave_index": 5,
        "wave_name": "verified_skills_filter",
        "query_preview": "filter:has_verified_skills=true",
        "matched": true,
        "hard_blocked": false,
        "match_signals": ["linux", "python"]
      }
    ],
    "waves_matched": 5,
    "discovery_coverage": 1.0,
    "estimated_budget_cliff_survival": 0.9457
  },
  "push_survival_prob": 0.67,
  "pull_survival_prob": 0.7041,
  "combined_survival_prob": 0.9024,
  "weakest_link": "#3 Response ML Sorting (strong, 0.82)",
  "highest_leverage_actions": [
    {
      "rank": 1,
      "reader_id": 4,
      "reader_name": "LLM Neuro-Screening (10 Rubrics)",
      "current_score": 0.82,
      "target_score": 0.95,
      "delta_combined_survival": 0.0564,
      "effort": "medium",
      "action": "Сделайте каждый пункт опыта атомарным (без анафор и ссылок) с сильным глаголом, личной ролью и метрикой."
    },
    {
      "rank": 2,
      "reader_id": 3,
      "reader_name": "Response ML Sorting",
      "current_score": 0.8171,
      "target_score": 0.95,
      "delta_combined_survival": 0.0322,
      "effort": "low",
      "action": "Уберите нерелевантные навыки из слота (оставьте 15–20 фокусных) и совпадите по professional_role."
    }
  ]
}
```

### 4.2. `osint_csp_bio` (`res_bioinfo_dev`)

Показательный кейс **Zero-Link Collapse**: по содержанию профиль проходит **5 из 5 волн** Deep Search (`discovery_coverage=1.0`, `judge_score=1.0`, `preview_card=1.0`, `antifraud=1.0`), но из-за `visible_to_all=false` (плюс риск возраста `age_days=38.4` вплотную к порогу 42 дня) `pull_survival_prob = 0.0` и `estimated_budget_cliff_survival = 0.0`. Открытие видимости и поднятие слота (`#2`, `effort="low"`) даёт **`+0.2894`** к `combined_survival_prob`.

```json
{
  "vacancy_id": "osint_csp_bio",
  "resume_id": "res_bioinfo_dev",
  "resume_title": "Биоинформатик-программист",
  "reverse_deep_search": {
    "hard_conditions_passed": false,
    "hard_blockers": ["NOT_VISIBLE_TO_ALL"],
    "waves_matched": 5,
    "discovery_coverage": 1.0,
    "estimated_budget_cliff_survival": 0.0
  },
  "profession_tenure": {
    "target_role_tokens": ["bioinformatics", "developer"],
    "total_months": 55,
    "relevant_months": 55,
    "own_project_months": 14,
    "relevant_years": 4.58,
    "own_project_only_risk": false,
    "matched_variant_ids": ["exp_bioinfo_py", "exp_oss_etalon"]
  },
  "preview_card": {
    "headline_single_role": true,
    "headline_matches_vacancy": true,
    "salary_aligned": true,
    "fresh_within_42d": true,
    "has_verified_badge": true,
    "top_3_skills_hit": 3,
    "estimated_scan_score": 1.0,
    "red_flags": []
  },
  "push_survival_prob": 0.6954,
  "pull_survival_prob": 0.0,
  "combined_survival_prob": 0.6954,
  "weakest_link": "#2 Smart Search & 42d Selection (blocked, 0.00)",
  "highest_leverage_actions": [
    {
      "rank": 1,
      "reader_id": 2,
      "reader_name": "Smart Search & 42d Selection",
      "current_score": 0.0,
      "target_score": 0.95,
      "delta_combined_survival": 0.2894,
      "effort": "low",
      "action": "Откройте видимость целевого слота всем работодателям и поднимайте его раз в 4 ч (окно 42 дня)."
    },
    {
      "rank": 2,
      "reader_id": 3,
      "reader_name": "Response ML Sorting",
      "current_score": 0.6954,
      "target_score": 0.95,
      "delta_combined_survival": 0.2546,
      "effort": "low",
      "action": "Уберите нерелевантные навыки из слота (оставьте 15–20 фокусных) и совпадите по professional_role."
    },
    {
      "rank": 3,
      "reader_id": 5,
      "reader_name": "Deep Search Agent (16-Query & Budget Cliff)",
      "current_score": 0.0,
      "target_score": 0.95,
      "delta_combined_survival": 0.0,
      "effort": "medium",
      "action": "Усильте совпадение по истории должностей (role_title), доменным терминам и подтверждённым навыкам."
    }
  ]
}
```

## 5. Практический протокол перед масштабированием откликов

1. Запустить `hh-twin` на 3–5 целевых вакансиях своего ядра.
2. Сначала устранить все **жёсткие блокеры Pull** (`NOT_VISIBLE_TO_ALL`, `FRESHNESS_GT_42D`, несовпадение города/формата).
3. Убрать **ошибки атомарности цитат** (анафоры, факты за ссылками, слабые глаголы, отсутствие личной роли, разнесённые пары `A и B` — строго без выдумывания фактов).
4. Ориентироваться на `highest_leverage_actions[0]` (максимум $\Delta P_{\text{combined}}$ на единицу усилий), и только после подъёма профиля увеличивать дневной объём в рамках precision-first квоты (`10–25/день`).

## 6. Проверка и интерфейсы

- CLI: `python -m hh_agent hh-twin --vacancy-id <ID> [--resume-id <RID>] [--out <PATH>]`
- MCP (`v0.9.0`, 21-й инструмент): `simulate_hh_8_readers` (`vacancy`, опционально `resume_id`)
- Тесты: [`tests/test_hh_engine_twin.py`](../tests/test_hh_engine_twin.py) (6 тестов покрывают все 8 читателей, Zero-Link Collapse, 5 волн + бюджетный обрыв, 6 проверок атомарности, стаж/карточку/антифрод и MCP JSON-RPC `v0.9.0`).
- Комплаенс: никаких обходов CAPTCHA, антибота, спуфинга User-Agent или фабрикации опыта; чистое аналитическое моделирование на стороне кандидата.
