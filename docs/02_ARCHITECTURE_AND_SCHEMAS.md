---
title: "02. Архитектура, конечный автомат, схемы взаимодействия и модель данных"
doc_id: "02"
status: active
version: "1.0.0"
last_updated: "2026-12-26"
---

[← Карта документов](README.md) · [README](../README.md) · [← 01](01_RESEARCH_AND_HH_ENGINE.md) · [03 →](03_ALGORITHMS_AND_LOGIC.md)

# 02. Архитектура, конечный автомат, схемы взаимодействия и модель данных

---

## 1. Гексагональная архитектура (Ports & Adapters)

Система построена по принципу **чистой гексагональной архитектуры**: доменная модель (`domain/`) не знает ни о SQLite, ни о HTTP, ни об LLM-провайдере, ни о CLI/MCP. Это позволяет без переписывания ядра заменять `LocalHeuristicLLMProvider` на OpenAI/Ollama/vLLM, `FixtureVacancySource` на `OfficialHHApiClient` или RSS/экспорт, а `HITLAssistedSubmitter` на будущий **A2A/MCP** транспорт 2027–2028 годов.

```mermaid
flowchart TD
    subgraph Interfaces["Interfaces Layer (Внешние интерфейсы)"]
        CLI["CLI (hh_agent.interfaces.cli)"]
        MCP["MCPToolRegistry (2027-2028 MCP Ready)"]
        TG["Будущий Telegram / Web UI (Phase 1)"]
    end

    subgraph Application["Application Layer (Сценарии и алгоритмы)"]
        PIPE["ApplicationPipeline (Оркестратор)"]
        SHARD["QueryShardingPlanner (Обход лимита 2000)"]
        T0["Tier0Filter (Жёсткие гейты и Cooldown)"]
        T1["Tier1HybridScorer + ResumeSlotSelector"]
        JUDGE["MirrorHHJudge (10 рубрик + cutoff-вето)"]
        CL["CoverLetterGenerator + AntiSlopLinter"]
        CHAT["EmployerChatCoPilot (SLA < 15 мин)"]
        AUDIT["UnifiedProfileAuditor + FreshnessScheduler"]
        PII["PIIRedactor (152-ФЗ)"]
        EVAL["SandboxEvaluator (Q@K, P@K, R@K)"]
    end

    subgraph Safety["Safety Harness (v0.2.0 SOTA)"]
        CB["CircuitBreaker (CLOSED/OPEN/HALF_OPEN)"]
        CD["ChallengeCooldown (x1.0/x1.5/x2.0)"]
        LIM["RollingDailyLimiter (24ч) + BatchLimiter + WorkWindow"]
        PACE["PacingController (инъекция rng/sleeper)"]
        LOCK["instance_lock (Windows msvcrt / POSIX flock)"]
    end

    subgraph Domain["Domain Layer (Чистое ядро, 0 зависимостей)"]
        MOD["Models (FactGraph, ExperienceVariant, ResumeSlot, Vacancy)"]
        FSM["ApplicationStateMachine (16 состояний, incl. UNCERTAIN)"]
        PORTS["Ports / Protocols"]
        ERR["Domain Errors (UncertainSubmissionError, HumanInterventionRequired)"]
    end

    subgraph Infrastructure["Infrastructure Layer (Адаптеры)"]
        DB["SQLiteStateRepository (WAL) -> PostgreSQL"]
        HH["OfficialHHApiClient (OAuth 2.0) / FixtureVacancySource"]
        SUB["HITLAssistedSubmitter / OfficialApiSubmitter"]
        LLM["LocalHeuristicLLMProvider / OpenAICompatibleLLMProvider"]
    end

    CLI --> PIPE
    CLI --> AUDIT
    CLI --> EVAL
    CLI --> CHAT
    MCP --> T1
    MCP --> JUDGE
    MCP --> CL
    MCP --> CHAT
    MCP --> AUDIT
    TG -.-> PIPE

    PIPE --> SHARD
    PIPE --> T0
    PIPE --> T1
    PIPE --> JUDGE
    PIPE --> CL
    PIPE --> PII
    PIPE --> FSM
    PIPE --> PORTS

    JUDGE --> PII
    CL --> PII
    CHAT --> PII
    EVAL --> T1
    EVAL --> JUDGE

    Application --> Domain
    DB --> PORTS
    HH --> PORTS
    SUB --> PORTS
    LLM --> PORTS
```

---

