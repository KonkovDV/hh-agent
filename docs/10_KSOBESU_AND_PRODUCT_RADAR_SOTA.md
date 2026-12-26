---
title: "10. «К Собесу!» и экосистема Product Radar: перенос SOTA-решений"
doc_id: "10"
status: active
version: "1.0.0"
last_updated: "2026-12-26"
---

[← Карта документов](README.md) · [README](../README.md) · [← 09](09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md) · [11 →](11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md)

# «К Собесу!» и экосистема Product Radar: перенос SOTA-решений в `hh-agent v0.8.0`

Документ подводит итог исследования проекта **«К Собесу!»** (`roadtosobes.ru` / `к-собесу.рф`, основатель Георгий Баканов — ex-Product ВТБ и Door407, **«Продукт недели #1»** в 161-м наборе Product Radar, декабрь 2026) и смежных продуктов поиска работы на **Product Radar** и российском HR-Tech рынке.

---

## 1. Разбор проекта «К Собесу!» и ключевых инсайтов

По открытым источникам (карточка и комментарии Product Radar, `roadtosobes.ru`, обзоры):

- **Единый базовый профиль → адаптивные копии под вакансию.** Кандидат один раз описывает опыт, а под каждую роль переупаковывает формулировки без дублирования версий.
- **Zero-Fabrication переупаковка под ATS.** Прямая позиция Георгия Баканова: *не выдумывать несуществующий опыт*, а точно подать и переставить реальные навыки под ключевые слова вакансии.
- **Оценка готовности по 10-балльной шкале** до отправки отклика (покрытие ключей, метрики, структура, отсутствие «нейросетевого» канцелярита).
- **Преодоление поломанной 2-колоночной вёрстки hh.ru PDF.** Простая одноколоночная структура критична для стабильного разбора корпоративными ATS-парсерами.
- **Многоканальность и STAR-истории** (импорт из разных площадок/TG, подготовка сопроводительных писем и STAR-кейсов).

В `hh-agent v0.8.0` все эти принципы реализованы **детерминированно, бесплатно и оффлайн** на чистом Python 3.12 stdlib ([resume_adapter.py](../src/hh_agent/application/resume_adapter.py), [interview_prep.py](../src/hh_agent/application/interview_prep.py), [radar_tools.py](../src/hh_agent/application/radar_tools.py)).

---

## 2. Сравнительная матрица продуктов Product Radar и RU HR-Tech vs `hh-agent v0.8.0`

| Продукт / Сервис | Категория и сильная сторона | Что взято в `hh-agent v0.8.0` | Что осознанно отклонено и почему |
|---|---|---|---|
| **«К Собесу!»** (`roadtosobes.ru`, #1 Product Radar #161) | Единый профиль, ATS-адаптация без выдумки, оценка `/10`, защита от «нейросетевости», STAR | `ZeroFabricationResumeAdapter`, 5-осевой ATS Score `/10`, одноколоночные Markdown/HTML, STAR-банк | Платные «собескоины» / закрытый облачный LLM (у нас локальный stdlib и `ru_cloud_only`) |
| **«Предсобес»** (`predsobes.ru`, Product Radar) | Карта тем по вакансии, симуляция интервью с разбором без готовых ответов | `InterviewPrepEngine`: `topic_map`, `five_minute_traps`, `mock_questions` с рубриками, `evaluate_mock_answer` | — |
| **«Сопровод»** (`soprovodai.ru`, Product Radar) | Сбор вакансий из TG-каналов с прямыми контактами, канбан-трекер откликов | `TelegramVacancyParser` и `KanbanTrackerEngine` (5 колонок + оффлайн XSS-safe HTML) | Слепая генерация без `ClaimVerifier` / `AntiSlopLinter` |
| **«HHBro»** (`hhbro.ru`, Habr / RU HR-Tech) | Детектор скрытых рисков вакансии, % мэтча, переговорный бриф | `VacancyRedFlagDetector` (8 категорий + проверочные вопросы) и `SalaryNegotiationBrief` | Закрытый бэкенд и браузерная привязка |
| **«re-sume.ru»** (Product Radar / аналоги) | Быстрый одноколоночный ATS-friendly конструктор | Print-ready `single_column_html` без таблиц и иконок (`@media print`) | — |
| **«JobRemind»** (vc.ru / трекеры) | Напоминания и контроль этапов после отклика | `FollowUpReminder` (`URGENT_CHAT_SLA > 15 мин`, `FOLLOWUP_AFTER_VIEW > 3 дн.`, `STALE > 7 дн.`, `PENDING_HITL_DECAY > 24 ч`) | — |
| **«Hirify» / Dream offer finder** (Product Radar) | Нишевый мониторинг ролей и прямых ссылок | Заложено через мульти-источниковый `TelegramVacancyParser` + существующий `EmployerOSINTEngine` | — |
| **«Wurk»** (`wurk.me`, Product Radar) | Массовый свайп-метчинг без резюме | Не применимо к глубокому IT/R&D-найму | Отклонено: противоречит precision-first стратегии `v0.5.0` |
| **«Sobes.tech»** | Live-подсказки во время живых созвонов (аудио/экран) | Взята только законная часть: *предварительная* подготовка | **Отклонено:** live-читерство во время реального собеседования |

---

## 3. Полный end-to-end конвейер соискателя (`hh-agent v0.8.0`)

```mermaid
flowchart TD
    HH["hh.ru API / фикстуры"] --> NORM["Нормализация и Sharding"]
    TG["Telegram-посты (TelegramVacancyParser)"] --> NORM
    NORM --> RF["VacancyRedFlagDetector (8 рисков + ТК РФ ст. 3/64)"]
    RF --> OSINT["EmployerOSINTEngine + Holding Resolver + RRF"]
    OSINT --> PORT["PrecisionPortfolioPlanner / OnlineQuotaAllocator"]
    PORT --> ADAPT["ZeroFabricationResumeAdapter (ATS /10, одноколоночный HTML/MD)"]
    ADAPT --> JUDGE["MirrorHHJudge + Notary (OFF == ON) + Anti-Slop #1..#6"]
    JUDGE --> HITL["HITL карточки + MandateAuthority + ACID SQLite + Outbox"]
    HITL --> KB["KanbanTrackerEngine (5 колонок + SLA-напоминания)"]
    KB --> PREP["InterviewPrepEngine (Topic Map, STAR, Mock Rubric, ЗП-бриф)"]
```

---

## 4. Фактические результаты верификации CLI (`hh-agent v0.8.0`)

Команды выполнены из корня репозитория на Python 3.12.10 (`EXIT_CLI=0`, `EXIT_LINT=0`):

- **`adapt-resume --vacancy-id osint_fintech_fresh`**:
  - `base_resume_id`: `res_python_backend`, `truth_grounded`: `true`, `ungrounded_rejected`: `[]`
  - `ats_score.total_score_10`: **`8.51`** (`keyword_coverage=10.0`, `metrics_xyz=5.0`, `action_verbs=6.75`, `ats_structure=10.0`, `human_naturalness=10.0`, `missing_keywords=[]`)
  - HTML-экспорт: `outputs/resume_ats.html`
- **`prep-interview --vacancy-id osint_csp_bio`**:
  - `topics=10`, `star_stories=3`, `mock_questions=10`, `five_minute_traps=[]`
  - `salary_brief`: вилка net `120000–200000 ₽`, целевой `180000 ₽`, рекомендуемый якорь **`184000 ₽`**
  - `4` вопроса работодателю из OSINT соседних вакансий (`airflow, apptainer, clickhouse, dagster`, «закрытый контур», «бронь от мобилизации», «российское гражданство»)
  - JSON-экспорт: `outputs/prep.json`
- **`parse-tg --channel "@python_jobs_ru"`**:
  - `vacancy_id`: `ext_telegram_f391432a`, `employer_name`: `ФинТех Стартап`, `work_format`: `remote`, `salary`: `250000–340000 RUR net`
  - `key_skills`: `["docker", "fastapi", "postgresql", "python"]`, `direct_contacts`: `["@hr_fintech_lead"]`
  - `red_flags`: `risk_score=0.28` (`MEDIUM`), найден `UNPAID_OVERTIME_BURNOUT` («переработки») с проверочным вопросом работодателю
- **`kanban --db outputs/demo.db`**:
  - `total_cards=8`, `counts_by_column={"TO_REVIEW": 5, "APPLIED": 0, "ENGAGED": 0, "INVITED": 0, "CLOSED": 3}`
  - HTML-экспорт: `outputs/kanban.html`

> **Честные границы:** `TelegramVacancyParser` использует детерминированные регулярные выражения (сложные посты без явных маркеров могут требовать ручного уточнения `company`/`salary` по `parsing_warnings`); `ZeroFabricationResumeAdapter` выдаёт print-ready одноколоночный HTML/Markdown, а экспорт в PDF выполняется печатью браузера без сторонних библиотек; `InterviewPrepEngine` не выполняет перехват аудио или live-подсказки во время звонка.
