# Участие в разработке (`CONTRIBUTING.md`)

[README](README.md) · [English](README.en.md) · [AGENTS](AGENTS.md) · [Поддержка](SUPPORT.md) · [Безопасность](SECURITY.md) · [Кодекс поведения](CODE_OF_CONDUCT.md)

`hh-agent` — компактный проект на чистом Python 3.12+ stdlib с жёсткими инвариантами комплаенса, типизации и проверяемости утверждений. Перед правками прочитайте [`AGENTS.md`](AGENTS.md); вопросы по использованию направляйте согласно [`SUPPORT.md`](SUPPORT.md).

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

```bash
ruff check src tests scripts
mypy src/hh_agent
pytest -v
python scripts/lint_claims.py
python scripts/check_markdown_links.py
python scripts/build_site.py --out _site
python scripts/verify_site.py _site
python scripts/lint_claims.py _site
```

## Базовые правила

- Один PR — одна сфокусированная задача или исправление.
- Запрещены любые механизмы обхода CAPTCHA, антибота, stealth-патчинга браузера, спуфинга `User-Agent`, подсказок в реальном времени на интервью или фабрикации опыта (`tests/test_compliance_ast.py`).
- Не коммитьте реальные резюме, персональные данные, OAuth-токены, `.env` и локальные базы `outputs/*.db`.
- Не добавляйте запрещённые формулировки из `BANNED_CLAIMS.txt` и не выдавайте модельные/фикстурные числа за статистику живых откликов.
- Не добавляйте служебные трейлеры `Co-authored-by` для ботов.
- Уязвимости сообщайте приватно согласно [`SECURITY.md`](SECURITY.md).