## 2. Конечный автомат жизненного цикла отклика (FSM — 16 состояний)

Все переходы контролируются единственным классом `ApplicationStateMachine` ([state_machine.py](../src/hh_agent/domain/state_machine.py)). Любая попытка нелегального перехода (например, напрямую из `DISCOVERED` в `SUBMITTED` в обход `AWAITING_APPROVAL` или из терминального `REJECTED` в `DRAFTED`) выбрасывает `IllegalStateTransitionError`.

```mermaid
stateDiagram-v2
    [*] --> DISCOVERED

    DISCOVERED --> HARD_FILTERED : "архив / ЧС / зарплата / локация"
    DISCOVERED --> COOLDOWN_DEFERRED : "Employer Cooldown активен"
    DISCOVERED --> PAUSED_HUMAN_ACTION : "has_test / response_url / 403 / CAPTCHA"
    DISCOVERED --> TIER1_REJECTED : "tier1_score < min_tier1_score"
    DISCOVERED --> JUDGE_REJECTED : "cutoff veto или bucket == SKIP"
    DISCOVERED --> DRAFTED : "прошёл Tier 0/1/2 и Anti-Slop"

    COOLDOWN_DEFERRED --> DISCOVERED : "повторная проверка после cooldown"
    COOLDOWN_DEFERRED --> WITHDRAWN : "отмена пользователем"

    DRAFTED --> AWAITING_APPROVAL : "HITL режим включён"
    DRAFTED --> APPROVED : "явно разрешён auto-mode"
    DRAFTED --> PAUSED_HUMAN_ACTION : "Anti-Slop fail / ошибка"
    DRAFTED --> WITHDRAWN : "отмена"

    AWAITING_APPROVAL --> APPROVED : "подтверждение человека"
    AWAITING_APPROVAL --> PAUSED_HUMAN_ACTION : "запрошены ручные правки"
    AWAITING_APPROVAL --> WITHDRAWN : "отклонено человеком"

    PAUSED_HUMAN_ACTION --> DISCOVERED : "человек устранил блокер"
    PAUSED_HUMAN_ACTION --> DRAFTED : "правки внесены"
    PAUSED_HUMAN_ACTION --> AWAITING_APPROVAL : "готово к ревью"
    PAUSED_HUMAN_ACTION --> SUBMITTED : "человек откликнулся вручную"
    PAUSED_HUMAN_ACTION --> WITHDRAWN : "отмена"

    APPROVED --> SUBMITTED : "успешная отправка / подтверждение"
    APPROVED --> UNCERTAIN : "таймаут/обрыв POST (слот резервируется)"
    APPROVED --> PAUSED_HUMAN_ACTION : "403 / CAPTCHA / сбой лимита"
    APPROVED --> WITHDRAWN : "отмена"

    UNCERTAIN --> VIEWED : "сверено вручную: отклик дошёл"
    UNCERTAIN --> CHAT_AI_FOLLOWUP : "сверено вручную: вопрос в чате"
    UNCERTAIN --> INVITED : "сверено вручную: приглашение"
    UNCERTAIN --> REJECTED : "сверено вручную: отказ"
    UNCERTAIN --> WITHDRAWN : "сверено вручную: отмена"

    SUBMITTED --> VIEWED : "рекрутер/ИИ просмотрел"
    SUBMITTED --> CHAT_AI_FOLLOWUP : "вопрос ИИ-помощника hh.ru"
    SUBMITTED --> INVITED : "приглашение"
    SUBMITTED --> REJECTED : "отказ"
    SUBMITTED --> WITHDRAWN : "отзыв отклика"

    VIEWED --> CHAT_AI_FOLLOWUP : "уточняющие вопросы в чате"
    VIEWED --> INVITED : "приглашение"
    VIEWED --> REJECTED : "отказ"
    VIEWED --> WITHDRAWN : "отзыв"

    CHAT_AI_FOLLOWUP --> VIEWED : "ответ отправлен, ждём пересчёт"
    CHAT_AI_FOLLOWUP --> INVITED : "пересчёт -> приглашение"
    CHAT_AI_FOLLOWUP --> REJECTED : "отказ"
    CHAT_AI_FOLLOWUP --> WITHDRAWN : "отзыв"

    HARD_FILTERED --> [*]
    TIER1_REJECTED --> [*]
    JUDGE_REJECTED --> [*]
    INVITED --> [*]
    REJECTED --> [*]
    WITHDRAWN --> [*]
```

