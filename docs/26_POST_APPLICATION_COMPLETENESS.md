# 26. Post-Application Completeness (`v1.16.0`)

[← Карта документов](README.md) · [Измерение качества](evaluation.md) · [Пре-регистрация holdout](preregistration.md) · [Реестр утверждений](../CLAIMS_REGISTRY.md)

Начиная с `v1.16.0`, `hh-agent` закрывает разрыв после перехода отклика в `SUBMITTED`: добавлены пять чистых stdlib-модулей (строго `draft-only` / `HITL`, без автоотправки и без изменения 16-состоятельного FSM), 4 новых read-only MCP-инструмента (`24 → 28`), вкладка **«After Apply»** в Web Control Center и 6 дополнительных граничных мутаций (`9/9 → 15/15`).

## 1. Модули и границы доверия

| Модуль | Назначение | Инвариант безопасности |
|---|---|---|
| [`story_bank.py`](../src/hh_agent/application/story_bank.py) | Накопительный банк STAR+R историй (`Situation`, `Task`, `Action`, `Result`, `Reflection`) из фактов отправленных откликов | `adapt_story` проверяется `ClaimVerifier` строго по `story.fact_ids`; `self_declared`-факты отклоняются при `require_verified=True` |
| [`followup.py`](../src/hh_agent/application/followup.py) | График напоминаний (3 дня после отправки, 7 дней после интервью, 14 дней на стадии оффера) и черновики писем | `auto_send=False`, `draft_only=True`; блокируется на `PAUSED_HUMAN_ACTION`; Zero-PII |
| [`reply_watch.py`](../src/hh_agent/application/reply_watch.py) | Детерминированный классификатор ответов (`INTERVIEW_INVITE`, `REJECTION`, `REQUEST_MORE_INFO`, `SALARY_QUESTION`, `GHOST`) с учётом NegEx | Никогда не меняет `application.state` автоматически; `GHOST` требует `>= 30` дней тишины |
| [`ghost_jobs.py`](../src/hh_agent/application/ghost_jobs.py) | Детектор переопубликаций (`employer_id`, схожесть заголовка, новая `published_at`, архивная старая) и зависших вакансий `> 30` дней | Строго advisory (`GHOST_JOB_RISK` / `POSSIBLE_REPOST`), не жёсткая блокировка |
| [`offer_stage.py`](../src/hh_agent/application/offer_stage.py) | `ContractCompanion` (`comp`, `benefits`, `ip`, `non_compete`, `termination`, `equity` + вопросы юристу) и `SalaryGapAnalyzer` | Дисклеймер «не является юридической консультацией» в каждом ответе; `delta_net_rub` в целых рублях без округления |

## 2. Академические опоры и закрытие пробелов

- **Signaling Theory (Spence, 1973)** и **Ghost Resumes / Institutional Credentials (Tufte, 2026):** `StoryBank` различает подтверждённые источники (`hh_test`, `gosuslugi_skill`, `etk_verified`) и `self_declared`, позволяя отклонять неподтверждённые факты.
- **Online Reputation Systems in the AI Era (Yao, 2026):** опора на верифицируемые и проверяемые факты (`ClaimVerifier`) вместо шаблонных обещаний.
- **W3C VC 2.0 `eddsa-jcs-2022` и Trust Layer (Velocity Network):** дополняет существующие `vc_eddsa_jcs.py` и `a2a_protocol.py` в цикле подготовки к интервью и переговоров по офферу.
- **Сравнение с `career-ops`, `Dossier`, `Resume-Matcher`:** закрыты критические пробелы post-application (Story Bank, Follow-up Cadence, Reply Watch, Ghost Jobs repost detection, Contract Companion, Salary Gap Analyzer) при сохранении нулевых runtime-зависимостей, локального хранения и строгого `HITL`.

## 3. Команды CLI и MCP

```bash
hh-agent story-bank list
hh-agent story-bank adapt "Расскажите о сложном проекте"
hh-agent followup schedule --vacancy-id <id> --db outputs/demo.db
hh-agent followup draft --vacancy-id <id> --db outputs/demo.db
hh-agent reply classify --vacancy-id <id> --text "Приглашаем на интервью"
hh-agent ghost-jobs scan --vacancies data/fixtures/sample_vacancies_osint.json
hh-agent offer read --file contract.txt
hh-agent offer salary-gap --desired 174000 --offered 199943 --gross
```

Новые read-only MCP-инструменты (всего **28**): `adapt_interview_story`, `plan_followup_schedule`, `analyze_contract_clauses`, `compute_salary_gap`.
