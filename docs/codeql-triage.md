# Триаж CodeQL от 02.01.2027

После слияния PR #62 (`b6dcbbc`, редакция всех 15 точек вывода и HTML-экспорта в `cli.py` через `redact_public_fields`) число открытых предупреждений CodeQL снизилось с `21` до **`6`** (`-71,4%`). В текущем PR дополнительно переводится вывод организации в `ConsoleNotifier._format_card` (`notifiers.py`, `#27`/`#32`) на `redact_public_fields()` — остаются **4** остаточных предупреждения в локальных файловых/тестовых путях.

Для воспроизведения используйте `gh api --paginate "repos/KonkovDV/hh-agent/code-scanning/alerts?state=open&tool_name=CodeQL&per_page=100"`. Фильтр исключает другие сканеры.

В таблице L означает `py/clear-text-logging-sensitive-data`, S означает `py/clear-text-storage-sensitive-data`, R означает `py/redos`.

## Закрытые в PR #62 (`b6dcbbc`, 15 алертов `src/hh_agent/interfaces/cli.py`)

`#17`, `#19`, `#20`, `#21`, `#23`, `#26`, `#31`, `#39`, `#40`, `#47`, `#60`, `#80`, `#81`, `#92`, `#93` — закрыты повторным сканированием CodeQL `main` (`53268455881`) после маршрутизации stdout и HTML-экспортов (`kanban`, `consultant-dossier`) через `_print_redacted_json` / `_redact_text` (`redact_public_fields`).

## Устраняемые в текущем PR (2 алерта `notifiers.py`)

| № | Правило | Файл и строка | Решение |
|---|---|---|---|
| 32 | L | `src/hh_agent/infrastructure/notifiers.py:82` | `vacancy.employer_name` проходит через `redact_public_fields()` перед логированием; заголовок по-прежнему редактируется `PIIRedactor` (якорь мутации `#30`). |
| 27 | L | `src/hh_agent/infrastructure/notifiers.py:77` | Просмотр использует тот же `_format_card` с `redact_public_fields()`. |

## Остаточные открытые предупреждения (4 алерта)

| № | Правило | Файл и строка | Оценка и основание |
|---|---|---|---|
| 94 | S | `src/hh_agent/infrastructure/career_page_import.py:283` | Риск принят для локального импорта. Markdown содержит текст вакансии. Ограничить доступ и срок хранения входящих файлов. |
| 15 | S | `scripts/build_site.py:348` | Ложное срабатывание для сборки витрины из синтетических фикстур. Артефакт проходит `verify_site.py` (Zero-PII) перед публикацией. |
| 13 | R | `tests/test_red_team.py:243` | Ложное срабатывание в отрицательном тесте валидатора. Строка передаётся на проверку запрета. |
| 12 | R | `tests/test_red_team.py:241` | Ложное срабатывание в отрицательном тесте того же валидатора. |