---

## 3. Sequence-диаграммы ключевых контуров

### 3.1. Пайплайн обнаружения, оценки и HITL-подтверждения отклика

```mermaid
sequenceDiagram
    participant SRC as "VacancySource / Sharding"
    participant PIPE as "ApplicationPipeline"
    participant T0 as "Tier0Filter + SQLite"
    participant T1 as "Tier1 + SlotSelector"
    participant PII as "PIIRedactor (152-ФЗ)"
    participant J as "MirrorHHJudge"
    participant CL as "CoverLetter + AntiSlop"
    participant SUB as "HITLAssistedSubmitter"
    participant U as "Кандидат (Human)"

    SRC->>PIPE: "Вакансия (dedup key = vacancy_id)"
    PIPE->>T0: "Проверить архив, ЧС, ЗП, Cooldown, has_test, response_url"
    alt "Нарушен жёсткий фильтр"
        T0-->>PIPE: "HARD_FILTERED / COOLDOWN_DEFERRED"
    else "Нужно действие человека (test/url)"
        T0-->>PIPE: "PAUSED_HUMAN_ACTION + причина"
    else "OK"
        PIPE->>T1: "Быстрый локальный скор + выбор ResumeSlot"
        alt "score < threshold"
            T1-->>PIPE: "TIER1_REJECTED (экономия LLM-бюджета)"
        else "Кандидат релевантен"
            T1-->>PIPE: "best_resume_id + dilution_penalty"
            PIPE->>PII: "Маскировать ФИО, email, телефон, tg"
            PII-->>J: "Обезличенные факты выбранного слота + JD"
            J-->>PIPE: "JudgeReport (verdicts, цитаты, deterministic_score, rubric_warnings, chat_gaps)"
            alt "cutoff_failed или bucket == SKIP"
                PIPE-->>PIPE: "JUDGE_REJECTED"
            else "STRONG_FIT или CONSIDER"
                PIPE->>CL: "Сгенерировать письмо по fact_id + 4 проверки Anti-Slop"
                CL-->>PIPE: "ApplicationDraft + LintResult + ProactiveChatKit"
                PIPE->>SUB: "Сохранить карточку (MD + JSON) в review_queue"
                SUB-->>U: "AWAITING_APPROVAL (ссылка hh.ru, резюме, письмо, Q&A)"
                U->>PIPE: "approve(vacancy_id)"
                PIPE->>T0: "Проверить дневной/часовой лимит и записать Employer Cooldown"
                PIPE-->>SUB: "APPROVED -> SUBMITTED"
            end
        end
    end
```

### 3.2. Post-apply контур: быстрый ответ ИИ-помощнику работодателя в чате hh.ru

По данным hh.ru, если резюме не закрыло часть критериев (`partially`), ИИ-помощник сам задаёт уточняющие вопросы в чате, **пересчитывает оценку** и показывает переписку рекрутеру. Скорость и фактическая точность критически влияют на конверсию.

```mermaid
sequenceDiagram
    participant HH as "Чат hh.ru (ИИ-помощник)"
    participant CP as "EmployerChatCoPilot"
    participant PII as "PIIRedactor"
    participant FG as "CandidateFactGraph"
    participant U as "Кандидат (Human)"

    HH->>U: "Уточняющий вопрос (SLA цель: < 15 мин)"
    U->>CP: "Передать вопрос в chat-draft"
    CP->>CP: "Классифицировать чувствительную тему (ЗП, торг, дата выхода, тест)"
    alt "Чувствительная тема"
        CP-->>U: "needs_human_escalation = true (причина)"
    else "Технический / опытный вопрос"
        CP->>FG: "Поиск EvidenceFact (синонимы RU/EN + токенизация)"
        alt "Нет подтверждённого факта"
            CP-->>U: "needs_human_escalation = true (запрет на выдумки!)"
        else "Факты найдены"
            CP->>PII: "Маскировать ПДн (если вызов внешнего LLM)"
            CP-->>U: "Короткий самодостаточный ответ + cited_fact_ids + SLA 15 мин"
            U->>HH: "Проверить и отправить в чат hh.ru"
            HH-->>HH: "Пересчёт вердикта: partially -> yes (source: conversation)"
        end
    end
```

---

## 4. Модель данных и реляционная схема (SQLite WAL → PostgreSQL)

