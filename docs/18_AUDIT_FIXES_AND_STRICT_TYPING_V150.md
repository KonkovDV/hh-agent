---
title: "18. Исправления глубокого аудита, строгая типизация и мультидоменная таксономия (v1.5.0)"
doc_id: "18"
status: active
version: "1.5.0"
last_updated: "2026-12-27"
---

[← Карта документов](README.md) · [README](../README.md) · [ARCHITECTURE](../ARCHITECTURE.md) · [← 17](17_LIVE_HH_RU_DEPLOYMENT_AND_OLLAMA_V140.md)

# 18. Исправления глубокого аудита, строгая типизация и мультидоменная таксономия (`v1.5.0`)

Релиз закрывает все подтверждённые пункты `P0` и `P1` глубокого аудита и независимого прогона **Codex CLI (`gpt-6-luna`, `reasoning = "max"`)** без добавления внешних зависимостей (`dependencies = []`).

## 1. Закрытые логические и данные-дефекты (`P0`)

| ID | Проблема | Решение в `v1.5.0` |
|---|---|---|
| **A-01 / S-10** | При переходе `SUBMITTED -> VIEWED/INVITED/REJECTED` счётчик `pulls` в `ThompsonSamplingRouter` оставался `0`, а Web UI обновлял только руку `direct_tech_bullets`. | Добавлена версионируемая миграция SQLite `PRAGMA user_version = 2` (`applications.letter_style`, `applications.bandit_pull_counted`); `update_arm_incremental()` принимает `pull_already_counted` и учитывает первый переход из `SUBMITTED`; Web UI обновляет реально сохранённую руку `rec.letter_style` атомарно в одной транзакции. |
| **A-02** | `SQLiteStateRepository.upsert_vacancy()` не обновлял `employer_id`, `employer_name`, `salary_currency`, `salary_gross`, `published_at` в `ON CONFLICT`. | Обновление всех изменяемых метаданных вакансии добавлено в `ON CONFLICT(vacancy_id) DO UPDATE SET` — расчёт НДФЛ 13–22% (`net_from()`) и возраста всегда опирается на актуальные данные. |
| **A-03** | `UnifiedProfileAuditor`, `HH8ReaderDigitalTwin` и `ZeroFabricationResumeAdapter` расходились на заголовках со стеком в скобках и не делили проверки `MISSING_DESIRED_SALARY` и `CROSS_SLOT_METRIC_CONFLICT`; также `resume_adapter.py` не учитывал `personal_role` при truth-grounding собственного текста фактов. | Выделен чистый модуль [`domain/profile_rules.py`](../src/hh_agent/domain/profile_rules.py) (`has_multi_role_title`, `find_missing_salary_slot_ids`, `find_timeline_conflicts`, `find_metric_conflicts`), подключённый во всех трёх модулях; `resume_adapter.py` включает `f.personal_role` в `cand_known_tokens`. |
| **A-04** | `KNOWN_TECH_TERMS` содержал 54 термина без робототехники, embedded, ML/DS и QA. | Создан версионируемый словарь [`data/tech_taxonomy.json`](../src/hh_agent/data/tech_taxonomy.json) по 7 доменам (`backend`, `robotics_embedded`, `data_ml`, `devops_sre`, `qa`, `bioinformatics`, `product_erp`), загружается через `importlib.resources`; сохранена обратная совместимость `KNOWN_TECH_TERMS` и `SYNONYM_MAP`. |
| **A-05** | `redraft_awaiting()` жёстко фиксировал `direct_tech_bullets` и старый `resume_id`. | Добавлены параметры `letter_style: str \| None = None` и `reselect_slot: bool = False`, с сохранением выбранной руки и слота в SQLite и `StateEvent(DRAFT_REGENERATED)`. |

## 2. Безопасность, UX и дедупликация (`P1`)

- **`S-01`:** Единый `parse_dotenv_lines()` (`utf-8-sig`) в `runtime_config.py`, переиспользуется в `load_dotenv_file()` и `mcp_bridge.py`.
- **`S-02`:** `/api/state` больше не раскрывает локальный путь `db_path` — возвращается только `db_name`.
- **`S-03`:** В Web UI (`renderQueue()`) отображаются `employer_name`, `letter_style`, длина письма и кнопка **«Перегенерировать»** (`POST /api/applications/{id}/redraft`).
- **`S-04`:** Общая логика `POST /mcp` и `DELETE /mcp` вынесена в `handle_mcp_http_post()` / `handle_mcp_http_delete()` в `mcp_http.py` и переиспользуется из `web_dashboard.py`.
- **`S-05`:** Канонический `safe_equal_str()` определён в `safety/mandate_outbox.py` и реэкспортируется в `mcp_http.py` и `notifiers.py`.
- **`S-07`:** Все захардкоженные копии версии в `src/` заменены на `from hh_agent import __version__` (литерал оставлен только в `mcp_server.py` `serverInfo.version`, который контролирует `scripts/lint_claims.py`).
- **`S-08`:** `SplitConformalClassifier.fit()` проверяет бинарность меток `{0, 1}` (отклоняя `bool` и произвольные числа) и выставляет `low_sample_warning=1.0` при `n < 20`.
- **`S-09`:** `StreamableHTTPBridge.__init__()` принимает только схемы `http`/`https` (fail-closed `ValueError`).
- **UX CLI:** Добавлен флаг `hh-agent --version` (выводит `hh-agent 1.5.0` и завершается с кодом `0`).

## 3. Строгая типизация (`Q-01`), упаковка и Dependabot (`Q-05`)

- Исправлены все `9` ошибок `mypy --strict` в `hh_api_adapter.py`, `mirror_judge.py`, `storage_sqlite.py`, `sandbox_eval.py`, `notifiers.py` и `pipeline.py`.
- В `pyproject.toml` включён `strict = true`, добавлен маркер PEP 561 [`src/hh_agent/py.typed`](../src/hh_agent/py.typed) и `[tool.setuptools.package-data]` (`py.typed`, `data/*.json`).
- В `.github/dependabot.yml` добавлен `ignore` для минорных/мажорных обновлений `python` выше `3.12`, чтобы обновления digest оставались зелёными на LTS `python:3.12-slim`.

## 4. Границы и статус проверок

- Результаты симуляторов, песочницы и витрины GitHub Pages по-прежнему относятся исключительно к синтетическим фикстурам `data/fixtures/`.
- Валидация живого контейнера и полный чеклист проверок зафиксированы в `CHANGELOG.md` и `CLAIMS_REGISTRY.md` (`C-95`–`C-104`).
- Оставшиеся задачи этапа `v1.6.0`–`v2.0.0` (унификация CLI дефолтов, мультидоменный `sandbox_multidomain.json`, расширение coverage gate в CI и модульная декомпозиция `web_dashboard.py` / `cli.py`) описаны в [`04_MVP_ROADMAP_2027_2028.md`](04_MVP_ROADMAP_2027_2028.md).
