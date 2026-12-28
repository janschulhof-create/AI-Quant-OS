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
**NO TRADE: all 3 hypotheses REJECTED.** Evaluated once on the owner's laptop, 2026-12-28T14:53:08Z, exit 0, after the
registration was in git (`8125a4e`).

| Hypothesis | Sharpe (needs 1.0) | Deflated Sharpe (needs 0.95) | Sharpe 2020-07..2022-09 / 2022-10..2024-12 | Alpha p-value | Net return | Max drawdown | Failed hard gates |
|---|---|---|---|---|---|---|---|
| `order_flow` | 1.02 | 0.74 | 1.49 / 0.39 | 0.0731 | 872 % | -88 % | deflated_sharpe, alpha_after_market |
| `low_funding` | 0.67 | 0.46 | 0.92 / 0.34 | 0.7393 | 137 % | -94 % | sharpe, deflated_sharpe, alpha_after_market |
| `uncrowded_market` | 0.27 | 0.17 | 0.36 / 0.17 | 0.9045 | -26 % | -89 % | sharpe, net_return, net_return_2x_costs, deflated_sharpe, alpha_after_market |

Benchmarks over the same period: BTC Sharpe 1.14, equal-weighted universe 0.78. Returns are historical simulations after
25 bps per side.

### Reading
- `order_flow` is the first v2 hypothesis above the fixed Sharpe gate (1.02), and it beats the universe. It still fails: the deflated
  Sharpe is 0.74, the return left after the market is not significant (p = 0.073, Holm limit 0.0025), BTC had a higher Sharpe, and most of
  the result comes from the first half. It is a lead at most, not a candidate.
- Both funding rules did worse than simply holding the universe. Avoiding crowded markets cost return in this period.
- Look-ahead and parameter checks passed for all three. Power was low (protocol section 9), so a modest edge in order flow is not excluded.
- Changing `order_flow` and testing it again on these data would be selection on seen data. Only new data can confirm it.

### Ledger and integrity
- `study_started`: seq 11732, record hash `5a32b68e95269120b29cf49eb7621a22b6aea513d300042518ea99d036b8530b`.
- `study_result`: seq 11733, record hash `a9fe0e80099cc7b86afd5ee8e185165eab073f9e7fef2e120ca5bfee50ba2bc0`.
- Full result: `study_v2/v2-002_result.json`, SHA-256 `27e27338317190f929c320769c9e8f30151ab60b8c121a716a7cc7a82e352fe8`,
  identical to the file on the laptop. Deflated Sharpe values and the Holm decisions were re-derived from its numbers and match.
- After the run: ledger chain OK (11,733 records), 0 holdout accesses, kill switch unchanged, services healthy.
