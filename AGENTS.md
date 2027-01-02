# AGENTS.md

Операционный контракт и жёсткие инварианты `hh-agent` для участников и ИИ-агентов (Codex / Antigravity / Claude).

## Рабочий процесс

- Отдельный `git worktree add ../hh-agent-wt/<branch> origin/main` на задачу; **никогда не работайте в `%TEMP%`**.
- Один сфокусированный PR на сессию; PR/CI/релизы — только через `gh` CLI (без коротких циклов `gh run watch`).
- Не меняйте защитные шаги в `.github/workflows/` без явной задачи; удаляйте `outputs/`, `_site/`, `*.egg-info/` до коммита.
- Не коммитьте секреты, `.env`, `config/config.local.toml`, `data/private/`, ПДн, `*.db`; без трейлеров ботов и `@pytest.mark.skip`.

## Единый шлюз проверок (0 токенов LLM)

Итерируйтесь через `--tier fast`, полный `--tier pr` запускайте **ровно один раз** перед PR (общие кэши `.cache/{mypy,ruff}`):

```bash
python scripts/agent_gate.py --tier fast --json      # 2–5 с: diff ruff/mypy/pytest/мутации
python scripts/agent_gate.py --tier pr --json        # 1 раз перед PR: полный параллельный QA + _site
python scripts/gen_repo_map.py --ranges --query <sym>  # карта символов до чтения кода
python scripts/code_slice.py --outline <path>          # AST-скелет / --symbol / --refs / --diff-symbols
python scripts/log_distill.py --profile auto --json    # сжатие логов pytest/CI/build/Docker + редакция секретов
python scripts/check_skill_budget.py --context-audit     # бюджет токенов AGENTS/SKILL/MCP/repo_map
python scripts/check_mutations.py --workers auto --json    # 47/47 параллельных мутаций
python scripts/check_runtime.py --require-backup     # единая проверка живого Docker/MCP/бэкапа
# Ручной запасной прогон: ruff, mypy --strict, pytest --cov>=82, lint_claims, check_markdown_links, check_offline, build_site/verify_site
# Не читайте целиком: web_dashboard.py, cli.py, CLAIMS_REGISTRY.md, CHANGELOG.md, mcp_server.py, storage_sqlite.py
# Открывайте монолиты только по якорю из repo_map.txt / rg -n срезами <= 120 строк
# Стоп-кран: при остатке 5-часовой квоты <= 15% — коммит WIP в ветку, 5-строчный handoff и СТОП
python scripts/check_skill_budget.py                 # бюджет SKILL.md <= 100 токенов метаданных
```

Перед выпуском тега (включая проверку `user.signingkey`):

```bash
python scripts/agent_gate.py --tier release --json
python scripts/verify_dist.py outputs/dist_check   # проверка скачанного/собранного dist
```

## Архитектурные инварианты

- **`ADR-001` (`OFF == ON`):** `safety/notary.py` не импортирует `application.*`; advisory не меняет вердикт.
- **`ADR-002` (HITL & FSM):** 16-состоятельный ACID FSM (`commit_transition_atomic`), двойной guard отправки выключен по умолчанию, `MandateAuthority` fail-closed.
- **Fail-closed (`hh.ru`):** `403`, CAPTCHA, `has_test`, внешняя форма → `PAUSED_HUMAN_ACTION`; слои проверяет `test_architecture_boundaries.py`.
- **`ADR-003` (0 deps & Zero-Fabrication):** `dependencies = []` (Python 3.12+ stdlib); письма/резюме строго по `CandidateProfile.evidence_facts`.
- **`ADR-004` / `ADR-005` (MCP & Web):** 28 read-only MCP (`readOnlyHint=true`, Zero-PII, компактный JSON); CSP без `innerHTML`, `Host 421`, `Origin`, CSRF, Bearer вне loopback.
- **Приватность (152-ФЗ):** `PIIRedactor` до LLM и Merkle, `ru_cloud_only=true`, `purge_expired_data` с crypto-shredding.
- **Синхронность (4 точки) и чистота доков:** `pyproject.toml`, `__init__.py`, `mcp_server.py`, `CITATION.cff`; ссылки только относительные `/`, `BANNED_CLAIMS.txt = 0`.
- **Operator Mode (ежедневный поиск):** Для ежедневного триажа используйте `hh-agent-mcp --tool-profile core` (7 команд и `discover_tools`). Используйте только read-only MCP (`express --compact`), без чтения `src/` и запуска тестов.
- **Maintainer Mode (правки):** `agent_gate.py --tier fast` в цикле, `--tier pr` один раз перед PR; предохранитель LLM срабатывает после 2 ошибок (`quota_guard_tripped=True`).
