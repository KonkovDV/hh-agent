---
title: "09. Глубокий академический разбор швов, стыков и слепых пятен"
doc_id: "09"
status: active
version: "1.0.0"
last_updated: "2026-12-26"
---

[← Карта документов](README.md) · [README](../README.md) · [← 08](08_KONKOVDV_SOTA_INTEGRATION.md) · [10 →](10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md)

# Глубокий академический разбор швов, стыков и слепых пятен (`hh-agent v0.7.0`)

Документ фиксирует результаты пятилинзового аудита кодовой базы `hh-agent` (**математик**, **программист распределённых систем**, **юрист по 152-ФЗ / ТК РФ / ГК РФ**, **HR/рекрутер**, **инженер движка hh.ru**). Все **14 выявленных швов** закрыты в коде `v0.7.0` на чистом Python 3.12 stdlib и подтверждены тестами ([test_deep_seams.py](../tests/test_deep_seams.py)).

---

## 1. Сводная карта 14 закрытых швов

| ID | Линза | Найденный шов / слепое пятно | Последствие без фикса | Реализация в `v0.7.0` |
|---|---|---|---|---|
| **SEAM-P1** | Программист | Неатомарные записи `applications`, `state_events`, `seen`, `employer_cooldowns`, `outbox_events` | Split-brain при сбое между `save_application` и `append_event` | `SQLiteStateRepository.transaction()` (`BEGIN IMMEDIATE`) + `commit_transition_atomic()` + `verify_state_event_consistency()` |
| **SEAM-P2** | Программист | Разрозненные «острова»: OSINT, bandit, notary, mandate, holding-resolver и selective abstention не вызывались в `ApplicationPipeline` | Скрытый мёртвый код: гарантии модулей не действовали на основном пути | Единая опциональная сшивка в [pipeline.py](../src/hh_agent/application/pipeline.py) |
| **SEAM-P3** | Программист | Смешение `utc_now()` и инжектируемого `now` в `ApplicationStateMachine.transition` и `get_funnel_stats` | Дрейф окон 24ч и невоспроизводимый реплей | Явный параметр `now` в [state_machine.py](../src/hh_agent/domain/state_machine.py) и [storage_sqlite.py](../src/hh_agent/infrastructure/storage_sqlite.py) |
| **SEAM-P4** | Программист | Неатомарная запись карточек HITL и отсутствие экранирования управляющих символов/HTML в Markdown | Битые файлы при падении и Markdown/HTML-инъекция из `vacancy.title` | `_atomic_write_text` (`fsync` + `os.replace`) и `_sanitize_md_inline` в [submitter_hitl.py](../src/hh_agent/infrastructure/submitter_hitl.py) |
| **SEAM-P5** | Инженер hh.ru | `schedule.id=fullDay` не маппился в `office`, `<highlighttext>` оставался в `snippet`, не было `Retry-After` и `GET /vacancies/{id}` | Ложный отсев вакансий на live API, грязные токены, игнорирование backoff от `429` | `normalize_hh_work_format`, `strip_hh_html`, `Retry-After` (`<= 30 с`), `fetch_vacancy_detail` в [hh_api_adapter.py](../src/hh_agent/infrastructure/hh_api_adapter.py) |
| **SEAM-M1** | Математик | Стационарный бандит, двойной учёт `VIEWED -> CHAT -> INVITED` (`alpha > 1`) и отсутствие цензурирования отложенного отклика | Перекос к быстрым отказам/старым рукам и ложные штрафы незрелых откликов | `decay_arm` (Discounted TS) и `update_arm_incremental` в [bandit.py](../src/hh_agent/application/bandit.py) |
| **SEAM-M2** | Математик | `only_with_salary=False` на `api.hh.ru` возвращает надмножество всех вакансий; нет оценки потерь усечения `> 2000` | Неявные дубли и замалчиваемая потеря части выдачи | `ShardPlanReport` и `plan_shards_audited` в [query_sharding.py](../src/hh_agent/application/query_sharding.py) |
| **SEAM-M3** | Математик | Асимметричное обновление `lam_tier` в Dual Mirror Descent (росло на спросе, не снижалось при тишине) | Эффект храповика, удушение `TIER_A` в длинном потоке | Симметричный субградиент `g_t = x_t - rho_tier` в [online_quota.py](../src/hh_agent/application/online_quota.py) |
| **SEAM-M4** | Математик | Отсутствие распределение-свободной неопределённости и точных интервалов на малых выборках (`n = 10..50`) | Чрезмерная уверенность калибровки при редких приглашениях | `wilson_interval` и `SplitConformalClassifier` в [calibration.py](../src/hh_agent/application/calibration.py) |
| **SEAM-L1** | Юрист | Сырые ПДн могли попасть в `state_events.reason` / `metadata_json`, что конфликтует с 152-ФЗ ст. 21 при неизменяемом Merkle-логе | Невозможность удалить ПДн без разрушения аудиторской цепи | `PIIRedactor` до хэширования + `compute_retention_commitment` / `crypto_shred_retention_key` в [storage_sqlite.py](../src/hh_agent/infrastructure/storage_sqlite.py) |
| **SEAM-L2** | Юрист | `purge_expired_data` не чистил `report_json`, просроченные `llm_cache`/`seen` и файлы `review_dir` | Накопление остаточных данных сверх срока хранения (152-ФЗ ст. 5 ч. 7, ГК РФ ст. 1334) | Расширенный `purge_expired_data` в [storage_sqlite.py](../src/hh_agent/infrastructure/storage_sqlite.py) |
| **SEAM-L3** | Юрист | Отсутствие разграничения дискриминационных формулировок JD (ТК РФ ст. 3, 64; КоАП ст. 13.11.1) и законных допусков (Закон РФ № 5485-1) | Смешение правовых рисков в OSINT-разборе | `detect_tk_rf_risk_signals` (строго `advisory`) в [employer_osint.py](../src/hh_agent/application/employer_osint.py) |
| **SEAM-H1** | HR | Холдинги РФ используют десятки `employer_id` при единой корпоративной ATS (`Talantix`/`Huntflow`) | Повторные отклики в разные юрлица одного банка/бигтеха жгут общую репутацию | `EmployerGroupResolver` (`holding:<slug>`) в [employer_osint.py](../src/hh_agent/application/employer_osint.py) и cooldown в [pipeline.py](../src/hh_agent/application/pipeline.py) |
| **SEAM-H2** | HR / hh.ru | Поднятие резюме после 16:00 МСК / в выходные уходило в непик; не ловились расхождения дат одной компании между слотами и раздувание `key_skills` (>25) | Потеря первой волны просмотров и флаг «подделка резюме» в ATS | Перенос на `09:30` рабочего дня + `CROSS_SLOT_TIMELINE_CONFLICT` + `SKILL_LIST_BLOAT` в [freshness.py](../src/hh_agent/application/freshness.py) |

