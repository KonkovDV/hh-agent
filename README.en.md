<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-on-dark.svg">
    <img src="docs/assets/logo.svg" alt="hh-agent" width="380">
  </picture>
</p>

<p align="center">
  <a href="README.md">Русская версия</a> ·
  <a href="https://konkovdv.github.io/hh-agent/"><b>Live Overview (GitHub Pages)</b></a> ·
  <a href="https://konkovdv.github.io/hh-agent/demo/resume-ats.html">Live ATS Report</a> ·
  <a href="https://konkovdv.github.io/hh-agent/demo/kanban-board.html">Kanban Board</a> ·
  <a href="docs/README.md">Documentation Hub</a> ·
  <a href="CHANGELOG.md">Changelog</a>
</p>

<p align="center">
  <a href="https://github.com/KonkovDV/hh-agent/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/KonkovDV/hh-agent/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/KonkovDV/hh-agent/actions/workflows/codeql.yml"><img alt="CodeQL" src="https://github.com/KonkovDV/hh-agent/actions/workflows/codeql.yml/badge.svg?branch=main"></a>
  <a href="https://scorecard.dev/viewer/?uri=github.com/KonkovDV/hh-agent"><img alt="OpenSSF Scorecard" src="https://api.scorecard.dev/projects/github.com/KonkovDV/hh-agent/badge"></a>
  <a href="https://konkovdv.github.io/hh-agent/"><img alt="Pages" src="https://github.com/KonkovDV/hh-agent/actions/workflows/pages.yml/badge.svg?branch=main"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white">
  <img alt="Zero Runtime Deps" src="https://img.shields.io/badge/runtime%20deps-0-059669">
  <img alt="MCP 24 tools" src="https://img.shields.io/badge/MCP-24%20read--only%20tools-0f4c81">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green"></a>
  <a href="CITATION.cff"><img alt="Cite: CITATION.cff" src="https://img.shields.io/badge/cite-CITATION.cff-orange"></a>
</p>

# hh-agent

**hh-agent** is a compliant, **zero-runtime-dependency Python 3.12+ stdlib** HITL Assisted Co-Pilot for HeadHunter (`hh.ru`) vacancies. It models the two-sided `hh.ru` engine (8 resume readers, 5-wave Reverse Deep Search, and 10-rubric LLM-judge verification), plans precision-first daily portfolios (10–25 targeted applications instead of 200 blind blasts), adapts resumes for ATS **without fabricating experience**, isolates pass/fail verification inside an `OFF == ON` notary, binds approvals with mandatory HMAC-SHA256 mandates over an RFC 8785 / 6962 Merkle audit log, runs a local Host/Origin/CSRF/CSP-hardened Web Control Center and Telegram HITL bot, and exposes **24 read-only MCP tools (`2025-11-25`)**.

**Maturity & honesty:** Local working release **`v1.6.0`** (`Development Status :: 3 - Alpha`, `mypy --strict`, PEP 561 `py.typed`, dual-agent `Antigravity` + `ChatGPT Codex CLI`). Default mode is `approval` (two-step human-in-the-loop: `APPROVED` → `SUBMITTED`). Since 15 Dec 2025 hh.ru closed applicant API (`POST /negotiations`), and since Apr 2026 unauthenticated `GET /vacancies` returns `403`; live `api.hh.ru` requires an accredited OAuth token (`HH_ACCESS_TOKEN`). All published metrics and GitHub Pages artifacts come from **synthetic fixtures and simulator runs**, never from live commercial hiring campaigns. See [`ARCHITECTURE.md`](ARCHITECTURE.md), [`docs/GLOSSARY.md`](docs/GLOSSARY.md), [`LIMITS.md`](LIMITS.md), and [`CLAIMS_REGISTRY.md`](CLAIMS_REGISTRY.md).

## Architecture at a glance

```mermaid
flowchart LR
    S["Sources: api.hh.ru (2-stage) / TG / fixtures"] --> T0["Tier 0 + OSINT + Employer Cooldown"]
    T0 --> T1["Tier 1 (BM25 + RRF + SlotSelector)"]
    T1 --> J["Mirror HH-Judge (10 rubrics) + 8-Reader Twin"]
    J --> N["Notary OFF == ON + AntiSlop + ClaimVerifier"]
    N --> H["HITL Mandate (HMAC + nonce) + Outbox"]
    H --> UI["Web Control Center / Telegram Bot / review_queue"]
    UI --> DB["SQLite WAL (16-state ACID FSM + JCS/Merkle)"]
    MCP["External AI Agents (24 read-only MCP tools)"] --> DB
```

