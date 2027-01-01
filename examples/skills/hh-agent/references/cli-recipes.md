# hh-agent CLI Recipes (Loaded On Demand)

Run commands from the repository root and pass `--profile` explicitly so the CLI does not fall back to the synthetic fixture profile. Note that Docker volumes and host files may hold different profiles.

## Compact vacancy triage

```bash
hh-agent check-vacancy-html --file page.html
hh-agent express --vacancy-file job.txt --profile data/private/candidate_profile.json --compact
hh-agent screening-gaps --vacancy-file job.json --profile data/private/candidate_profile.json
```

## Offline feeds & credentials (2027-ready, zero OAuth)

```bash
hh-agent import-career-feed --input feed.json --out-inbox-dir data/private/vacancies
hh-agent import-credentials --input creds.json --profile data/private/candidate_profile.json --preview
hh-agent import-credentials --input creds.json --profile data/private/candidate_profile.json --confirm REVISION
python scripts/check_api_pivot.py
```

## Multi-résumé Master Fact Ledger & ATS verification

```bash
hh-agent merge-resumes --files cv1.docx cv2.md --include-current --preview
hh-agent merge-resumes --files cv1.docx cv2.md --include-current --confirm REVISION
hh-agent coach-facts --profile data/private/candidate_profile.json
hh-agent verify-ats --profile data/private/candidate_profile.json --vacancies JOBS.json --vacancy-id ID --contact-scope email
```

## Career gap & post-application checks

```bash
hh-agent career-gap --profile data/private/candidate_profile.json --demand-weights
hh-agent export-oversight-log --db outputs/hh_agent.db --out outputs/oversight-log.json
```
