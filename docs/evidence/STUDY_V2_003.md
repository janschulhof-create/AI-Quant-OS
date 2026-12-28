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
**NO TRADE: both hypotheses REJECTED.** Evaluated once on the owner's laptop, 2026-12-28T15:38:24Z, exit 0, after the registration was
in git (`e6b7f69`).

| Hypothesis | Gated Sharpe (needs 1.0) | Deflated Sharpe (needs 0.95) | Sharpe 1971-1997 / 1998-2024 | Alpha per year, t, p (Holm limit 0.0017 for the smallest) | Alpha t per half | Net excess return per year | Max drawdown | Failed hard gates |
|---|---|---|---|---|---|---|---|---|
| `xs_momentum` | 0.63 | 0.999 | 0.75 / 0.56 | 3.6 %, 3.22, 0.0006 | 3.41 / 1.62 | 10.3 % | -55 % | sharpe |
| `trend_vol_target` | 0.51 | 0.98 | 0.65 / 0.43 | 1.1 %, 1.29, 0.0986 | 2.09 / 0.21 | 5.4 % | -32 % | sharpe, alpha_after_market |

Benchmarks over the same period: US market Sharpe 0.45, equal-weighted industries 0.48. Returns are historical simulations after 10 bps per
side, in excess of T-bills.

### Reading
- Industry momentum is the first v2 hypothesis with a significant alpha, and it fails only the fixed Sharpe gate of 1.0. That gate was known
  before the run and stays. The rule is mostly market exposure with a modest extra return, and it lost 55 % at its worst.
- The effect is weaker after publication: 2.9 % a year with t = 1.62 since 1998, which alone is not significant at the usual 5 %.
- Being a replication on published data, this is not independent evidence. Only unseen data or markets can add some.
- The trend rule has no reliable return beyond the market, and almost none since 1998.
- Costs do not decide the result: both rules keep a positive excess return at 100 bps per side. That says nothing about their alpha there.
- Changing either rule and testing it again on these data would be selection on seen data.

### Ledger and integrity
- `study_started`: seq 11735, record hash `a39bdb1be7b5500ad8838fc2a74031dffa1e2ef278cb1d0f1b54370c5f36fade`.
- `study_result`: seq 11736, record hash `27d3a9ed466dc36388c305493f4633804709157f69124783671f66830c799643`.
- Full result: `study_v2/v2-003_result.json`, SHA-256 `a057ca5b8880dd4dc6844bb859d359de07df3d12d9e76877bd7fdc99aebca55f`,
  identical to the file on the laptop. Deflated Sharpe values and the Holm decisions were re-derived from its numbers and match.
- After the run: ledger chain OK (11,736 records), 0 holdout accesses, kill switch unchanged, services healthy.