В MVP используется **SQLite в режиме WAL** (`PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`). При переходе на мультипользовательский продакшен (Phase 2+) схема переносится 1-в-1 на **PostgreSQL** с очередью задач на `SELECT ... FOR UPDATE SKIP LOCKED` (паттерн из инженерных кейсов на Habr).

```mermaid
erDiagram
    VACANCIES ||--o| APPLICATIONS : "has"
    APPLICATIONS ||--o{ STATE_EVENTS : "logs"
    APPLICATIONS ||--o{ CHAT_MESSAGES : "contains"
    EMPLOYER_COOLDOWNS ||--o{ VACANCIES : "throttles"
    RESUME_SLOTS ||--o{ APPLICATIONS : "selected_for"
    EXPERIENCE_VARIANTS ||--o{ EVIDENCE_FACTS : "grounds"
    RESUME_SLOTS }o--o{ EXPERIENCE_VARIANTS : "includes"
    EVAL_RUNS ||--o{ EVAL_ITEMS : "measures"

    VACANCIES {
        text vacancy_id PK
        text employer_id
        text employer_name
        text title
        text area
        text work_format
        int salary_from
        int salary_to
        text salary_currency
        int salary_gross
        int has_test
        text response_url
        int archived
        text published_at
        text raw_json
        text ingested_at
    }

    APPLICATIONS {
        text vacancy_id PK, FK
        text employer_id
        text state
        text resume_id
        real tier1_score
        real judge_score
        text fit_bucket
        int cutoff_failed
        text cover_letter
        int lint_passed
        text pause_reason
        text review_artifact_path
        text created_at
        text updated_at
        text submitted_at
        int counts_toward_limit
    }

    STATE_EVENTS {
        int id PK
        text vacancy_id FK
        text from_state
        text to_state
        text reason
        text metadata_json
        text created_at
    }

    EMPLOYER_COOLDOWNS {
        text employer_id PK
        text last_vacancy_id
        text cooldown_until
        text reason
        text updated_at
    }

    CHAT_MESSAGES {
        int id PK
        text vacancy_id FK
        text direction
        text text
        text cited_fact_ids_json
        int escalated
        text created_at
    }

    EVAL_RUNS {
        text run_id PK
        text config_name
        real q_at_k
        real precision_at_k
        real recall_at_k
        real token_savings_ratio
        text details_json
        text created_at
    }

    SEEN {
        text vacancy_id PK
        text reason
        real expires_at
    }

    MANUAL_QUEUE {
        text vacancy_id PK
        text reason
        text preview
        text action_url
        int viewed
        text created_at
    }

    KV {
        text key PK
        text value
    }

    RESUME_SLOTS {
        text resume_id PK
        text title
        text professional_role
        int visible_to_all
        text updated_at
    }

    EXPERIENCE_VARIANTS {
        text variant_id PK
        text company
        text role_title
        text version_label
    }

    EVIDENCE_FACTS {
        text fact_id PK
        text variant_id FK
        text category
        text exact_claim
        text personal_role
        text verification_status
    }
```

### Ключевой DDL (SQLite WAL — фактически реализован в `storage_sqlite.py`)

```sql
CREATE TABLE IF NOT EXISTS vacancies (
    vacancy_id TEXT PRIMARY KEY,
    employer_id TEXT NOT NULL,
    employer_name TEXT NOT NULL,
    title TEXT NOT NULL,
    area TEXT NOT NULL,
    work_format TEXT NOT NULL,
    salary_from INTEGER,
    salary_to INTEGER,
    salary_currency TEXT NOT NULL DEFAULT 'RUR',
    salary_gross INTEGER NOT NULL DEFAULT 0,
    has_test INTEGER NOT NULL DEFAULT 0,
    response_url TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    published_at TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    vacancy_id TEXT PRIMARY KEY REFERENCES vacancies(vacancy_id) ON DELETE CASCADE,
    employer_id TEXT NOT NULL,
    state TEXT NOT NULL,
    resume_id TEXT,
    tier1_score REAL,
    judge_score REAL,
    fit_bucket TEXT,
    cutoff_failed INTEGER NOT NULL DEFAULT 0,
    cover_letter TEXT,
    lint_passed INTEGER NOT NULL DEFAULT 0,
    pause_reason TEXT,
    review_artifact_path TEXT,
    report_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    submitted_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_applications_state ON applications(state);
CREATE INDEX IF NOT EXISTS idx_applications_employer ON applications(employer_id);
CREATE INDEX IF NOT EXISTS idx_applications_submitted_at ON applications(submitted_at);

CREATE TABLE IF NOT EXISTS state_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vacancy_id TEXT NOT NULL REFERENCES applications(vacancy_id) ON DELETE CASCADE,
    from_state TEXT,
    to_state TEXT NOT NULL,
    reason TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS employer_cooldowns (
    employer_id TEXT PRIMARY KEY,
    last_vacancy_id TEXT NOT NULL,
    cooldown_until TEXT NOT NULL,
    reason TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vacancy_id TEXT NOT NULL REFERENCES applications(vacancy_id) ON DELETE CASCADE,
    direction TEXT NOT NULL,
    text TEXT NOT NULL,
    cited_fact_ids_json TEXT NOT NULL DEFAULT '[]',
    escalated INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eval_runs (
    run_id TEXT PRIMARY KEY,
    config_name TEXT NOT NULL,
    q_at_k REAL NOT NULL,
    precision_at_k REAL NOT NULL,
    recall_at_k REAL NOT NULL,
    token_savings_ratio REAL NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
```

