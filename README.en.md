# hh-agent

[Русский](README.md) · [Documentation](docs/README.md) · [Limitations](LIMITS.md) · [Changelog](CHANGELOG.md)

**A sovereign Personal Career OS for `hh.ru` and AI agent workflows.** Paste a vacancy to verify requirements against your `Master Fact Ledger`, compute net salary after progressive 13–22% tax, preview `hh.ru` 3-folder AI triage, and generate a round-trip verified `.docx` résumé and grounded cover letter. Every résumé bullet links back to a concrete profile entry. By default, you submit applications yourself (`HITL`), while an isolated `OFF == ON` notary blocks fabricated claims regardless of external LLMs. Before you start a background cycle, the dashboard shows whether automatic submission is enabled.

Alpha software. Python 3.12 or newer, standard library only at runtime. [MIT license](LICENSE).

## Who it is for and why it works

- **Job seekers:** checks job requirements against concrete résumé records, flags conflicting dates before replacing a profile, compares offers (including progressive tax net pay), tracks interviews without leaking private notes, and lets you rehearse tough questions beforehand.
- **People searching under pressure or between jobs:** runs fully offline on Python 3.12+ standard library with zero subscriptions, API keys, or hh.ru API dependency; includes a burnout-safe `calm_pace` regime (`<= 5` vacancies and `<= 45` min/day, blocking sub-minimum-wage and payment-scam listings); asks for clarification instead of showing a misleading `0/10`.
- **Recruiters and employers:** discourages spray-and-pray spam and generic AI filler, separates personal leadership from team participation, and respects employer-group cooldowns.
- **Career coaches, local and cloud AI agents (`MCP` / `A2A`):** exposes evidence-linked review cards, 28 strictly read-only MCP (`2025-11-25`) tools with Zero-PII resources, bounded `PolicyEnvelopeMandate` envelopes for always-on cloud agent VMs (`Claude Duet`, `OpenAI Dots`, `Meta Muse`, `xAI Grok Bot`), and a 4-phase `Zero-PII` `Agent-to-Agent (A2A)` handshake.

## Three deliberate positions

- **Extreme HITL (3 consent envelopes):** by default `hh-agent` never submits applications without explicit confirmation (the dual opt-in guard `enable_real_apply` + `auto_apply_enabled` is off by default); submission, A2A contact release, and whole-ruble salary acceptance each require explicit approval and a cryptographic mandate.
- **Local-first (`0 bytes` outbound during analysis):** `try.html` enforces CSP `connect-src 'none'`, and the core runs offline with zero accounts, keys, or subscriptions.
- **Two-stage evidence-grounded funnel:** `filtered_tier1` screens first and promotions require independent verification; every letter claim cites `EvidenceFact` instead of ungrounded keyword stuffing.

## Academic rigor, post-application lifecycle & 2027 readiness

Starting with `v1.16.0`:

