# Raw evidence of the real Claude API runs (2026-12-12)
Summary and interpretation: `docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md`. No file here contains a credential.

| File | Content |
|---|---|
| `ai_run1_FAILED_datetime_bug.*` | `aiq ai-run` output of AI run 1, which crashed (defect 1) |
| `ai_run2_manual_*` | `aiq ai-run` output of AI run 2 (manual start), with start/finish times |
| `orchestrator*.log` | Orchestrator logs, parts 1–4 (split by the three restarts in `orchestrator_restarts.txt`); runs 3–8 |
| `accelerated_schedule.diff` | The only differences between the committed `config/` and the runtime overlay |
| `auth_failure_*.json/.log` | Real HTTP 401 test with a deliberately invalid key (separate SQLite DB) |
| `db_export.json` | Read-only export of the platform database at ~21:57 UTC (`scripts/export_ai_evidence.py`) |
| `ai_code/*.py` | The strategy code written by Claude and run in the sandbox, named by AI id and code hash |
| `citation_verification.json` | Re-resolution of every cited source against Crossref/OpenAlex/arXiv/GitHub (2026-12-13, `scripts/verify_citations.py`) |

Redacted 2026-12-13: provider request/message ids are stable hashes; local paths are placeholders.
