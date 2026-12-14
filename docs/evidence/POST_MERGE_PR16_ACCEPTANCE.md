# Post-merge acceptance — PR #16 (data contamination and research provenance policy v1)

Owner authorisation: 2026-12-14 07:57 UTC ("You are authorized to perform the squash merge of PR #16 after successful
final verification").

## Merge facts

| Item | Value |
|---|---|
| Verified PR head | `c7d7984` (base = main `f599ccc`, mergeable `clean`) |
| Required checks on the head | lint, tests, security, docker, frontend: success (intelligence, market-data informational: success) |
| Merge | squash, **`7813078`** (2026-12-14 ~08:04 UTC) |
| Local suite on the head before merge | 485 passed, 2 skipped (PostgreSQL 16, real data) |
| Local suite on main `7813078` after merge | **487 passed, 2 skipped**, exit 0 (PostgreSQL 16, real data) |
| Main CI after merge | lint, security, docker, frontend success; `tests` first failed in its setup step: `apt-get update` got HTTP 403 from a third-party apt source of the runner image (`packages.microsoft.com`), before any test ran. Re-run of the failed job requested; the CI step is hardened in the next PR (`apt-get update` failure of a third-party list no longer aborts the job) |

## Verification points

| Point | Result |
|---|---|
| Open critical / high findings | none: the independent review's 2 high findings (queued discovery tasks, pre-policy memory) were fixed before merge |
| Migration 0007 | fresh PostgreSQL: `aiq db upgrade` None → `0007_information_exposures`, `aiq db current` = head; existing 0006 database (251 intel items) upgraded to 0007 with all records kept |
| Exposure ledger integrity | PostgreSQL trigger `information_exposures_append_only` present; a direct `UPDATE` and `DELETE` were refused by the database; ORM guard tested |
| Information classification | `tests/unit/test_information_policy.py` (22) incl. fail-closed dates, repository providers, arXiv revisions, MI purpose gate, queued-task re-screening |
| Statistical thresholds, risk limits, research splits | `git diff f599ccc c7d7984 -- config/validation.yaml config/risk config/research.yaml` empty |
| API budgets | `config/agents/llm.yaml`: daily_usd 2.0, monthly_usd 30.0 (unchanged) |
| Sealed holdout | `holdout_access_ledger`: 0 accesses (local real database) |
| Full Autonomy / live | `full_autonomy_mode: disabled`, `live_venue_available: false`, `max_capital_usd: 0`; no live execution path |

## Correction found after the merge

The policy's §6 disclosed "21 holdout-period publications" from the local acceptance database (runs of
2026-12-13). The lineage audit (`docs/evidence/CONTAMINATION_LINEAGE_AUDIT.md`) also covered the committed export
of the 2026-12-12 runs and found more: the disclosure is corrected there and in `DATA_CONTAMINATION_POLICY.md` §6.
