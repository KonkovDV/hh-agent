---
title: "24. SOTA 2026: Master Fact Ledger, слияние резюме, CAR/STAR-коуч и круговая проверка ATS"
doc_id: "24"
status: active
version: "1.13.0"
last_updated: "2026-12-29"
---

[← Карта документов](README.md) · [README](../README.md) · [← 23](23_SIMPLIFICATION_LAUNCH_ARCHITECTURE_AND_OPTIMIZATION.md) · [Оценка качества](evaluation.md)

# 24. SOTA 2026: Master Fact Ledger, слияние резюме, CAR/STAR-коуч и круговая проверка ATS (`v1.13.0`)

Документ фиксирует архитектурные и алгоритмические улучшения релиза `v1.13.0`, объединяющие мировые практики open-source систем 2026 года (`Resume-Matcher`, `ResumeForge` Fact Ledger, `cv-tailor` Numerical Whitelisting & CAR/STAR Coaching, `lucidcv` Multi-Parser ATS Verification, «К Собесу!») с инженерным укреплением жизненного цикла автопилота, экспресс-разбора и истории профиля (`PR #11`–`#13`).

---

## 1. Мировые практики SOTA 2026 и решение для `hh-agent`

| Практика SOTA 2026 | Источник / ориентир | Реализация в `hh-agent v1.13.0` |
|---|---|---|
| **Multi-Resume Master Fact Ledger (`D2`)** | `Resume-Matcher`, `subho57/resume-tailor`, «К Собесу!» | [`profile_merge.py`](../src/hh_agent/application/profile_merge.py): `merge_candidate_profiles()`, CLI `hh-agent merge-resumes` (`--preview` / `--confirm`), Web `/api/profile/merge-preview` и `/api/profile/merge` + атомарные снимки [`profile_history.py`](../src/hh_agent/infrastructure/profile_history.py) (`C-160`). |
| **Zero-Fabrication CAR / STAR & Personal-Role Coach (`D3`)** | `ResumeForge`, `cv-tailor`, *Management Science* 2026 | [`fact_coach.py`](../src/hh_agent/application/fact_coach.py): `audit_fact_ledger_star_car()` (CLI `coach-facts`, Web `/api/profile/coach-facts`, поле `fact_coach` в `express.py`, визуальный разбор в [`site/try.js`](../site/try.js)) — выявляет размытое «участвовал/мы», пассивные обязанности и голые `%` без выдумывания цифр (`C-161`). |
| **Multi-Parser ATS Round-Trip & Numerical Whitelisting (`E2`)** | `lucidcv`, `hamza-bou21/cv-tailor` | [`ats_templates.py`](../src/hh_agent/application/ats_templates.py): `extract_docx_plain_text()` + `verify_ats_roundtrip()` (CLI `verify-ats`, Web `/api/ats-verify/<id>`) — парсит `word/document.xml`, проверяет отсутствие таблиц/многоколоночности, сохранность кириллицы и всех `exact_claim`, нераскрытие скрытых контактов и строгий whitelist чисел (`C-162`). |
| **Domain-Coverage Gate против регрессии ранжирования (`C4`)** | [`20_AGI_FIRST_PRINCIPLES_AND_SOTA_PLAN_2026_2028.md`](20_AGI_FIRST_PRINCIPLES_AND_SOTA_PLAN_2026_2028.md) §5.1 | [`sandbox_eval.py`](../src/hh_agent/application/sandbox_eval.py): `SandboxConfig.min_criteria_for_reorder` (`--min-criteria-for-reorder`) запрещает пересортировку по разреженным совпадениям (`< 5` критериев), поднимая чистую сортировку на смешанной выборке с `0.584 → 0.792` при сохранении `1.000` на основной (`C-163`). |
| **`schema.org/JobPosting` + `validThrough` из HTML `hh.ru`** | `basovdanil/hh-vacancy-check` (`topics/headhunter`, дек. 2026) | [`radar_tools.py`](../src/hh_agent/application/radar_tools.py): `parse_hh_jobposting_html()` (CLI `check-vacancy-html`, `express --vacancy-file`, Web `/api/express`, `site/try.js`) оценивает срок по сохранённому содержимому (`OPEN` / `CLOSED_EXPIRED` / `CLOSED_NO_JSONLD` / `UNKNOWN_DATES`), игнорируя скрытую шаблонную фразу «Вакансия в архиве» в вёрстке `hh.ru` (`C-164`). |
| **Спорные вилки «только потолок», валюты СНГ и `--compact` для агентов** | `xelsing1991-maker/hh-local` («Вектор»), `HollowWonder/hh-job-tracker`, `danialyermekov/careerflow-cli`, `AndreyTepaykin/job-mcp` | `CEILING_ONLY_SALARY_FORK` в `VacancyRedFlagDetector`, `normalize_salary_to_rub()` (`KZT`, `BYN`, `USD`, `EUR` → `RUB` gross/net), `hh-agent express --compact` (сводка без полного текста письма) и переносимый [`examples/skills/hh-agent/SKILL.md`](../examples/skills/hh-agent/SKILL.md) (`C-165`). |

---

## 2. Архитектура слияния нескольких резюме (`profile_merge.py`)

У большинства опытных специалистов накоплено 2–3 варианта резюме (например, инженерное, управленческое и проектно-аналитическое). Прямая замена файла теряла редкие факты и отдельные ролевые слоты.

```mermaid
flowchart LR
    CV1["Резюме 1 (.docx / JSON / .md)"] --> ER["Entity Resolution (company, role_title)"]
    CV2["Резюме 2 (.docx / JSON / .md)"] --> ER
    CUR["Текущий профиль (--include-current)"] --> ER
    ER -->|"Совпали даты"| DEDUP["Единый ExperienceVariant"]
    ER -->|"Разные даты"| CONF["Оба варианта + явный DateConflict"]
    DEDUP --> FL["Master Fact Ledger (NFC-дедупликация + union навыков + лучший VerificationLevel)"]
    CONF --> FL
    FL --> SL["Сохранение ролевых ResumeSlot -> атомарный снимок profile_history.py"]
```

Ключевые гарантии:
1. **Нулевая потеря ролевых слотов:** одноимённые слоты `(title, professional_role)` объединяют навыки и ссылки на опыт, а разноимённые (например, `Python Backend` и `Tech Lead`) сохраняются параллельно для `ResumeSlotSelector`.
2. **Честные конфликты дат:** если по одной паре `(company, role_title)` в разных файлах указаны разные периоды работы, программа не угадывает «правильную» дату, а сохраняет оба варианта и возвращает список `date_conflicts` на предварительном просмотре.
3. **Транзакционная история (`PR #13`):** запись объединённого профиля проходит через `profile_history.save_profile_json(..., expected_revision=...)` — сбой создания снимка не повреждает текущий профиль, а откат сверяет полный SHA-256 снимка.

---

## 3. Сквозное согласование `Express`, очереди и автопилота (`PR #11`–`#12`)

- **Единые правила черновика (`express.py` + `draft_review.py`):** `analyze_vacancy_express()` выбирает слот и вызывает судью не более одного раза, отсекает архив до скоринга, не генерирует письмо при внешней форме, тесте, высоком риске (`PAYMENT_FROM_CANDIDATE`) или слабом совпадении и возвращает `cover_letter.status` (`draft` / `withheld` / `rejected`), `evidence` и `fact_coach`.
- **Детерминированный жизненный цикл `AutopilotController` (`autopilot.py`):** исключены параллельный запуск фонового и разового циклов, обработка запоздавших результатов после `stop()` и автоповторы после ошибки OAuth или `UncertainSubmissionError`.
