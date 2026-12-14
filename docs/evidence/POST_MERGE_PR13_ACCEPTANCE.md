# PR #13 — post-merge acceptance

Date: 2026-12-14 (UTC). Owner authorisation of 2026-12-14 06:31 UTC (squash merge after verification).

## Merge

| Item | Value |
|---|---|
| PR head verified before merge | `6d774e7` (CI on it: lint, tests, security, docker, frontend success; intelligence, market-data informational success; mergeable clean) |
| Merge | performed by the owner on GitHub at 2026-12-14 06:30:57 UTC as a **merge commit** (not a squash), before this session acted on the authorisation |
| Resulting main commit | `8a45dc1` ("Merge pull request #13 …") |
| Tree check | `git diff 6d774e7 8a45dc1` is empty: main has exactly the tested content |

The squash requested in the authorisation did not happen because the owner merged first; the content is identical, only
the history keeps the individual commits. No re-merge or history rewrite was done.

## Post-merge verification on `8a45dc1`

| Check | Result |
|---|---|
| GitHub Actions on main | lint, tests, security, docker, frontend: success; intelligence, market-data (informational): success |
| Local full suite (PostgreSQL 16, real data) | `uv run pytest`: **431 passed, 2 skipped** (the opt-in paid API tests), exit 0 |
| Migrations | fresh PostgreSQL database: `aiq db upgrade` None → `0006_market_intelligence`; `aiq db current` = head |
| Branch protection | required checks lint, tests, security, docker, frontend |
| Validation thresholds / risk limits | `git diff 8590968 8a45dc1 -- config/validation.yaml config/risk/` empty |
| API caps | `config/agents/llm.yaml`: daily_usd 2.0, monthly_usd 30.0 (Market Intelligence 60 000 tokens/day is inside these caps) |
| Full Autonomy Mode | `aiq autonomy status`: DISABLED, `live_venue_available: false`, `max_capital_usd: 0` |
| Live trading | impossible (no live venue; `/healthz` reports `live_trading: disabled`) |
| Open security findings | none critical or high (`docs/evidence/DASHBOARD_ACCEPTANCE.md`) |

## Owner decisions recorded (2026-12-14)

Sealed holdout preserved; current news may be used for operational monitoring and isolated prospective research;
Market Intelligence 60 000 tokens/day on the lowest-cost suitable model, inside the global 2 USD/day and 30 USD/month;
continue Telegram, autonomous paper promotion and the remaining mandatory requirements.
