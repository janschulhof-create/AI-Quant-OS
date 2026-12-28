# Study v2-002: registration and evaluation

Protocol: `docs/STUDY_PROTOCOL_V2.md` section 9. Configuration: `config/study_v2_002.yaml`.

## Merge record of PR #33
- Tested head `dc80916`, all required checks green, squash-merged as `d15acfc` on 2026-12-28 (identical tree).
- The owner approved the merge, the laptop update and one irreversible evaluation of v2-002 in words (2026-12-28 14:14 UTC).
- Thresholds, risk limits, API caps, holdout and trading permissions are unchanged.

## Deployment
- The owner's laptop was updated from `56ac3fe` to `d15acfc` after a backup that `pg_restore --list` can read (no restore drill was
  done). Schema stays at 0014, all services are healthy, the ledger chain verifies (11,731 records), the kill switch stays at
  HALT_NEW_ORDERS, and the search pause is active.

## Registration (committed before the evaluation)
| Field | Value |
|---|---|
| Study | `v2-002`, 3 hypotheses |
| Registered at | 2026-12-28T14:51:47.275345Z, ledger seq 11731 |
| Registration digest | `8161016e8f8e59e11a9acba7055018da4c9637dfac496ad54233da249a117332` |
| Ledger record hash | `c326e9baa82b8ca3fe8ba5c38cb570c719ab8ac2c67ee7f5d6abefa5238b91cb` |
| Code digest | `60e72a8987a1def140170207246036f7b572e9f61066a704b1d4c2a30a7e2d16` |
| Dataset | `8abbf13e941fa2c32eac4ca005fa2c7c27b0190ec7c66f5d7990eb5385ddc78b` (480 instruments, 343 with funding) |
| Place in the error budget | study 2, alpha 0.0076, 9 hypotheses counted |
| Libraries | numpy 2.5.5, pandas 3.1.2, scipy 1.18.1 |

The digest was computed on a second machine from a separately downloaded panel before the registration, and matches. No strategy
return had been computed on this dataset when this file was committed.

## Result
Not evaluated yet.
