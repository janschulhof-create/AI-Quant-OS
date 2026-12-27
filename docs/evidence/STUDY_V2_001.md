# Study v2-001: registration and evaluation

Protocol: `docs/STUDY_PROTOCOL_V2.md`. Configuration: `config/study_v2.yaml`.

## Merge record of PR #32
- Tested head `6a7ecd8`, all required checks green, squash-merged as `56ac3fe` on 2026-12-27; CI on `56ac3fe` green.
- The owner approved the merge, the laptop update and one evaluation of v2-001 in words (2026-12-27 17:59 UTC).
- Thresholds, risk limits, API caps, holdout and trading permissions are unchanged.

## Deployment
- The owner's laptop was updated from `67c9005` to `56ac3fe` after a backup that `pg_restore --list` can read (no restore
  drill was done). Schema stays at 0014, all services are healthy, the ledger chain verifies (11,728 records), the kill
  switch stays at HALT_NEW_ORDERS, and the search pause is active.
- Before the restart the old version still wrote 10 more v1 validation looks. They do not affect the v2 gates.

## Registration (committed before the evaluation)
| Field | Value |
|---|---|
| Study | `v2-001`, 6 hypotheses |
| Registered at | 2026-12-27T18:28:02.421236Z, ledger seq 11728 |
| Registration digest | `a0a2454b97840082573087fb5a4834fc3ad65384b8761ace7c050d1ed834f0e1` |
| Ledger record hash | `c4578236dd9d972ffd389fa2b2f76eb28371288a809c91db42136a9ed12f7bfe` |
| Code digest | `26b4e4c3dad8981e3c337fa5154d840b5742a9147cd843aea96dce7f3cf631f6` |
| Dataset | `afaf368344f70bb284447fb8121280723ec928bb3cc6ae90379c54b7f42a3207` (464 pairs, 480 instruments, none left out) |
| Libraries | numpy 2.5.5, pandas 3.1.2, scipy 1.18.1 |

The digest was reproduced independently on a second machine from `56ac3fe` and a separately built panel.
No strategy return had been computed on this dataset when this file was committed.

## Result
Not evaluated yet.