---

## 5. Архитектура Единого профиля (защита от кросс-мутации августа 2026)

С августа 2026 года hh.ru хранит опыт, образование и навыки в **Едином профиле** (до 20 резюме). Редактирование должности в одной записи опыта **перезаписывает её во всех резюме**. Чтобы избежать порчи соседних ролей и ML-штрафа за размытие, в `hh-agent` введена трёхуровневая модель:

1. **`EvidenceFact`** — атомарное, самодостаточное и проверяемое утверждение (с `fact_id`, глаголом действия, `personal_role`, `years_of_experience`, `skills` и `VerificationLevel`: `etk_verified`, `gosuslugi_skill`, `hh_test`, `github_public`, `self_declared`).
2. **`ExperienceVariant`** — отдельная версия одного и того же периода работы, адаптированная под конкретную роль (например, `exp_backend_py` vs `exp_bioinfo_py`, плюс честный отдельный блок `exp_oss_etalon` для собственного открытого проекта).
3. **`ResumeSlot`** — конкретное резюме на hh.ru (`resume_id`, один чёткий заголовок без смешения ролей, `professional_role`, `visible_to_all`, список `experience_variant_ids`, `key_skills`, `updated_at`).

**Инвариант**: `UnifiedProfileAuditor` автоматически проверяет, не разделяют ли два резюме разной специализации один и тот же `ExperienceVariant`, и предупреждает о риске кросс-мутации.

---

## 6. Слой транспортов, безопасность и комплаенс

| Режим | Назначение | Статус | Обработка ограничений |
|---|---|---|---|
| **Mode A: Official OAuth API** | `https://api.hh.ru` с `Authorization: Bearer` и обязательным `HH-User-Agent` (поиск, детали, справочники, аккредитованные интеграции). | Реализован клиент (`OfficialHHApiClient`) + заглушка `OfficialApiSubmitter` | `TokenBucketRateLimiter` + джиттер; экспоненциальный backoff на `429`/`5xx`; при `403` / `captcha_required` — немедленное исключение `HumanInterventionRequired`, переход в `PAUSED_HUMAN_ACTION`. |
| **Mode B: HITL Assisted Co-Pilot** | Режим MVP по умолчанию. Входные данные: фикстуры/экспорты/API-чтение. Выход: Markdown + JSON карточка в `outputs/review_queue/` с прямой ссылкой, выбранным резюме, проверенным письмом и Q&A для ИИ-чата. | **Активен по умолчанию** | Нулевой риск блокировки профиля, 100% соблюдение ToS hh.ru, полная прозрачность и контроль человека (EU AI Act Annex III alignment). |
| **Mode C: MCP & A2A Protocol (2027–2028)** | Внешние AI-ассистенты и будущие агент-к-агенту рекрутинговые протоколы. | Реализован `MCPToolRegistry` | Типизированные контракты без привязки к DOM/браузеру; проверка прав на уровне шлюза. |

### Границы безопасности (Hard Red Lines)

- Никакого обхода CAPTCHA / SmartCaptcha / proof-of-work.
- Никакого stealth-патчинга браузеров, спуфинга отпечатков, подмены `User-Agent` под браузер или использования прокси-ротаторов для обхода `403`.
- Никакого реверс-инжиниринга закрытых мобильных API.
- **152-ФЗ**: `PIIRedactor` гарантирует обезличивание ФИО, email, телефона и мессенджеров до отправки в любой внешний LLM-шлюз.
