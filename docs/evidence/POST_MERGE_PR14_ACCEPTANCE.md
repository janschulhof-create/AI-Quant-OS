# PR #14 — post-merge acceptance

Date: 2026-12-14 (UTC). Owner authorisation of 2026-12-14 07:13 UTC (squash merge after final verification and a
focused review of the Market Intelligence security implementation).

## Merge

| Item | Value |
|---|---|
| Merge | performed by the owner on GitHub at 2026-12-14 07:16:41 UTC as a **merge commit** (not a squash), three minutes after the authorisation and before this session's final verification |
| Merged PR head | `ec40092` (CI on it: lint, tests, security, docker, frontend success; intelligence, market-data informational success) |
| Resulting main commit | `468a9b5` ("Merge pull request #14 …") |
| Tree check | `git diff ec40092 468a9b5` is empty: main has exactly the tested content |
| Local suite on that content | `uv run pytest` (PostgreSQL 16, real data): 462 passed, 2 skipped |

No history rewrite or re-merge was done.

## Final review against the authorisation

At the time of the merge no critical or high finding was open (the independent review of PR #14 had found 2 medium and
4 low issues, all corrected in `ec40092`). The owner's review points led to three further corrections, which were not
yet pushed when the owner merged; they are in PR #15:

| Review point | State on main `468a9b5` | PR #15 |
|---|---|---|
| DNS rebinding / resolution-to-connection consistency | answers checked, but the connection resolved again (time-of-check gap) | connection pinned to the verified address |
| Relay import replay protection | duplicates skipped per item, no per-job replay refusal | same job refused a second time |
| Citations support the claims | ids checked only | deterministic claim-support check, unsupported events withheld |
| SSRF, IPv4/IPv6 forms, proxy boundary, redirects, decompression, size, provenance, prompt injection | implemented and tested | unchanged |

Severity of the three gaps: low to medium (the sources are fixed in configuration; the development container's egress
proxy refuses every source host; the relay tool writes only to separate acceptance databases). None is critical or high.

## Invariants (main `468a9b5`)

| Check | Result |
|---|---|
| Migrations | head `0006_market_intelligence`; PR #14 adds no migration |
| Validation thresholds / risk limits | `git diff 8a45dc1 468a9b5 -- config/validation.yaml config/risk/` empty |
| API caps | daily_usd 2.0, monthly_usd 30.0 (unchanged) |
| Full Autonomy Mode | disabled, `live_venue_available: false`, `max_capital_usd: 0` |
| Live trading | impossible |
| Main CI after merge | lint, tests, security, docker, frontend success; intelligence, market-data (informational) success |

## PR #15 merge (follow-up corrections)

- Owner approved the squash merge on 2026-12-14 07:43 UTC (decision card). Tested head `a409885` (464 passed,
  2 skipped locally; all required checks green, mergeable clean) squash-merged as **`f599ccc`** at 07:44 UTC.
- Main CI on `f599ccc`: lint, tests, security, docker, frontend success; intelligence and market-data
  (informational) success. No migration in PR #15; thresholds, risk limits, API caps, Full Autonomy, live venue and
  live capital unchanged.
