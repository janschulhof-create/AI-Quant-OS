# Study v2-004: registration and evaluation

Protocol: `docs/STUDY_PROTOCOL_V2.md` section 11. Configuration: `config/study_v2_004.yaml`. This is a replication on published data; a
PASS would not be out-of-sample evidence.

## Merge record of PR #35
- Tested head `ae3ae81`, all required checks green, squash-merged as `c3071cb` on 2026-12-28 18:00 UTC (identical tree).
- The owner approved the merge, the laptop update and one irreversible evaluation of v2-004 in words (2026-12-28 17:02 UTC).
- Thresholds, risk limits, API caps, holdout and trading permissions are unchanged.

## Deployment
- The owner's laptop was updated from `fc85002` to `c3071cb` after a backup that `pg_restore --list` can read (no restore drill was
  done). Schema stays at 0014, all services are healthy, the ledger chain verifies (11,737 records), 0 holdout accesses in the ledger,
  the kill switch stays at HALT_NEW_ORDERS, and the search pause is active.

## Registration (committed before the evaluation)
| Field | Value |
|---|---|
| Study | `v2-004`, 1 hypothesis |
| Registered at | 2026-12-28T18:01:51.125105Z, ledger seq 11737 |
| Registration digest | `71134bfb04bd0d2974540afbe6a592a098163d71d22537e87c50e0d0ac5a1c0f` |
| Ledger record hash | `3a7943735c25449bc1da3cd54fbeda287eaf4db8b3bf49051da64dbd00f249a8` |
| Code digest | `859ab3e7b559847235eee96fb35e4eec6c37484518611534785e0a9eb173fc9f` |
| Dataset | `bcc4f0424f62f57a0c970f63de38c8a25f47a9db66104d1314770de845d83403` (45 portfolios, 1990-07-02 to 2024-12-31) |
| Place in the error budget | study 4, alpha 0.0019, 12 hypotheses counted |
| Libraries | numpy 2.5.5, pandas 3.1.2, scipy 1.18.1 |

The digest was computed on a second machine before the registration, and matches. No strategy return had been computed on this dataset
when this file was committed.

## Result
**NO TRADE: the hypothesis is REJECTED.** Evaluated once on the owner's laptop, 2026-12-28T18:02:52Z, exit 0, after the registration was in
git (`0199f4e`).

| Measure of `xs_momentum` | Result | Needed |
|---|---|---|
| Gated Sharpe | 0.34 (1992 to 2008-06: 0.59, 2008-07 to 2024: 0.13) | 1.0 |
| Deflated Sharpe | 0.60 | 0.95 |
| Alpha per year | 0.7 %, t 0.43, p 0.335 | p at most 0.0019 |
| Alpha per half | 3.8 % (t 1.58), then -2.7 % (t -1.43) | second half above 0 |
| Net excess return per year, max drawdown | 4.3 %, -57 % | net return above 0 |
| Reported: alpha at 2x / 3x costs | -0.4 % / -1.4 % | |
| Reported: alpha inside regions | 1.0 %, t 1.44 | t above 1.65 for the reading in section 11 |

Failed hard gates: sharpe, deflated_sharpe, alpha_after_market, alpha_second_half. Benchmarks: developed markets without the US Sharpe 0.30,
equal-weighted portfolios 0.36. Returns are historical simulations after 20 bps per side, in excess of T-bills.

### Reading (rules fixed in section 11 before the run)
- **Not confirmed.** The rule did no better than holding all 45 portfolios equally. The rule is not tested again on other history.
- As in the US, the first half was better than the second. Since mid-2008 the estimated alpha is negative, though not significantly.
- The rule inside regions misses its fixed threshold (1.44 against 1.65), so it supports no claim. Making it the main rule now would be
  selection on seen data.
- Power was low (about 35 % for an effect as large as in the US), so this does not disprove momentum. It does remove the support that a
  second set of markets could have given to the v2-003 result.

### Ledger and integrity
- `study_started`: seq 11738, record hash `008224842d4a1e99d5b46b7e8e78bd50b71ac84260c78e6c7b2afd1a2713bcbe`.
- `study_result`: seq 11739, record hash `30d632345b3c4851d6ceb3c6c52053d880d87db18d9eb1b11212edbbf8395023`.
- Full result: `study_v2/v2-004_result.json`, SHA-256 `75984ec3f71a4ca6b85b374a0e91e3c3d82ca3fa0b4a2496f000603ffad736d3`,
  identical to the file on the laptop. The deflated Sharpe was re-derived from its numbers and matches.
- After the run: ledger chain OK (11,739 records), 0 holdout accesses, kill switch unchanged, services healthy.
