---
title: "29. Инженерный справочник по экономии токенов и квоты (код, логи, MCP, сессии 2027)"
doc_id: "29"
status: active
version: "1.21.1"
last_updated: "2027-01-02"
---

[← Карта документов](README.md) · [README](../README.md) · [← 22](22_GEMINI4_MULTI_ROLE_ORCHESTRATION_AND_TOKEN_OPTIMIZATION.md) · [← 28](28_COMPETITOR_OSINT_PRODUCT_RADAR_AND_MONETIZATION_2027.md)

# 29. Экономия токенов и квоты при работе с кодом и логами

Практический 6-уровневый протокол нулевого расхода LLM-токенов на разведку, валидацию и чтение логов в `hh-agent` (Antigravity / ChatGPT Codex CLI / Claude Code). Все инструменты — чистый Python 3.12+ stdlib (`dependencies = []`).

## 1. Замеренный базовый бюджет (`check_skill_budget.py --context-audit`)

Фактический замер на `main` (`232864e`):

| Источник контекста | Размер | Оценка токенов | Оптимизация |
|---|---:|---:|---|
| `AGENTS.md` | `4 924 B` (49 строк) | `~1 090` | Компактный контракт вместо чтения монолитов |
| `examples/skills/hh-agent/SKILL.md` (метаданные) | — | `40` | Бюджет `<= 100` токенов; рецепты вынесены в `references/` |
| `MCP full` (28 инструментов) | `22 583 B` | `~5 646` | Только когда нужны все 28 схем |
| `MCP core` (8 инструментов + `discover_tools`) | `7 274 B` | `~1 819` | **`−67,8%`** стартового налога в каждом ходе |
| `gen_repo_map.py` (весь `src/` + `scripts/`) | `20 884 B` | `~5 967` | С `--query` / `code_slice.py` — десятки строк вместо файла |

После декомпозиции `web_dashboard.py` (PR #61: `3 901 → 1 525`) и `cli.py` (PR #62: `3 458 → 516`) в `src/hh_agent/` осталось только 6 файлов длиннее 1 200 строк (`ui_assets.py`, `mcp_server.py`, `web_dashboard.py`, `storage_sqlite.py`, `blind_eval.py`, `hh_engine_twin.py`) — их следует читать **исключительно срезами через `code_slice.py`**.

## 2. Шесть уровней экономии квоты

### Уровень 1 — AST-навигация вместо чтения файлов целиком (`scripts/code_slice.py` и `gen_repo_map.py`)

```bash
python scripts/gen_repo_map.py --ranges --query blind_eval   # поиск файла и диапазонов
python scripts/code_slice.py --outline src/hh_agent/application/blind_eval.py
python scripts/code_slice.py --symbol src/hh_agent/application/blind_eval.py::_gwet_ac1 --with-imports
python scripts/code_slice.py --refs redact_public_fields --dir src/hh_agent --max-hits 20
python scripts/code_slice.py --diff-symbols origin/main      # только затронутые AST-символы
```

- `--outline` возвращает сигнатуры, номера строк и первую строку docstring **без тел функций**.
- `--symbol ... --with-imports` отдаёт одну функцию/метод и **только реально используемые ею импорты**.
- `--refs` парсит AST, полностью исключая шум из комментариев и строковых литералов.
- `--diff-symbols` превращает большой `git diff` в компактную JSON-карту изменённых функций.

### Уровень 2 — Детерминированная дистилляция логов (`scripts/log_distill.py`)

Каждый сырой вывод `gh run watch`, `pytest -vv`, `python -m build` или `docker build` содержит 80–97% повторяющегося шума (кадры обновления статуса, библиотечные фреймы `site-packages`/`_pytest`, копирование файлов, ANSI-коды, `\r`-перезаписи прогресс-баров). `log_distill.py` сжимает их за **0 токенов LLM** и **fail-closed** маскирует секреты (`Bearer`, `gh*`, `sk-`, `AIza`, `AQ.Ab`, `.env`-переменные, email, телефоны):

```powershell
# PowerShell 5.1
gh run view 53268455909 --log-failed | python scripts/log_distill.py --profile ci --json
python -m pytest -q --tb=short | python scripts/log_distill.py --profile pytest
python -m build --no-isolation | python scripts/log_distill.py --profile build --json
```

### Уровень 3 — Единый шлюз проверок (`scripts/agent_gate.py`)

- В цикле разработки вызывайте `--tier fast --json` (2–12 с, diff `ruff`/`mypy`/`pytest`/`check_mutations --changed`).
- Полный `--tier pr --json` запускайте **ровно один раз** перед открытием PR (`{"ok":true}` занимает `< 80 B`).
- При падении `format_compact_report()` автоматически пропускает вывод через `log_distill.distill_log()` — первопричина ошибки и строка `AssertionError` сохраняются без обрезания хвостом `[-500:]` и без утечки секретов.

### Уровень 4 — MCP-профили и компактный JSON

- Для ежедневного поиска работы (Operator Mode) подключайте `hh-agent-mcp --tool-profile core` (экономия **`−67,8%`** стартовой схемы, доступ к остальным 20 инструментам открывается по запросу через `discover_tools`).
- Все ответы MCP используют `_compact_json()` (без отступов и лишних пробелов) и Zero-PII поля.

### Уровень 5 — Геометрия кэширования префикса и ролевой роутинг LLM

- Подробности по Gemini 4 (`gemini-4-hydrogen` с `LOW`/`MEDIUM` для рутинных вызовов, `neon` для планирования, `carbon` для сложного разбора, Implicit Prefix Caching и стоп-кран после 2 подряд ошибок) см. в [главе 22](22_GEMINI4_MULTI_ROLE_ORCHESTRATION_AND_TOKEN_OPTIMIZATION.md).
- Статичные инструкции и факты профиля размещаются строго **до** переменного текста задачи; локальный SQLite `llm_cache` (SHA-256) предотвращает повторные вызовы.

### Уровень 6 — Дисциплина сессий и батчинга

1. **Разделяйте роли:** Operator Mode (триаж вакансий через `core` MCP без чтения `src/`) ≠ Maintainer Mode (правки кода в отдельном `git worktree`).
2. **Параллельте независимые чтения и команды:** каждый лишний ход пересылает всю историю диалога (квадратичный рост входных токенов $\sum_{t=1}^{T} L_t$).
3. **Не используйте короткие циклы опроса:** запускайте `gh pr checks --watch --interval 30` / `gh run watch --exit-status` одной командой вместо 10 ручных проверок статуса.
4. **Чистите контекст на рубеже задач:** при переходе к новому релизу/пилоту или при остатке 5-часовой квоты `<= 15%` делайте 5-строчный handoff и начинайте свежую сессию.

## 3. Быстрый чек-лист перед каждой задачей

- [ ] Запустить `python scripts/check_skill_budget.py --context-audit` после крупных изменений MCP, `AGENTS.md` или `SKILL.md`.
- [ ] Открывать файлы `> 400` строк через `code_slice.py --outline` / `--symbol` вместо полного `read_file`.
- [ ] Пропускать любые длинные логи (`pytest`, `build`, `docker`, `gh`) через `log_distill.py` до передачи в контекст LLM.
- [ ] Итерироваться через `agent_gate.py --tier fast --json`, запускать `--tier pr --json` один раз перед PR.