- **Pre-registered holdout, TOST & blind evaluation (`C-182`–`C-185`, `C-199`, `C-208`, `C-210`):** independent 8-domain holdout (`n=48`) pinned fail-closed by canonical LF SHA-256 (`059a4eae…e412`) and JCS SHA-256 (`b52eef44…b429`) in `eval-sandbox --holdout`, stdlib paired TOST equivalence & power analysis, [`datasheets/holdout.md`](datasheets/holdout.md), [`model_cards/judge.md`](model_cards/judge.md), and `hh-agent blind-eval` (Cohen's κ, `C4` promotion gate, and 3 orthogonal intent axes).
- **Formal security & regulatory hygiene (`C-202`–`C-204`, `C-211`, `C-216`, `C-220`–`C-246`):** [Dolev-Yao threat model](docs/threat_model.md) for `MandateAuthority` and `PolicyEnvelopeMandate`, exhaustive 16-state FSM BFS (`tests/test_fsm_model_check.py`), `spotlight_untrusted_text()` datamarking, **`52/52`** boundary mutations (`scripts/check_mutations.py`), and active 2027 minimum wage (`mrot_for_date`: **`28,935 RUB` active since `2027-01-01`**, `27,093 RUB` for 2026 postings).
- **ESCO-RU ontology, FSRS-6 & Post-Application Completeness (`C-189`–`C-201`):** SHA-256-pinned offline ESCO-RU snapshot (CC BY 4.0, 101/101 taxonomy tokens, LCA metric), deterministic FSRS-6 spaced-repetition scheduler with Merkle root, and 5 post-apply modules ([Chapter 26, RU](docs/26_POST_APPLICATION_COMPLETENESS.md): `story-bank`, `followup`, `reply`, `ghost-jobs`, `offer`, Web UI **«After Apply»** tab, and 28 read-only MCP tools).
- **2027 readiness (`v1.17.0`–`v1.18.0`, `C-213`–`C-220`, [Chapter 27, RU](docs/27_2027_REGULATORY_AND_MARKET_READINESS.md)):** local credential importer (`hh-agent import-credentials`, mapping aliases onto canonical `VerificationLevel` enums with W3C VC Ed25519 verification), offline-first API-pivot diagnostics (`scripts/check_api_pivot.py` + `lint_claims.py::check_api_pivot_claims()`), agentic skill taxonomy (`mcp`, `a2a`, `rag`, `llm-agents`, `orchestration`), opt-in heuristic demand weights (`hh-agent career-gap --demand-weights`), batch sector arbitrage (`compute_sector_arbitrage`, `career_os.py` quartile key fix), Pay Transparency `SALARY_HISTORY_QUESTION` red flag, Zero-PII oversight log (`hh-agent export-oversight-log`, EU AI Act Art. 14 structural trail), and model provenance metadata (`classify_model_provenance`, 243-FZ informational tag).
- **2027 live realities & operational hardening (`v1.19.0`–`v1.21.1`, `C-226`–`C-246`):** automatic `.json`/`.csv`/`.html`/`.htm` career-feed ingestion in `VacancyInbox` and Web Control Center (`POST /api/ingest/career-feed`, `GET /api/readiness-2027`, `GET /api/export/oversight-log`), pausing stale approval on vacancy edits during re-import, Zero-PII `scripts/auto_cycle.py` orchestrator, C-accelerated RFC 8785 JCS + single-pass `verify_audit_and_merkle()` (2,000-card dashboard assembly: `500.9 → 138.2 ms`), agentic skill extraction (`mcp`, `rag`, `a2a`, `llm-agents`, `orchestration`) in `TelegramVacancyParser` and `parse_hh_jobposting_html()` with unified suffix NegEx and negated lists (`nlp_guard.py`, `requirements.py`), compact MCP JSON and tool profiles (`core|scout|analyst|prep|full`), unified `scripts/agent_gate.py`, `scripts/log_distill.py` and `scripts/code_slice.py`, `C1` psychometrics (`Gwet's AC1/AC2`, Krippendorff's α), optional `drafts` checks in MCP `verify_with_notary` (`OFF == ON`), `salary.amount` shorthand support in `vacancy_from_dict`, and excluding `WITHDRAWN` drafts from `submitted_count` in `FunnelDiagnosticsEngine`.
- **Open-Core monetization & white-label consultant dossiers (`C-235`–`C-238`, [Chapter 28, RU](docs/28_COMPETITOR_OSINT_PRODUCT_RADAR_AND_MONETIZATION_2027.md)):** zero-telemetry offline RFC 8032 Ed25519/JCS commercial entitlements (`hh-agent verify-entitlement`, fail-closed to `OSS_FREE` with `ossCoreAlwaysFree=True`), 7-channel Open-Core catalog and unit-economics simulator (`model_simulation_not_actual_revenue`, `hh-agent monetization-plan`, `GET /api/monetization/overview`), and strict-CSP printable white-label HTML dossiers (`hh-agent consultant-dossier`, `GET /api/consultant-dossier/{vacancy_id}`).
- **Offline ingestion ahead of the `2027-02-08` `hh.ru` API pivot (`C-205`–`C-207`, `C-209`, `C-212`):** local JSON/CSV career-feed importer with zero OAuth or network calls (`hh-agent import-career-feed`), zero-fabrication screening-gap report (`hh-agent screening-gaps`), unified Web UI card stage dictionary, Zero-Secret plugin manifests ([Antigravity](deploy/plugin-manifests/antigravity-plugin.json), [Codex](deploy/plugin-manifests/codex-mcp-manifest.json)), and `sync-live` deprecation advisory in `hh-agent doctor`.

## Four career lifecycle modes & agentic architecture (2026–2028)

Unlike one-off auto-apply scripts used only between jobs, `hh-agent` operates across your entire career lifecycle ([Chapter 25, RU](docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md)):

1. **Four lifecycle modes (`hh-agent career-os`):** `passive_radar` (`0` outbound replies while employed, tracking net salary quartiles and your single highest-leverage skill gap), `selective_upgrade` (up to `3`/day requiring `+15%` net pay uplift with contact escrow), `active_precision` (targeted portfolio up to `18`/day), and `calm_recovery` (burnout-safe `<= 5` vacancies and `<= 45` min/day, blocking sub-minimum-wage and pay-to-apply schemes).
2. **Cloud-VM agent governance (`hh-agent cloud-agent-config`):** always-on cloud agent computers (`Anthropic Claude Duet`, `OpenAI Dots`, `Meta Muse`, `xAI Grok Bot`) and local hosts (`Antigravity`, `OpenAI Codex CLI`) operate via 28 read-only MCP tools and a cryptographic `PolicyEnvelopeMandate` pinned to your `Master Fact Ledger` SHA-256. Any profile edit or Kleene-unknown mandatory requirement pauses execution fail-closed.
3. **Employer inquiries and salary.** `hh-agent a2a-handshake` checks requirements against the profile and withholds contact details. The library supports W3C VC verification and a separate [local Nash calculation](docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md). Keep the estimate private because it can reveal your minimum.

See the [7-perspective SOTA 2026–2028 analysis and roadmap (RU)](docs/20_AGI_FIRST_PRINCIPLES_AND_SOTA_PLAN_2026_2028.md), the [2025–2026 hh.ru / Habr / `hhru/api` OSINT synthesis (`v1.10.0`, RU)](docs/21_HH_OSINT_2025_2026_PUBLICATIONS_AND_SOTA.md), the [3-tier launch & simplification architecture (`v1.12.0`, RU)](docs/23_SIMPLIFICATION_LAUNCH_ARCHITECTURE_AND_OPTIMIZATION.md), and [Personal Career OS, Cloud Agents & A2A (`2027`, RU)](docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md).

## Quick start (3 launch tiers)

1. **5 seconds in your browser (zero install, zero backend):** open `https://konkovdv.github.io/hh-agent/try.html` — browser CSP `connect-src 'none'` enforces strict local execution inside the tab (skills graph, hh.ru 3-folder prediction, progressive 13–22% tax, red flags, and Anti-Slop).
2. **20 seconds locally (full Career OS: DOCX, SQLite, Autopilot, Antigravity & Codex MCP):** run one command from the repository root (no account, API access, or LLM key needed for demo).
3. **Personal HTTPS server on a VPS.** Set up DNS and run `bash deploy/deploy-vps.sh your-domain.example`. The first Docker build compiles Caddy with rate limiting. [Deployment guide](docs/operations.md#личный-247-https-сервер-vps--caddy).

```powershell
# Windows (out-of-the-box workspace + 1-click Antigravity & Codex MCP setup)
.\start.bat -ConnectAgents

# Windows (demo with synthetic fixtures)
.\start.bat -SeedDemo
```

```bash
# Linux or macOS (out-of-the-box workspace + 1-click Antigravity & Codex MCP setup)
./start.sh --connect-agents

# Linux or macOS (demo)
./start.sh --demo
```

Open `http://127.0.0.1:8787/` (the **«Старт и Автопилот»** tab walks through uploading a `.docx`/`.txt` résumé file, connecting official `hh.ru` OAuth 2.0, controlling the background autopilot cycle, and wiring Antigravity + Codex in one click). If prompted, enter `HH_AGENT_MCP_TOKEN` from the local `.env` file. Stop the server with `Ctrl+C`. The demo keeps its database, review cards and any imported profile under `outputs/demo/`. Run `start.bat` or `./start.sh` without flags to use a separate working database.

### Using Codex

Start the dashboard with MCP enabled. From the repository root on the Codex CLI machine, run the following commands. If the CLI cannot find `hh-agent`, install it with `python -m pip install -e . --no-deps`.

```bash
hh-agent connect-agents --client codex --dry-run
hh-agent connect-agents --client codex
python scripts/check_codex.py
```

This leaves Antigravity untouched. The check runs the registered bridge from a temporary directory and parses a synthetic vacancy without a model call. Start a new Codex session and ask it to compare a vacancy with your profile, cite evidence and list interview questions. Tool results become visible to the client.

When both the dashboard and clients are configured, run `python scripts/check_runtime.py` (or add `--client codex` / `--client antigravity`) to verify the dashboard, bridges, and status in one pass. See [diagnostics (RU)](docs/operations.md#проверка-подключений).

## Run an offline check from a source archive

Download the ZIP of `main` from **Code** and extract it. From the repository root, run the following with Python 3.12+.

```bash
python -S scripts/check_offline.py
```

The script runs `compare-offers` twice, checks the relocation option and inspects the MCP catalog. The sample ranking stays the same when relocation is enabled. For a separate office job in another city the location score changes from 1.5 to 3.8 out of 5.

To exercise the full offline path — from résumé import and inbox deduplication through approval, ATS verification, interview feedback, calendar export, and ZIP backup recovery — run:

```bash
python -I -S -B scripts/check_cycle.py
```

For the raw results set `$env:PYTHONPATH = "src"` in PowerShell or `export PYTHONPATH=src` in Bash.

```bash
python -S -m hh_agent compare-offers --relocation-ready
python -S -m hh_agent search-lab --k 5 --budget 20
```

Offer comparison includes the entire input. The [search experiment](docs/evaluation.md) excludes closed listings and manual steps before it measures how many jobs the extra fields recover. The queue offers the same comparison for reviewable cards. Track changing requirements with the card history. The meetings tab flags schedule conflicts, exports a calendar entry without private notes and compares two sets of funnel counts.

Open `konkovdv.github.io/hh-agent/en.html` for interactive examples built from the latest release tag. See the [changelog](CHANGELOG.md) for changes since the latest tag.

## Reviewing a vacancy

For a preview without saving, open **Старт и Автопилот → Экспресс-разбор вакансии** and paste the job description. Check the match, gaps and evidence for each draft. **Перенести текст в «Вакансии»** fills in the vacancy form for review. API clients should display the letter only when `cover_letter.status` is `draft`. Skipped scores are `null`.

1. Open **Профиль** to import a résumé as hh.ru JSON, Markdown or text. Use the CLI for DOCX. Select **Сравнить с профилем** to check missing facts, repeated claims and conflicting dates. **Заменить профиль** replaces the entire profile.
2. Paste the vacancy in **Вакансии**. Add the location and work format. Live API access depends on permissions.
3. In **Очередь**, choose **Сверить с резюме** to inspect which profile entries support the résumé. Choose which contact fields to export.
4. Expand **Факты в письме** to check each quote, role and source label. You can remove examples and save your selection with **Сохранить выбор**. Read the updated letter before choosing **Одобрить черновик**. After submitting manually on hh.ru, select **Я отправил отклик на hh.ru** to record it.
5. Track responses under **Отклики** and practise for interviews under **Собеседование**.

Source labels come from the local profile. Employers have not independently verified the claims. Regenerate legacy drafts that lack a source snapshot. See the [review API and migration notes](docs/operations.md). The `approve` command records approval only. Run `confirm-sent` after applying on the job site.

## CLI

```bash
python -m pip install -e . --no-deps
hh-agent init
hh-agent import-resume --file resume.docx --preview
```

Review the comparison. To replace the profile, substitute the returned `revision` for `REVISION`.

```bash
hh-agent import-resume --file resume.docx --confirm REVISION
hh-agent check-profile --profile data/private/candidate_profile.json
hh-agent serve --with-mcp --policy config/config.local.toml --profile data/private/candidate_profile.json
```

`init` preserves existing settings. To compare two source files without writing a profile, run `hh-agent import-resume --compare-with earlier.docx --file resume.docx`. To merge two or more résumés into a single Master Fact Ledger without losing role-targeted slots, run `hh-agent merge-resumes --files cv1.docx cv2.docx --preview` ([SOTA 2026 Fact Ledger `v1.13.0`, RU](docs/24_SOTA_2026_FACT_LEDGER_MERGE_STAR_AND_ATS_ROUNDTRIP.md)). Keep personal files outside version control. The working database is `outputs/hh_agent.db`. Docker uses a separate volume.

To reproduce the offline checks, run the commands below from the checkout.

```bash
hh-agent demo --db outputs/demo.db --review-dir outputs/demo_review
hh-agent express --vacancy-id osint_fintech_fresh
hh-agent coach-facts --vacancy-id osint_fintech_fresh
hh-agent verify-ats --vacancy-id osint_fintech_fresh --contact-scope email
hh-agent readiness --db outputs/demo.db
hh-agent career-os --mode passive_radar --current-net-rub 240000
hh-agent import-credentials --input creds.json --preview
hh-agent career-gap --demand-weights
hh-agent export-oversight-log --db outputs/demo.db --out outputs/oversight-log.json
hh-agent a2a-handshake --morning-brief
hh-agent cloud-agent-config --platform claude-duet
hh-agent connect-agents --url http://127.0.0.1:8787/mcp --env-file .env
hh-agent verify-audit --db outputs/demo.db
hh-agent verify-consistency --db outputs/demo.db
hh-agent verify-backup --file outputs/demo_backup.zip
hh-agent eval-sandbox --dataset data/fixtures/sandbox_multidomain.json
```

### Docker daily backups

Local Docker Compose keeps up to seven verified database-and-profile archives in the dedicated `hh-agent-backups` volume (weekday slots `day-1.zip`..`day-7.zip` in UTC, verified via trial restore on startup). Run `python scripts/check_runtime.py --require-backup` to verify that today's UTC backup passed checks. See [daily backups guide (RU)](docs/operations.md#ежедневные-копии-панели).

An approved draft can be returned to review with **Отозвать одобрение** before manual submission. This invalidates the previous approval. If you have already applied on the job site, record the submission instead.

## Scope and privacy

Profile labels describe where claims came from. The software cannot establish whether an employer attested to them. The ranking model is a simulation, and its scores do not measure hiring outcomes. On the preregistered synthetic holdout (48 vacancies across 8 domains), the selective cascade declined to reorder all 25 eligible items. Its tie-averaged nDCG of 0.8494 matched filtered Tier 1 exactly (difference 0.0). Unguarded reordering scored 0.6351. The zero-variance result provides no evidence of an improvement. Independent human ratings and Cohen’s κ are still pending. See the [evaluation](docs/evaluation.md) and [verification registry](CLAIMS_REGISTRY.md).

The dashboard hosts 28 read-only MCP tools at `/mcp`. Only connect trusted clients. External language models and Telegram can transmit data outside your computer. Review the [configuration](config/config.example.toml) and [environment variables](.env.example) first.

Releases starting from `v1.7.0` (latest: `v1.21.1`) are published via a three-stage workflow with `SHA256SUMS.txt` and signed SLSA Provenance v1 attestations ([release verification guide](docs/release.md)).

[Operations](docs/operations.md) · [SOTA 2026–2028 Plan (RU)](docs/20_AGI_FIRST_PRINCIPLES_AND_SOTA_PLAN_2026_2028.md) · [Gemini 4 Quota Router (RU)](docs/22_GEMINI4_MULTI_ROLE_ORCHESTRATION_AND_TOKEN_OPTIMIZATION.md) · [Token & Log Efficiency Playbook (RU)](docs/29_TOKEN_AND_QUOTA_OPTIMIZATION_PLAYBOOK.md) · [Launch Architecture v1.12 (RU)](docs/23_SIMPLIFICATION_LAUNCH_ARCHITECTURE_AND_OPTIMIZATION.md) · [Fact Ledger & ATS Round-Trip v1.13 (RU)](docs/24_SOTA_2026_FACT_LEDGER_MERGE_STAR_AND_ATS_ROUNDTRIP.md) · [Personal Career OS & A2A 2027 (RU)](docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md) · [2027 Readiness (RU)](docs/27_2027_REGULATORY_AND_MARKET_READINESS.md) · [SOTA OSS & Product Radar review (RU)](docs/30_OPEN_SOURCE_AND_PRODUCT_RADAR_SOTA_2027.md) · [Architecture](ARCHITECTURE.md) · [ADR](docs/adr/README.md) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)
