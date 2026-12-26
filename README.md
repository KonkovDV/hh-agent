# hh-agent — Архитектура и комплаентный Co-Pilot для hh.ru (`v1.0.0`)

[![CI](https://github.com/KonkovDV/hh-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/KonkovDV/hh-agent/actions/workflows/ci.yml)
[![CodeQL](https://github.com/KonkovDV/hh-agent/actions/workflows/codeql.yml/badge.svg)](https://github.com/KonkovDV/hh-agent/actions/workflows/codeql.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/KonkovDV/hh-agent/badge)](https://scorecard.dev/viewer/?uri=github.com/KonkovDV/hh-agent)
[![Pages](https://github.com/KonkovDV/hh-agent/actions/workflows/pages.yml/badge.svg)](https://konkovdv.github.io/hh-agent/)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Zero Runtime Deps](https://img.shields.io/badge/runtime%20deps-0-brightgreen.svg)](pyproject.toml)

**Интерактивная витрина и документация GitHub Pages:** [https://konkovdv.github.io/hh-agent/](https://konkovdv.github.io/hh-agent/) — интерактивный симулятор 8 читателей движка `hh.ru`, живые отчёты ATS-резюме и канбан-доски, симуляция precision-first стратегии и доказательная сводка, пересобираемая в CI из кода коммита.

`hh-agent` — это комплаентная гексагональная система подготовки, оценки и сопровождения откликов на вакансии HeadHunter (`hh.ru`), спроектированная с учётом устройства движка `hh.ru` конца 2026 года (8 «читателей» резюме, LLM-судья с 10 рубриками, Глубокий агентный поиск, Единый профиль с августа 2026, ограничения API 2025–2026) и трендов рекрутинга 2027–2028 годов.

В базовой поставке система работает на **чистом Python 3.12+ stdlib** (нулевые обязательные внешние зависимости) и реализует полный конвейер **HITL Assisted Co-Pilot**: от шардирования запросов и каскадного скоринга (`Tier 0 → Tier 1 → ResumeSlotSelector → Tier 2 Mirror HH-Judge`) до Anti-Slop линтера писем, Co-Pilot ответов для ИИ-чата работодателя, цифрового двойника 8 читателей (`hh-twin`), подготовки к интервью, канбан-доски и 21 MCP-инструмента.

## Слои архитектуры

```mermaid
flowchart TD
    I["Interfaces (Web UI / CLI / Telegram HITL / 21 MCP Tools / A2A / SARIF / in-toto)"] --> A["Application (Pipeline / Scoring / Mirror Judge / 8-Reader Twin / Strategy / ATS / Prep / OSINT)"]
    S["Safety (Notary OFF==ON / Mandate+Outbox / JCS+Merkle / SSRF / Prompt Guard / Pacing)"] --> D["Domain (Models / 16-State FSM / Ports / INN / Progressive NDFL)"]
    A --> D
    A --> S
    INF["Infrastructure (SQLite WAL / Official HH API / HITL Submitter / LLM Providers)"] --> D
    A --> INF
```

## Быстрый старт в рабочем режиме (`v1.0.0`)

Одношаговый запуск локального **Web Control Center** (5 вкладок + совмещённый `/mcp` на одной SQLite WAL БД):

```powershell
# Windows (или двойной клик по start.bat)
.\start.ps1 -SeedDemo

# Linux / macOS
./start.sh
```

Пошаговая установка для разработки и проверок:

```powershell
python -m pip install -e ".[dev]"
```

Основные команды (на Linux/macOS вместо `$env:PYTHONPATH="src"; python -m hh_agent ...` можно вызывать установленную команду `hh-agent ...`):

```powershell
# 0. Проверка конфигурации (TOML или JSON) и guard-флагов
$env:PYTHONPATH="src"; python -m hh_agent doctor --policy config/config.example.toml

# 1. Прогон проверок качества (тесты, ruff, mypy, governance, ссылки)
pytest -v
ruff check src tests scripts
mypy src/hh_agent
python scripts/lint_claims.py
python scripts/check_markdown_links.py

# 2. End-to-end демо на фикстурах (карточки HITL + manual_queue + SQLite)
$env:PYTHONPATH="src"; python -m hh_agent demo --db outputs/demo.db --review-dir outputs/review_queue
$env:PYTHONPATH="src"; python -m hh_agent queue --db outputs/demo.db
$env:PYTHONPATH="src"; python -m hh_agent run --fixture --mode dry_run --max-cycles 1 --db outputs/run.db

# 3. Аудит Единого профиля (42-дневная свежесть, 4-часовой слот, глаголы, кросс-мутация)
$env:PYTHONPATH="src"; python -m hh_agent check-profile --profile data/fixtures/candidate_profile.example.json

# 4. Оффлайн-песочница сравнения конфигураций (baseline vs tuned по nDCG@K / Q@K)
$env:PYTHONPATH="src"; python -m hh_agent eval-sandbox --dataset data/fixtures/sandbox_dataset.json --profile data/fixtures/candidate_profile.example.json

# 5. Черновик ответа для ИИ-чата работодателя, статистика, одобрение HITL
$env:PYTHONPATH="src"; python -m hh_agent chat-draft --question "Расскажите подробнее про ваш опыт с Docker и Python?" --profile data/fixtures/candidate_profile.example.json
$env:PYTHONPATH="src"; python -m hh_agent stats --db outputs/demo.db
$env:PYTHONPATH="src"; python -m hh_agent approve --vacancy-id vac_001 --db outputs/demo.db --review-dir outputs/review_queue

# 6. MCP-сервер (21 инструмент, Resources, Prompts, stdio + Streamable HTTP)
$env:PYTHONPATH="src"; python -m hh_agent mcp-tools
$env:PYTHONPATH="src"; python -m hh_agent mcp-serve --transport stdio --db outputs/demo.db
$env:PYTHONPATH="src"; python -m hh_agent mcp-serve --transport http --host 127.0.0.1 --port 8765
$env:PYTHONPATH="src"; python -m hh_agent mcp-config --client claude-desktop
# Или выделенный скрипт после pip install -e .:
hh-agent-mcp --transport stdio

# 6b. Живой рабочий режим (v1.0.0): bootstrap, импорт резюме, live sync, Web UI + MCP, Telegram HITL
$env:PYTHONPATH="src"; python -m hh_agent init
$env:PYTHONPATH="src"; python -m hh_agent import-resume --file path/to/resume.json --out data/private/candidate_profile.json
$env:PYTHONPATH="src"; python -m hh_agent doctor --live --policy config/config.local.toml --profile data/private/candidate_profile.json --db outputs/hh_agent.db
$env:PYTHONPATH="src"; python -m hh_agent sync-live --query "Python FastAPI" --area 1 --per-page 20 --hydrate 8 --db outputs/hh_agent.db
$env:PYTHONPATH="src"; python -m hh_agent serve --with-mcp --open-browser --policy config/config.local.toml --profile data/private/candidate_profile.json --db outputs/hh_agent.db
$env:PYTHONPATH="src"; python -m hh_agent bot-telegram --policy config/config.local.toml --profile data/private/candidate_profile.json --db outputs/hh_agent.db
# Примечание: в deploy/docker-compose.yml сервис hh-agent-web слушает --host 0.0.0.0 — задайте HH_AGENT_MCP_TOKEN в .env.

# 7. Хэш-цепочка, Merkle, SARIF 2.1.0, in-toto v1, безопасный CSV, очистка 152-ФЗ
$env:PYTHONPATH="src"; python -m hh_agent verify-audit --db outputs/demo.db
$env:PYTHONPATH="src"; python -m hh_agent verify-consistency --db outputs/demo.db
$env:PYTHONPATH="src"; python -m hh_agent audit-merkle --db outputs/demo.db --event-id 1
$env:PYTHONPATH="src"; python -m hh_agent export-sarif --profile data/fixtures/candidate_profile.example.json --db outputs/demo.db --out outputs/audit.sarif.json
$env:PYTHONPATH="src"; python -m hh_agent attest-bundle --dir outputs/review_queue --db outputs/demo.db --out outputs/attestation.intoto.json
$env:PYTHONPATH="src"; python -m hh_agent export-csv --db outputs/demo.db --out outputs/funnel.csv
$env:PYTHONPATH="src"; python -m hh_agent purge --db outputs/demo.db --retention-days 14

# 8. OSINT, BM25+RRF, Precision-First стратегия, A2A/W3C VC 2.0, Recourse, Notary, Seams
$env:PYTHONPATH="src"; python -m hh_agent osint --employer-id emp_csp_fmba_03 --vacancies data/fixtures/sample_vacancies_osint.json --inn 7704084560
$env:PYTHONPATH="src"; python -m hh_agent rank-rrf --vacancies data/fixtures/sample_vacancies_osint.json --profile data/fixtures/candidate_profile.example.json
$env:PYTHONPATH="src"; python -m hh_agent plan-day --regime core_precision --vacancies data/fixtures/sample_vacancies_osint.json --profile data/fixtures/candidate_profile.example.json
$env:PYTHONPATH="src"; python -m hh_agent simulate-strategy --days 60 --supply 18
$env:PYTHONPATH="src"; python -m hh_agent diagnose-funnel --db outputs/demo.db
$env:PYTHONPATH="src"; python -m hh_agent recourse --vacancy-id osint_csp_data --vacancies data/fixtures/sample_vacancies_osint.json --profile data/fixtures/candidate_profile.example.json
$env:PYTHONPATH="src"; python -m hh_agent notary-check --vacancies data/fixtures/sample_vacancies_osint.json --policy config/config.example.toml
$env:PYTHONPATH="src"; python -m hh_agent audit-seams --db outputs/demo.db --profile data/fixtures/candidate_profile.example.json --vacancies data/fixtures/sample_vacancies_osint.json
$env:PYTHONPATH="src"; python -m hh_agent agent-card --profile data/fixtures/candidate_profile.example.json

# 9. «К Собесу!» / Product Radar и цифровой двойник 8 читателей hh.ru (v0.8.0–v0.9.0)
$env:PYTHONPATH="src"; python -m hh_agent adapt-resume --vacancy-id osint_fintech_fresh --vacancies data/fixtures/sample_vacancies_osint.json --profile data/fixtures/candidate_profile.example.json --out-html outputs/resume_ats.html
$env:PYTHONPATH="src"; python -m hh_agent prep-interview --vacancy-id osint_csp_bio --vacancies data/fixtures/sample_vacancies_osint.json --profile data/fixtures/candidate_profile.example.json --out outputs/prep.json
$env:PYTHONPATH="src"; python -m hh_agent parse-tg --channel "@python_jobs_ru" --text "Senior Python Backend Developer (FastAPI, PostgreSQL, Docker) в ФинТех Стартап. Удаленка, 250-340к net. Писать @hr_fintech_lead"
$env:PYTHONPATH="src"; python -m hh_agent kanban --db outputs/demo.db --out-html outputs/kanban.html
$env:PYTHONPATH="src"; python -m hh_agent hh-twin --vacancy-id osint_fintech_fresh --vacancies data/fixtures/sample_vacancies_osint.json --profile data/fixtures/candidate_profile.example.json
$env:PYTHONPATH="src"; python -m hh_agent hh-twin --vacancy-id osint_csp_bio --vacancies data/fixtures/sample_vacancies_osint.json --profile data/fixtures/candidate_profile.example.json

# 10. Локальная сборка и проверка сайта GitHub Pages
python scripts/build_site.py --out _site
python scripts/verify_site.py _site
python scripts/lint_claims.py _site
```

## Навигация по документации

- [01_RESEARCH_AND_HH_ENGINE.md](docs/01_RESEARCH_AND_HH_ENGINE.md) — исследование движка hh.ru (8 читателей, 10 рубрик судьи, 18 слайдов «Глубокого поиска», Единый профиль), сравнительная матрица опенсорс-решений, кейсы Habr и тренды 2027–2028.
- [02_ARCHITECTURE_AND_SCHEMAS.md](docs/02_ARCHITECTURE_AND_SCHEMAS.md) — гексагональная архитектура, конечный автомат отклика, sequence-диаграммы, схема SQLite/PostgreSQL, архитектура Единого профиля и слой транспортов.
- [03_ALGORITHMS_AND_LOGIC.md](docs/03_ALGORITHMS_AND_LOGIC.md) — формулы, псевдокод и краевые случаи алгоритмов конвейера.
- [04_MVP_ROADMAP_2027_2028.md](docs/04_MVP_ROADMAP_2027_2028.md) — дорожная карта от MVP до 2027–2028, экономика токенов и матрица рисков.
- [05_AUDIT_REDTEAM_MURDER_BOARD.md](docs/05_AUDIT_REDTEAM_MURDER_BOARD.md) — 6-ролевой аудит, триаж P0/P1/P2 и Murder Board.
- [06_OSINT_SOTA_2027_MASTERPLAN.md](docs/06_OSINT_SOTA_2027_MASTERPLAN.md) — макро-OSINT IT-рынка 2026–2027, BM25+RRF, PAVA Calibration, Thompson Sampling, A2A/W3C VC 2.0.
- [07_PRECISION_FIRST_STRATEGY_2026_2028.md](docs/07_PRECISION_FIRST_STRATEGY_2026_2028.md) — математика precision-first стратегии (200 vs 18 откликов/день), матрица 4 режимов и динамические правила остановки.
- [08_KONKOVDV_SOTA_INTEGRATION.md](docs/08_KONKOVDV_SOTA_INTEGRATION.md) — интеграция 8 SOTA-подсистем (RFC 8785/6962, Signed Mandate + Outbox, Independent Notary, Dual Mirror Descent + Recourse, ClaimVerifier + Clarifications, SARIF 2.1.0 + in-toto v1).
- [09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md](docs/09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md) — 14 закрытых швов и формальные гарантии (`ACID`, Zero-PII, crypto-shredding, Discounted Bandit, Conformal Prediction, Wilson CI, холдинги).
- [10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md](docs/10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md) — разбор «К Собесу!» и смежных сервисов Product Radar (`v0.8.0`).
- [11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md](docs/11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md) — 5 структурных законов движка hh.ru, математика мультипликативной выживаемости и цифровой двойник 8 читателей (`v0.9.0`).
- [12_MCP_AGENT_INTEGRATION.md](docs/12_MCP_AGENT_INTEGRATION.md) — подключение внешних ИИ-агентов через MCP (`2025-11-25`, stdio `Content-Length`/NDJSON, Streamable HTTP, Zero-PII ресурсы, 4 промпта, конфиги Claude/Cursor/VS Code/Antigravity/Codex).
- [13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md](docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md) — живой рабочий режим (`v1.0.0`): сравнительная матрица опенсорс-решений 2026, Web Control Center, Telegram HITL, 2-стадийная загрузка `api.hh.ru` и runbook запуска за 3 минуты.
- [CLAIMS_REGISTRY.md](CLAIMS_REGISTRY.md) — реестр проверяемых утверждений (`C-01`–`C-59`) со ссылками на тесты.
- [SECURITY.md](SECURITY.md) · [LIMITS.md](LIMITS.md) · [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) · [LICENSE](LICENSE)

## Принципы безопасности и комплаенса

- **Никакого обхода защиты**: система принципиально не реализует обход CAPTCHA, stealth-патчинг браузера, спуфинг отпечатков/User-Agent, реверс-инжиниринг приватных мобильных API, live-подсказки на интервью или фабрикацию опыта.
- **Только санкционированные пути**: официальный OAuth 2.0 `api.hh.ru` (где доступ разрешён), пользовательские фиды/фикстуры и режим **HITL Assisted Co-Pilot**. При `captcha_required`, `403`, `has_test` или внешнем `response_url` отклик немедленно переводится в `PAUSED_HUMAN_ACTION`.
- **Защита ПДн (152-ФЗ)**: `PIIRedactor` маскирует ФИО, email, телефон, Telegram-хэндлы и ссылки до любого обращения к внешнему LLM-провайдеру.
- **Anti-Hallucination / Truth Grounding**: ни письмо, ни ответ в чате, ни вердикт Mirror Judge не могут утверждать навыки или цифры, отсутствующие в `CandidateProfile.evidence_facts`.
