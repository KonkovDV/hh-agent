## Summary

Briefly describe what changed and why.

## Verification

Check the boxes you actually ran locally (leave unchecked if not applicable):

- [ ] `ruff check src tests scripts`
- [ ] `mypy src/hh_agent`
- [ ] `pytest -v`
- [ ] `python scripts/lint_claims.py`
- [ ] `python scripts/check_markdown_links.py`
- [ ] `python scripts/build_site.py --out _site && python scripts/verify_site.py _site && python scripts/lint_claims.py _site`

## Compliance & Invariants

- [ ] No CAPTCHA bypass, anti-bot evasion, browser stealth patching, UA spoofing, live interview cheating, or experience fabrication was added.
- [ ] Advisory / LLM outputs never override deterministic verdicts (`OFF == ON` in `safety/notary.py`).
- [ ] No real resumes, PII, OAuth tokens, `.env`, or SQLite runtime databases were committed.
- [ ] Documentation does not claim synthetic fixture numbers as real-world hiring rates.
- [ ] No bot `Co-authored-by` trailers were added.
