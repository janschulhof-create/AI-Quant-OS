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
Not evaluated yet.