Дополнительно закрыт стык качества письма: в `AntiSlopLinter.lint` ([cover_letter.py](../src/hh_agent/application/cover_letter.py)) добавлена **проверка #6** через `OutputLeakGuard` (блокирует утечку внутренних имён MCP-инструментов, сервисных кодов и несанкционированных URL до передачи в `PalermoVetoGate` и `Notary`).

---

## 2. Единая архитектура сквозных инвариантов (`v0.7.0`)

```mermaid
flowchart TD
    API["OfficialHHApiClient (work_format, strip_hh_html, Retry-After, detail hydration)"] --> SHARD["QueryShardingPlanner.plan_shards_audited (coverage_lower_bound)"]
    SHARD --> T0["Tier0Filter + EmployerGroupResolver (employer_id И holding:<slug>)"]
    T0 --> T1["Tier1HybridScorer (MonotonicityCertificate certified=true)"]
    T1 --> SLOT["ResumeSlotSelector + UnifiedProfileAuditor (timeline conflict, bloat)"]
    SLOT --> JUDGE["MirrorHHJudge (SplitConformal / PAVA / Selective Abstention)"]
    JUDGE --> OSINT["EmployerOSINTEngine + ThompsonSamplingRouter (Discounted + Incremental)"]
    OSINT --> LETTER["CoverLetterGenerator + AntiSlop #1..#6 (OutputLeakGuard)"]
    LETTER --> VETO["PalermoVetoGate + Independent Notary (OFF == ON)"]
    VETO --> ABST{"abstain_borderline?"}
    ABST -->|"Да"| HITL["HITLAssistedSubmitter (atomic fsync+replace, sanitized MD)"]
    ABST -->|"Нет"| MND["MandateAuthority (HMAC-SHA256 + nonce) + approval"]
    HITL --> MND
    MND --> TX["SQLite transaction() BEGIN IMMEDIATE"]
    TX --> DB["applications + Zero-PII state_events (Merkle) + seen + cooldown + outbox_events"]
    DB --> VER["verify-consistency + audit-seams + legal purge (crypto-shredding)"]
```

---

## 3. Формальные математические свойства

