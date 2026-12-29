# Study v2-005: registration and evaluation

Protocol: `docs/STUDY_PROTOCOL_V2.md` section 13. Configuration: `config/study_v2_005.yaml`. This is a replication on published data; a
PASS would not be out-of-sample evidence, and the platform cannot trade futures.

## Merge record of PR #38
- Tested head `c209272`, all required checks green, squash-merged as `e0f64ad` on 2026-12-29 13:53 UTC (identical tree).
- The owner approved the merge and the laptop update in words (2026-12-29 13:52 UTC), and one irreversible evaluation of v2-005 in a
  separate answer (13:53 UTC).
- Thresholds, risk limits, API caps, holdout and trading permissions are unchanged.

## Deployment
- The owner's laptop was updated from `a0bdf01` to `e0f64ad` after a backup that `pg_restore --list` can read (no restore drill was
  done). Schema stays at 0014, all services are healthy, the ledger chain verifies, 0 holdout accesses in the ledger, the kill switch
  stays at HALT_NEW_ORDERS.

## Registration (committed before the evaluation)
| Field | Value |
|---|---|
| Study | `v2-005`, 1 hypothesis |
| Registered at | 2026-12-29T13:56:47.533894Z, ledger seq 11740 |
| Registration digest | `abcb2722eca0238820fdb0e0b55ee8f3ebf6e588361b4717152667ffa1e795e6` |
| Ledger record hash | `012d46da072f53bb193a249c11360dbb957feebe9a33064f62bdfe4822f44e6a` |
| Code digest | `49e31be50ed8b97b347a8f9001cab89cfb979e460c48824599a4ddfe9ea1c202` |
| Dataset | `5a4000ab482de198a38f65ccf59b1a821c9eab73df0a038eadb7a8861c255588` (105 markets, 1975-01-01 to 2024-03-29) |
| Place in the error budget | study 5, alpha 0.0012, 13 hypotheses counted |

The digest was computed on a second machine before the registration, and matches. No strategy return had been computed on this dataset
when this file was committed.

## Result
Pending.