Advisory models never own the verdict: toggling the advisory layer leaves `outcome` and `passed` identical (`OFF == ON`, [`ADR-001`](docs/adr/ADR-001-verdict-ownership-and-notary-off-equals-on.md)).

## Fail-closed outcomes (16-state ACID FSM)

| FSM State | Meaning | Counts toward 24h limit? |
|---|---|---|
| `HARD_FILTERED` | Failed deterministic `Tier 0` gates (salary, blacklist, format, archive) | no |
| `TIER1_REJECTED` / `JUDGE_REJECTED` | Low relevance score or deterministic `cutoff` veto | no |
| `PAUSED_HUMAN_ACTION` | `403`, `captcha_required`, `has_test`, external `response_url`, or escalation | no |
| `AWAITING_APPROVAL` | Passed `OFF == ON` notary, awaiting explicit human mandate | no |
| `UNCERTAIN` | Timeout/drop after `POST` — reserves a daily slot and trips `CircuitBreaker` | **yes** |
| `SUBMITTED` | Recorded confirmed action (HITL artifact or explicitly guarded submission) | **yes** |

Automated submission requires **all three** guards simultaneously: `enable_real_apply=true`, `auto_apply_enabled=true`, and `score >= auto_min_score` ([`ADR-002`](docs/adr/ADR-002-hitl-dual-guard-and-signed-mandates.md)).

## Quick start

Requires **Python 3.12+** only (`dependencies = []`).

### Windows (PowerShell or double-click `start.bat`)

```powershell
.\start.ps1 -SeedDemo
```

### Linux / macOS

```bash
./start.sh
```

Launchers bootstrap `.venv`, run `hh-agent init`, verify the setup with `doctor`, and start the local Web Control Center at `http://127.0.0.1:8787/` with co-hosted MCP at `/mcp`.

### Step-by-step CLI

```bash
python -m pip install -e ".[dev]"
hh-agent init
hh-agent import-resume --file path/to/resume.json --out data/private/candidate_profile.json
hh-agent doctor --live --policy config/config.local.toml --profile data/private/candidate_profile.json --db outputs/hh_agent.db
hh-agent sync-live --query "Python FastAPI" --area 1 --per-page 20 --hydrate 8 --db outputs/hh_agent.db
hh-agent serve --with-mcp --open-browser --policy config/config.local.toml --profile data/private/candidate_profile.json --db outputs/hh_agent.db
```

### MCP & Docker Compose

```bash
# One-command hardened Docker launch (generates HH_AGENT_MCP_TOKEN in .env automatically):
.\start-docker.ps1   # Windows PowerShell
./start-docker.sh    # Linux / macOS

# Standalone MCP server:
hh-agent-mcp --transport stdio
hh-agent-mcp --transport http --host 127.0.0.1 --port 8765
hh-agent mcp-config --client claude-desktop
```

## Interfaces

| Surface | Endpoint / transport | Security controls |
|---|---|---|
| **Web Control Center** (`hh-agent-web`) | `http://127.0.0.1:8787/` | Strict CSP (zero inline `<script>`), safe DOM APIs (no `innerHTML`), `Host` check (`421` anti-DNS-rebinding), `Origin` check, Unicode-safe `X-HH-Agent-CSRF`, two-step HITL, fail-closed non-loopback Bearer auth |
| **MCP Server** (`hh-agent-mcp` or `/mcp`) | `stdio` (`Content-Length` / NDJSON) & Streamable HTTP | MCP `2025-11-25`: **24 read-only tools**, 6 Zero-PII static resources, `hh-agent://slots/{resume_id}`, 4 prompts, `GET /mcp -> 405`, `Mcp-Session-Id` validation (`404`), no JSON-RPC batches (`400`), `GET /.well-known/agent.json` |
| **Telegram HITL Bot** (`bot-telegram`) | Stdlib Bot API long-polling | `/start`, `/help`, `/stats`, `/queue`, `/profile`, `/approve`, `/reject`, post & photo `caption` forwarding; `TG_ADMIN_CHAT_ID` / `TG_ADMIN_USER_ID` checks, private-chat-only approval, `_poll_lock` |

## Verifiable metrics (synthetic fixtures & simulator)

