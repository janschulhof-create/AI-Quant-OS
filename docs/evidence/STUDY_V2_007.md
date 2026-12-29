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

## Result
**NO TRADE: the hypothesis is REJECTED.** Evaluated once on the owner's laptop, 2026-12-29T17:09:16Z, exit 0, after the registration was in
git (`a7448cc`).

| Measure of `currency_value` | Result | Needed |
|---|---|---|
| Gated Sharpe | 0.39 | 1.0 |
| Deflated Sharpe | 0.795 | 0.95 |
| Alpha per year | 3.6 %, t 2.38, p 0.0087 | p at most 0.00062 |
| Alpha per half | 5.3 % (t 2.93), then -0.6 % (t -0.23) | second half above 0 |
| Sharpe per half (to 2009, from 2010) | 0.52, then 0.12 | both above 0: passed |
| Net return at twice the costs | 228 % over 44 years | above 0: passed |
| Profit factor | 1.63 | 1.3: passed |
| Net return, max drawdown | 340 % in total over 44 years, -37 % | net return above 0: passed |
| Share of the five best trades | 30 % of 264 trades | at most 60 %: passed |
| The same currencies always long, no costs | Sharpe -0.07 | soft gate, passed |
| US stock market | Sharpe 0.50 | soft gate, missed |

Failed hard gates: sharpe, deflated_sharpe, alpha_after_market, alpha_second_half. The other seven passed. Returns are historical simulations after the
costs of section 15, in excess of T-bills.

### Reading
- **It behaved as published, and that is too little.** The Sharpe of 0.39 is close to the 0.4 to 0.5 reported for this effect.
- **Almost all of it is from before 2010.** Since then the alpha is slightly negative and not distinguishable from zero.
- **Costs are not the problem here.** The rule still earns at five times the costs. This differs from v2-005 and v2-006.
- **The five-year window matters.** With 75 % and 125 % of it the Sharpe is 0.16 and 0.34 (stability gate passed, both positive).
- The rule is not tested again or changed on this history.

### Ledger and integrity
- `study_started`: seq 11747, record hash `da47c6a42bcacd64f99311db82a84a1ca8031aa065167062aad90693643d8e0b`.
- `study_result`: seq 11748, record hash `06aa2a8c115c03a3dfc97c8ba50dccd333f7162d25340432f0948ecac8c5276f`.
- Full result: `reports/study_v2_007_result.json` on the laptop, SHA-256 `2e9c15635c94d4bee974be9db0c83215cdee7c607c14ed28470a62d639fe3c4e`.
  The file is not in this repository yet; adding it waits for the owner's approval. The numbers above were copied from its text.
- After the run: ledger chain OK (11,748 records), 0 holdout accesses, kill switch unchanged, services healthy.
