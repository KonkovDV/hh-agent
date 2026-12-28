---
title: "22. Оркестрация Gemini 4 (Neon / Hydrogen / Carbon) и экономия токенов и квоты"
doc_id: "22"
status: active
version: "1.11.0"
last_updated: "2026-12-29"
---

[← OSINT 2025–2026](21_HH_OSINT_2025_2026_PUBLICATIONS_AND_SOTA.md) · [Карта документов](README.md) · [Реестр проверок](../CLAIMS_REGISTRY.md)

# 22. Оркестрация Gemini 4 Agents (`Neon` / `Hydrogen` / `Carbon`) и экономия токенов

По официальным карточкам **Google Cloud · Gemini 4 Agents (1 декабря 2026)** в [`src/hh_agent/infrastructure/llm_providers.py`](../src/hh_agent/infrastructure/llm_providers.py) и [`runtime_config.py`](../src/hh_agent/infrastructure/runtime_config.py) внедрена 3-ролевая архитектура экономии токенов и квоты:

## 1. Разделение ролей и тарифов Gemini 4

| Модель | Роль в конвейере `hh-agent` | Уровень мышления по умолчанию | Диапазон уровней | Тариф (вход / выход / кэш префикса за 1M) |
|---|---|---|---|---|
| **`gemini-4-hydrogen`** | Массовое извлечение, классификация, оценка критериев (`criterion_eval`), быстрые ответы чата (`chat_reply`) | `HIGH` (в `hh-agent` понижается до `LOW` для критериев и `MEDIUM` для чата) | `LOW` → `XHIGH` | `\$1.50` / `\$7.50` / `\$0.075` (**в 2× дешевле Neon**) |
| **`gemini-4-neon`** | Планирование многошаговых сценариев и финальная верификация (`plan_verify`) | `HIGH` | `LOW` → `XHIGH` (`XHIGH` только для сложных многофайловых задач) | `\$3.00` / `\$15.00` / `\$0.15` |
| **`gemini-4-carbon`** | Глубокие длинные задачи: сложный юридический/архитектурный/компенсационный разбор (`deep_analysis`) | `MEDIUM` | `LOW` → `HIGH` (**`XHIGH` не поддерживается**) | `\$4.00` / `\$20.00` / `\$0.20` |

## 2. Внедрённые механизмы экономии токенов, квоты и защиты от `HTTP 400`

1. **Автороутинг по типу задачи (`resolve_task_route`, `C-154`):**
   - При базовой модели `gemini-4-neon` или `gemini-4-carbon` рутинные вызовы `criterion_eval` автоматически перенаправляются на **`gemini-4-hydrogen` + `reasoning_effort="low"`** (экономия 50–62% на цене токена + кратное сокращение reasoning-токенов), а `chat_reply` — на **`medium`**.
   - Явные переменные окружения `LLM_EXECUTOR_MODEL`, `LLM_PLANNER_MODEL`, `LLM_DEEP_MODEL` (и поля `[llm]` в TOML) позволяют гибко переопределить любую роль.
2. **Предотвращение `HTTP 400` на Gemini 4 (`normalize_gemini4_effort`, `C-154`):**
   - `minimal` и `none` автоматически приводятся к `low` (на Gemini 4 значения `MINIMAL` и `thinking_budget` возвращают `HTTP 400`).
   - Для `gemini-4-carbon` значение `xhigh` автоматически понижается до `high`.
   - Параметр `temperature` для семейства Gemini 4 **не передаётся**; структурированный вывод задаётся через `response_format={"type": "json_object"}`.
3. **Implicit Prefix Caching (`>= 4 096` токенов, `\$0.15/1M`, `C-155`):**
   - В `evaluate_criterion()` и `generate_chat_reply()` **статичный префикс** (`Факты профиля`) размещается строго **до** переменного текста критерия/вопроса, а `system_prompt` фиксирован побайтно.
   - Поверх серверного кэширования префикса действует локальный SHA-256 `llm_cache` в SQLite («лучший запрос к LLM — не отправленный»).
4. **Защитный стоп после 2 подряд ошибок (`max_consecutive_failures=2`, `C-156`):**
   - При 2 подряд отказах провайдера (исчерпание квоты `429`, ошибка ключа `401`, таймаут) адаптер немедленно прекращает повторные сетевые попытки (`quota_guard_tripped=True`) и переключает остаток батча на детерминированный `LocalHeuristicLLMProvider`.
   - Явные `HTTP 400/401/403` не ретраятся, экономя время и лимиты.
5. **Учёт расхода токенов (`usage_summary()`, `C-155`):**
   - Считает `calls_sent`, `cache_hits`, `fallback_hits`, `prompt_tokens`, `completion_tokens`, `cached_tokens`, `estimated_cost_usd` и разбивку `by_model` без сохранения ПДн.
