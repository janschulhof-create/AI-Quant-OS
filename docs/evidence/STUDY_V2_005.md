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
**NO TRADE: the hypothesis is REJECTED.** Evaluated once on the owner's laptop, 2026-12-29T13:58:22Z, exit 0, after the registration was in
git (`4d10115`).

| Measure of `trend_carry` | Result | Needed |
|---|---|---|
| Gated Sharpe | 0.49 (daily: 1980 to 2009 0.60, 2010 to 2024-03 0.30) | 1.0 |
| Deflated Sharpe | 0.936 | 0.95 |
| Net return at twice the costs | -9.3 % over 44 years | above 0 |
| Alpha per year | 6.4 %, t 3.74, p 0.00009 | p at most 0.00122: passed |
| Alpha per half | 7.7 % (t 3.71), then 1.4 % (t 0.49) | second half above 0: passed, but not significant |
| Net excess return per year, max drawdown | 5.0 %, -33 % | net return above 0: passed |
| Always long, same construction, no costs | Sharpe 0.54 | soft gate, missed |
| US stock market | Sharpe 0.50 | soft gate, passed |

Failed hard gates: sharpe, net_return_2x_costs, deflated_sharpe. The other eight passed. Returns are historical simulations after the costs of section
13, in excess of T-bills.

| Reported only | Sharpe | 1980 to 2009 | 2010 to 2024 |
|---|---|---|---|
| trend alone | 0.37 | 0.48 | 0.12 |
| carry alone | 0.17 | 0.18 | 0.12 |
| only bonds | 0.59 | 0.58 | 0.60 |
| only currencies | 0.50 | 0.75 | -0.20 |
| only energy | 0.29 | 0.37 | 0.10 |
| only metals | -0.02 | -0.02 | -0.04 |
| only stock indices | -0.10 | -0.31 | 0.24 |
| only agricultural | -0.13 | -0.12 | -0.16 |

### Reading
- **The effect was real in the past and is weak since 2010.** The alpha is clearly significant over the whole time, but almost all of it comes from
  before 2010. This agrees with what others report about trend following.
- **Costs decide.** The rule trades 69 times its equity a year, rolls included. At twice the costs the alpha falls from 6.4 % to 1.3 %, so costs
  take about 5 % a year. The costs before 2003 rest on factors set from memory, so this gate is less certain than the others. The Sharpe gate
  fails in any case, also in the cheap years after 2010.
- **Bonds alone look best, and that is not a finding.** It is the best of eight reported parts, in decades of mostly falling interest rates.
  Testing it on these data now would be selection on seen data.
- The rule is not tested again or changed on this history.

### Ledger and integrity
- `study_started`: seq 11741, record hash `647858b27b45042a57a149b4c572d715b1a2f7e1f141a3f8c64d0be6ee008912`.
- `study_result`: seq 11742, record hash `aceeee52fbc9b5ecd4b443e5f5302a26f2d6eb7c8801ce2847ed6dfcf0444103`.
- Full result: `study_v2/v2-005_result.json`, SHA-256 `567912d2f9fd7e5f3b1d7c6c8ab1f994ff47935ddc7b5294fc26cf52603eb1cd`,
  identical to the file on the laptop. The deflated Sharpe was re-derived from its numbers and matches.
- After the run: ledger chain OK (11,742 records), 0 holdout accesses, kill switch unchanged, services healthy.
