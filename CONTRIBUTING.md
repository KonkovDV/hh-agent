# Участие в разработке (`CONTRIBUTING.md`)

[README](README.md) · [English](README.en.md) · [AGENTS](AGENTS.md) · [Поддержка](SUPPORT.md) · [Безопасность](SECURITY.md) · [Кодекс поведения](CODE_OF_CONDUCT.md)

Для работы нужен Python 3.12 или новее. Перед правками прочитайте [правила репозитория](AGENTS.md). Порядок обращения за помощью описан в [руководстве по поддержке](SUPPORT.md).

## Локальная настройка

```bash
python -m venv .venv
# Linux / macOS:
.venv/bin/python -m pip install -e ".[dev]"
# Windows PowerShell:
# .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Обязательных runtime-зависимостей нет (`dependencies = []`). Пакеты из `.[dev]` (`pytest`, `ruff`, `mypy`) нужны только для разработки и проверок.

## Проверки перед отправкой PR

Быстрый и полный параллельный прогон в одну команду (общие кэши `.cache/{mypy,ruff,pytest}`):

```bash
python scripts/agent_gate.py --tier fast --base-ref main --json
python scripts/agent_gate.py --tier pr --json
```

Ручной эквивалент по шагам:

```bash
ruff check src tests scripts
mypy --strict src/hh_agent
pytest -q --cov=hh_agent --cov-fail-under=82
python scripts/check_mutations.py
python scripts/lint_claims.py
python scripts/check_markdown_links.py
python -S scripts/check_offline.py
python scripts/build_site.py --out _site
python scripts/verify_site.py _site
python scripts/lint_claims.py _site
```

Счётчик на сайте отражает количество тестовых функций. `pytest` отдельно запускает каждый набор параметров, поэтому число пройденных проверок может быть больше. Для проверки граничных условий выполните `python scripts/check_mutations.py`. [Порядок сборки и проверки выпуска](docs/release.md) описывает, как устроен этот тест.

## Базовые правила

- Один PR — одна сфокусированная задача или исправление.
- Сохраняйте границы гексагональных слоёв и изоляцию нотариуса (`tests/test_architecture_boundaries.py`), а также Zero-Fabrication опору на `CandidateProfile.evidence_facts`.
- Не коммитьте реальные резюме, персональные данные, OAuth-токены, `.env` и локальные базы `outputs/*.db`.
- Не добавляйте запрещённые формулировки из `BANNED_CLAIMS.txt` и не выдавайте модельные/фикстурные числа за статистику живых откликов.
- Не добавляйте служебные трейлеры `Co-authored-by` для ботов.
- Уязвимости сообщайте приватно согласно [`SECURITY.md`](SECURITY.md).
