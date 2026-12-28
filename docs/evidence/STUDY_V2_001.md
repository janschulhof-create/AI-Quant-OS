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
**NO TRADE: all 6 hypotheses REJECTED.** Evaluated once on the owner's laptop, 2026-12-28T13:13:04Z, exit 0. The owner
confirmed the single, irreversible run in words on 2026-12-28 13:11:59 UTC, after the registration was in git (`31e2649`).

| Hypothesis | Sharpe (needs 1.0) | Deflated Sharpe (needs 0.95) | Sharpe 2019-07..2022-03 / 2022-04..2024-12 | Alpha p-value | Net return | Max drawdown | Failed hard gates |
|---|---|---|---|---|---|---|---|
| `low_volatility` | 0.92 | 0.80 | 1.19 / 0.57 | 0.0080 | 856 % | -79 % | sharpe, deflated_sharpe, alpha_after_market |
| `trend_vol_target` | 0.88 | 0.78 | 1.23 / 0.51 | 0.0132 | 268 % | -50 % | sharpe, deflated_sharpe, alpha_after_market |
| `near_high` | 0.87 | 0.77 | 1.45 / 0.06 | 0.0125 | 654 % | -87 % | sharpe, deflated_sharpe, alpha_after_market |
| `xs_momentum_market_filter` | 0.68 | 0.62 | 1.15 / 0.07 | 0.0825 | 247 % | -73 % | sharpe, deflated_sharpe, alpha_after_market |
| `xs_momentum` | 0.66 | 0.60 | 1.29 / -0.11 | 0.1082 | 108 % | -94 % | sharpe, deflated_sharpe, both_halves, alpha_after_market |
| `vol_managed_market` | 0.43 | 0.39 | 0.96 / -0.09 | 0.5102 | 62 % | -61 % | sharpe, deflated_sharpe, both_halves, alpha_after_market |

Benchmarks over the same period: BTC Sharpe 0.94, equal-weighted universe 0.48. Returns are historical simulations after
25 bps per side.

### Reading
- No hypothesis reaches the Sharpe gate, none passes the deflated Sharpe and none beats BTC on Sharpe.
- The smallest alpha p-value is 0.0080 (`low_volatility`). The Holm limit for the first of six is 0.0304 / 6 = 0.0051, so
  it is not significant under the registered error budget. Without the alpha gate it would still fail the other two.
- All six were weaker in the second half of the period. Drawdowns were 50 % to 94 %.
- Not a failure of the gates to respond: look-ahead, cost, parameter and concentration checks passed for all six. Power is
  limited (protocol section 7), so a modest real edge is not excluded, only not shown.
- Some neighbouring parameters reached a Sharpe slightly above 1.0 (`low_volatility` 1.06, `trend_vol_target` 1.02).
  Switching to them now would be selection on seen data; they are not candidates.

### Ledger and integrity
- `study_started`: seq 11729, record hash `6bf7d23a73562e5367348c46df665e13b489a6b126e7d489fec053012b8f4730`.
- `study_result`: seq 11730, record hash `fd452a023377c6a1f9550bb06feb43d49e93f12f2cebd082ad7d6766c6c1324f`.
- Full result: `study_v2/v2-001_result.json`, SHA-256 `5f3fbd9509fe6676e060f08d739c79d04bafb65600c34883aaf695b02bb8d2c8`,
  identical to the file on the laptop. Deflated Sharpe values, the study alpha and the Holm decisions were re-derived from its
  numbers and match.
- After the run: ledger chain OK (11,730 records), 0 holdout accesses, kill switch unchanged, services healthy.
