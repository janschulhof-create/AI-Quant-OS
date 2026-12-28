# Study v2-003: registration and evaluation

Protocol: `docs/STUDY_PROTOCOL_V2.md` section 10. Configuration: `config/study_v2_003.yaml`. This is a replication on published data; a
PASS would not be out-of-sample evidence.

## Merge record of PR #34
- Tested head `b2703a8`, all required checks green, squash-merged as `fc85002` on 2026-12-28 15:35 UTC (identical tree).
- The owner approved the merge, the laptop update and one irreversible evaluation of v2-003 in words (2026-12-28 15:20 UTC).
- Thresholds, risk limits, API caps, holdout and trading permissions are unchanged.

## Deployment
- The owner's laptop was updated from `d15acfc` to `fc85002` after a backup that `pg_restore --list` can read (no restore drill was
  done). Schema stays at 0014, all services are healthy, the ledger chain verifies (11,734 records), 0 holdout accesses, the kill switch
  stays at HALT_NEW_ORDERS, and the search pause is active.

## Registration (committed before the evaluation)
| Field | Value |
|---|---|
| Study | `v2-003`, 2 hypotheses |
| Registered at | 2026-12-28T15:37:10.509936Z, ledger seq 11734 |
| Registration digest | `b253018429b9568b0ca23b8622facd8ffe730951e1af7999c9365441b70d0c0c` |
| Ledger record hash | `87ee4443c45a524f65b5ddeb37f533daf379db10171728ac4853afeb41fde2a1` |
| Code digest | `527e4b77e552e8363e88c193a09735af6934fe6137acce2c8499392a2f40b834` |
| Dataset | `c86f50394c044d4977452f82514210fe02b1a471aecea145bec8d6c161da028b` (49 industries, 1969-07-01 to 2024-12-31) |
| Place in the error budget | study 3, alpha 0.0034, 11 hypotheses counted |
| Libraries | numpy 2.5.5, pandas 3.1.2, scipy 1.18.1 |

The digest was computed on a second machine before the registration, and matches. No strategy return had been computed on this dataset
when this file was committed.

## Result
Not evaluated yet.
