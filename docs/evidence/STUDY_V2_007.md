# Study v2-007: registration and evaluation

Protocol: `docs/STUDY_PROTOCOL_V2.md` section 15. Configuration: `config/study_v2_007.yaml`. This is a replication on published data; a
PASS would not be out-of-sample evidence, and the platform cannot trade currency futures.

## Merge record of PR #42
- Tested head `cb0712e`, all required checks green, squash-merged as `7c1ef71` on 2026-12-29 17:06 UTC (identical tree).
- The owner approved the merge, the laptop update, one irreversible evaluation of v2-007 and the publication of the v2-006 result file in one
  typed sentence (2026-12-29 16:58:46 UTC).
- Thresholds, risk limits, API caps, holdout and trading permissions are unchanged.

## Deployment
- The owner's laptop was updated from `02fcef1` to `7c1ef71` after a backup that matches its checksum and that `pg_restore --list` can read (no
  restore drill was done). Schema stays at 0014, all services are healthy, the ledger chain verifies (11,746 records), 0 holdout accesses, the
  kill switch stays at HALT_NEW_ORDERS.

## Registration (committed before the evaluation)
| Field | Value |
|---|---|
| Study | `v2-007`, 1 hypothesis |
| Registered at | 2026-12-29T17:08:01.387233Z, ledger seq 11746 |
| Registration digest | `d840f993da85fa20d52ea0e6b36504668afc124f30553b6aabf0347f94a19d49` |
| Ledger record hash | `34188911577ce3acbd42408f0aa046a38e3fd57a9f842694d25d3030bff8d8b1` |
| Code digest | `b146b61c52ec61acb034a4546b8b7824359bf830ce72eb68760dacdf1bc54f51` |
| Dataset | `2ccbb8e3929b78fff1330695d34f905858a45acfc703602a667d0be5ec6356b0` (13 currencies, 1971-01-01 to 2024-03-28) |
| Place in the error budget | study 7, alpha 0.00062, 15 hypotheses counted |

The digest was computed on a second machine before the registration, and matches. No strategy return had been computed on this dataset
when this file was committed.