Computed directly during GitHub Pages build into [`evidence-summary.json`](https://konkovdv.github.io/hh-agent/evidence-summary.json):

| Metric | Value | Repro / reference |
|---|---|---|
| Automated tests (`pytest`) | **124 passed** (0 skips) | `pytest -v` |
| Read-only MCP tools | **24** (`6` resources, `4` prompts) | `hh-agent mcp-tools` |
| Verified claims registry | **94** (`C-01`–`C-94`) | [`CLAIMS_REGISTRY.md`](CLAIMS_REGISTRY.md) |
| Technical docs | **21** (`17` chapters + `4` ADRs) | [`docs/README.md`](docs/README.md) |
| Mandatory runtime deps | **0** (Python 3.12+ stdlib) | [`pyproject.toml`](pyproject.toml) |
| Fixture sandbox (`n=20, K=5`) | nDCG@5 `0.845 → 1.000`, LLM savings `35.0%` | `hh-agent eval-sandbox` |

## Honest scope boundary

- **In code & CI:** 16-state ACID FSM, RFC 8785/6962 Merkle audit log, isolated `OFF == ON` notary (`UNKNOWN_VACANCY_IN_PACKAGE` + `UNKNOWN_CITED_FACT`), mandatory HMAC-SHA256 `MandateAuthority` + two-step HITL + `outbox_events`, `HH8ReaderDigitalTwin`, zero-fabrication ATS adaptation, Host/Origin/CSRF/CSP-hardened Web Control Center, Telegram HITL bot, 24 read-only MCP tools (`2025-11-25`), OASIS SARIF 2.1.0, and in-toto Statement v1 receipts.
- **Not claimed / `not_checked`:** Live hiring conversion rates, employer hidden boolean filters, judge queue position, unauthenticated `api.hh.ru` search (returns `403` since Apr 2026; requires accredited OAuth token), and unarchived external lecture benchmarks from 22 Nov 2026.
- **Strictly out of scope:** CAPTCHA/anti-bot bypass, browser stealth patching, `User-Agent` spoofing, private API reverse engineering, live interview cheating, and experience fabrication (enforced by `tests/test_compliance_ast.py`).

## Repository layout

```text
src/hh_agent/
  domain/          immutable models, 16-state FSM, ports, FNS INN, progressive NDFL
  application/     pipeline, scoring, Mirror Judge, 8-Reader Twin, ATS, Prep, OSINT, Precision-First
  safety/          notary (OFF == ON), Mandate/Outbox, JCS/Merkle, SSRF, prompt guard, pacing, lock
  infrastructure/  SQLite WAL, api.hh.ru (2-stage), Telegram HITL, runtime_config, HITL submitter, LLM
  interfaces/      CLI, Web Control Center, MCP (stdio + Streamable HTTP), A2A/VC 2.0, SARIF/in-toto
docs/              Diataxis hub (docs/README.md), chapters 01-17, ADR-001-004, brand SVGs
examples/mcp/      ready-to-use MCP client configurations
scripts/           build_site.py, verify_site.py, lint_claims.py, check_markdown_links.py
site/              evidence-driven GitHub Pages template (zero CDN, strict CSP)
tests/             124 deterministic tests + AST compliance suite
```

## Documentation & governance

Note: the deep engineering chapters under `docs/` are primarily in Russian.

- Hub (Diátaxis): [`docs/README.md`](docs/README.md) · ADRs: [`docs/adr/README.md`](docs/adr/README.md)
- Live hh.ru deployment, MCP bridge & Docker Ollama (`v1.4.0`): [`docs/17_LIVE_HH_RU_DEPLOYMENT_AND_OLLAMA_V140.md`](docs/17_LIVE_HH_RU_DEPLOYMENT_AND_OLLAMA_V140.md)
- External security audit hardening (`v1.3.0`): [`docs/16_EXTERNAL_SECURITY_AUDIT_HARDENING_V130.md`](docs/16_EXTERNAL_SECURITY_AUDIT_HARDENING_V130.md)
- FSP Talent, GitHub & Product Radar SOTA (`v1.2.0`): [`docs/15_FSP_TALENT_GITHUB_AND_PRODUCT_RADAR_SOTA.md`](docs/15_FSP_TALENT_GITHUB_AND_PRODUCT_RADAR_SOTA.md)
- Career OS & Docker operations (`v1.1.0`): [`docs/14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md`](docs/14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md)
- Live operations & competitor matrix (2026): [`docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md`](docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md)
- MCP agent integration (`2025-11-25`): [`docs/12_MCP_AGENT_INTEGRATION.md`](docs/12_MCP_AGENT_INTEGRATION.md)
- Claims & limits: [`CLAIMS_REGISTRY.md`](CLAIMS_REGISTRY.md) · [`LIMITS.md`](LIMITS.md) · [`CHANGELOG.md`](CHANGELOG.md)
- Governance: [`AGENTS.md`](AGENTS.md) · [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) · [`SUPPORT.md`](SUPPORT.md) · [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) · [`CITATION.cff`](CITATION.cff)

## License

MIT — see [`LICENSE`](LICENSE). All fixture candidates, companies, and vacancies are synthetic.
