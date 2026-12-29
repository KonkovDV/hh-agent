---
name: hh-agent
description: Local-first Verifiable Fit & Human-Agency Career OS for hh.ru / hh.kz (24 read-only Zero-PII MCP tools, 1-pass Express triage, Multi-Resume Fact Ledger, CAR/STAR bullet coach, and ATS DOCX round-trip verifier).
---

# `hh-agent` Portable Agent Skill (Antigravity · Claude Code · Codex CLI · Cursor)

Use this skill when assisting a user with `hh.ru` / `hh.kz` job search, vacancy triage, progressive Russian NDFL (13–22%) & CIS multi-currency offer comparison, Zero-Fabrication résumé tailoring, or interview preparation.

## 1. Quick MCP Connection

- **1-click Antigravity + OpenAI Codex CLI:**
  ```bash
  hh-agent connect-agents --url http://127.0.0.1:8787/mcp --env-file .env
  ```
- **Claude Code (`stdio`):**
  ```bash
  claude mcp add hh-agent -- hh-agent-mcp --transport stdio
  ```

## 2. Token-Miser Agent Workflow (Save ~75% Context Quota)

1. **Fast Triage (`--compact`):** Run `hh-agent express --vacancy-file job.txt --compact` (or parse saved `hh.ru` HTML with `schema.org/JobPosting` `validThrough` via `hh-agent check-vacancy-html --file page.html`).
2. **Deep 8-Reader & 3-Folder Audit (only for `APPLY_STRONG` / `APPLY_CONSIDER`):** Call MCP `simulate_hh_8_readers`, `analyze_career_gap`, or `compare_offers_and_scorecard`.
3. **Fact Ledger & ATS Verification:**
   - Merge multiple historical CVs without losing role slots: `hh-agent merge-resumes --files cv1.docx cv2.md --preview`
   - Coach weak bullets without inventing numbers: `hh-agent coach-facts --vacancy-id <id>`
   - Verify `.docx` single-column ATS extraction & contact masking: `hh-agent verify-ats --vacancy-id <id> --contact-scope email`

## 3. Non-Negotiable Guardrails

- **Zero-Fabrication:** Never invent metrics, dates, companies, or skills absent from `CandidateProfile.evidence_facts`.
- **Two-Step Human-in-the-Loop:** All 24 MCP tools are strictly `readOnlyHint=true`. Keep final submission approval with the human (`AWAITING_APPROVAL → APPROVED → confirm-sent`).
- **Zero-PII:** Never print `.env`, `HH_AGENT_MCP_TOKEN`, or raw personal contact fields into shared logs.