1. **Несмещённость онлайн-квоты (Dual Mirror Descent, Balseiro–Lu–Mirrokni):**
   При целевой доле расхода $\rho_t = \min(1, C_t / S)$ субградиент цены тира имеет вид $g_t = \mathbb{I}[\text{wants}_t] - \rho_t$:
   $$\lambda_{\text{tier}}^{(k+1)} = \max\Big(0,\; \lambda_{\text{tier}}^{(k)} + \eta \cdot (\mathbb{I}[\text{wants}_k] - \rho_{\text{tier}})\Big)$$
   Симметричный шаг устраняет монотонное накопление штрафа и стабилизирует долю приёма при смене плотности потока.

2. **Инкрементальный кредит и забывание в бандите (Raj & Kalyani 2017):**
   Для кумулятивной шкалы воронки $c(\text{VIEWED})=0.15 < c(\text{CHAT})=0.45 < c(\text{INVITED})=1.0$ вклад перехода $(s_{\text{prev}} \to s_{\text{new}})$ равен $\Delta\alpha = \max(0, c(s_{\text{new}}) - c(s_{\text{prev}}))$, поэтому сумма вкладов по траектории одной заявки строго $\le 1.0$. Забывание перед обновлением возвращает старые оценки к априорному $\text{Beta}(1, 1)$:
   $$\alpha' = 1 + \gamma(\alpha - 1), \qquad \beta' = 1 + \gamma(\beta - 1), \qquad \gamma \in (0, 1]$$

3. **Конечно-выборочное покрытие (`SplitConformalClassifier`) и доверительный интервал Вилсона:**
   На калибровочной выборке размера $n$ с оценками несогласованности $r_i = 1 - s_i$ (для $y_i=1$) и $r_i = s_i$ (для $y_i=0$) порог $\hat{q}$ выбирается как квантиль порядка $\lceil (n+1)(1-\alpha) \rceil / n$, гарантируя $P(Y \in C(X)) \ge 1 - \alpha$ без параметрических допущений о распределении баллов. Неопределённость $|C(X)| \ne 1$ переводит отклик в HITL (`ABSTAIN_BORDERLINE_UNCERTAINTY`).

4. **Разрешение коллизии 152-ФЗ ст. 21 vs неизменяемое дерево Меркла:**
   Неизменяемый лог хранит только редактированные сообщения (`PIIRedactor`) и при необходимости HMAC-обязательства $\text{HMAC}_{K_{\text{ret}}}(v)$. При удалении по сроку хранения или запросу субъекта сжигание ключа $K_{\text{ret}}$ (`crypto_shred_retention_key`) сохраняет `merkle_root_sha256` и цепочку `prev_hash/event_hash` неизменными, делая прежние токены необратимо несвязываемыми.

---

## 4. Фактические результаты верификации (`hh-agent v0.7.0`)

Выполнено в корне репозитория на Python 3.12.10:

- **`pytest -v`**: `66 passed in 3.51s` (`EXIT_PYTEST=0`), включая все 8 новых тестов в [test_deep_seams.py](../tests/test_deep_seams.py) и 3 AST-теста изоляции.
- **`python scripts/lint_claims.py`**: `LINT_CLAIMS OK: шаблонов=9, версии синхронны, пропущенных тестов=0` (`EXIT_LINT=0`).
- **`verify-consistency --db outputs/demo.db`**:
  - `ok`: `true`
  - `audit_chain_ok`: `true` (`10` событий)
  - `state_event_consistency_ok`: `true` (`mismatches: []`)
  - `merkle_root_sha256`: `b61030c94cf306336b8a06e958106a31b662593a9e70de2c15a4b2018ad64391` (`tree_size=10`).
- **`audit-seams --db outputs/demo.db --profile data/fixtures/candidate_profile.example.json --vacancies data/fixtures/sample_vacancies_osint.json`**:
  - `monotonicity_certified`: `true` (`16` пар проверено, `0` контрпримеров)
  - `profile_finding_codes`: `["FRESHNESS_AT_RISK", "WEAK_VERB_CLASSIFICATION"]`
  - `holdings_resolved`: все 3 вакансии `ФГБУ БиоМед Пример` объединены в `"holding:biomed_demo"` (синтетическая фикстура с `v1.3.0`)
  - `sharding_audit`: `shards=6`, `coverage_lower_bound=1.0`, предупреждение `ONLY_WITH_SALARY_FALSE_SUPERSET`
  - `db_integrity`: `audit_chain_ok=true`, `state_event_consistency_ok=true`.

> **Честная граница:** `EmployerGroupResolver` покрывает крупнейшие типовые IT-холдинги РФ по словарю имён и не заменяет выписку аффилированности ЕГРЮЛ; `detect_tk_rf_risk_signals` носит исключительно консультативный (`advisory`) характер и не является юридической экспертизой.
