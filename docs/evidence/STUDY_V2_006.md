# Study v2-006: registration and evaluation

Protocol: `docs/STUDY_PROTOCOL_V2.md` section 14. Configuration: `config/study_v2_006.yaml`. This is a replication on published factors; a
PASS would not be out-of-sample evidence, and the platform can neither trade nor short stocks.

## Merge record of PR #40
- Tested head `8f62cd2`, all required checks green, squash-merged as `02fcef1` on 2026-12-29 15:50 UTC (identical tree).
- The owner approved the merge and the laptop update in words (2026-12-29 15:49 UTC).
- Thresholds, risk limits, API caps, holdout and trading permissions are unchanged.

## Owner decision: definition of a trade (recorded before the registration)
- **Question put to the owner:** count each July-to-July year of one factor in one region as a trade. The owner was told that the 60 % bar for
  the five best trades stays, that the check becomes easier to pass, that the study could not pass under the old definition, and that the
  evaluation happens once and cannot be undone.
- **Requested consent (Czech original):** "Schvaluji počítání obchodů po letech a jedno nevratné vyhodnocení studie v2-006."
- **Answer:** "schvaluji", 2026-12-29 16:07:49 UTC, in the project chat, as the direct reply to the message that quoted this sentence. It covers
  the definition of a trade and one evaluation of v2-006.

## Deployment
- The owner's laptop was updated from `e0f64ad` to `02fcef1` after a backup that matches its checksum and that `pg_restore --list` can read (no
  restore drill was done). Schema stays at 0014, all services are healthy, the ledger chain verifies (11,742 records), the kill switch stays
  at HALT_NEW_ORDERS.
- The study data were built there from the pinned files; the dataset id matches the one computed on the second machine.

## Registration (committed before the evaluation)
| Field | Value |
|---|---|
| Study | `v2-006`, 1 hypothesis |
| Registered at | 2026-12-29T16:08:48.466352Z, ledger seq 11743 |
| Registration digest | `81c6a40d463704a47afd259055dc46cf31d878827b62e8ce07b37ac4bbbba9e4` |
| Ledger record hash | `4c0478380f6e99a2a0a38fe138f9ab32b1c35e590711def28895607c609d58cc` |
| Code digest | `e90d4fb1ef3e4cdfb1f91ca2e8b9adfbfc6bf13f8dc531e4a310d2837b8b47ae` |
| Dataset | `2752ea2fe1175a28403b0b67a7a9828a61f9cd3532c83527788b9477b04466a9` (12 factor portfolios, 1963-07-01 to 2024-12-31) |
| Place in the error budget | study 6, alpha 0.00084, 14 hypotheses counted |

The digest was computed on a second machine before the registration, and matches. No strategy return had been computed on this dataset
when this file was committed.

## Result
**NO TRADE: the hypothesis is REJECTED.** Evaluated once on the owner's laptop, 2026-12-29T16:09:49Z, exit 0, after the registration was in
git (`21ee749`).

| Measure of `accounting_factors` | Result | Needed |
|---|---|---|
| Gated Sharpe | 0.12 | 1.0 |
| Deflated Sharpe | 0.202 | 0.95 |
| Profit factor | 1.19 | 1.3 |
| Net return at twice the costs | -99 % over 60 years | above 0 |
| Sharpe per half (to 2009, from 2010) | 0.22, then -0.25 | both above 0 |
| Alpha per year | 2.7 %, t 2.23, p 0.0129 | p at most 0.00084 |
| Alpha per half | 3.4 % (t 2.37), then 0.4 % (t 0.18) | second half above 0: passed, but not significant |
| Net return, max drawdown | 48.6 % in total over 60 years, -64 % | net return above 0: passed |
| Share of the five best trades | 13 % of 489 trades | at most 60 %: passed |
| World stock market | Sharpe 0.38 | soft gate, missed |
| US stock market | Sharpe 0.43 | soft gate, missed |

Failed hard gates: sharpe, profit_factor, net_return_2x_costs, deflated_sharpe, both_halves, alpha_after_market. The other five passed. Returns
are historical simulations after the costs of section 14.

| Reported only | Sharpe | to 2009 | from 2010 |
|---|---|---|---|
| only value (HML) | 0.30 | 0.44 | -0.17 |
| only profitability (RMW) | 0.17 | 0.12 | 0.33 |
| only investment (CMA) | -0.18 | -0.08 | -0.53 |
| only US | 0.15 | 0.21 | -0.22 |
| only Europe | 0.00 | 0.22 | -0.53 |
| only Japan | -0.14 | -0.09 | -0.24 |
| only Asia-Pacific | 0.21 | 0.13 | 0.37 |

### Reading
- **Costs take most of the return.** The alpha falls from 2.7 % to -5.2 % a year at twice the costs, so costs take about 8 % a year. The costs
  of the early decades are assumptions (section 14). Even so, the study also fails from 2010, when the assumed trading costs are at their lowest.
- **The new definition of a trade did not decide the result.** The gate that it eases passed, and six other gates failed.
- **No part is a candidate.** The best reported part has a Sharpe of 0.30. Picking a part now would be selection on seen data.
- The rule is not tested again or changed on this history.

### Ledger and integrity
- `study_started`: seq 11744, record hash `c3874ca6c66a132412a0d313df96bb0f1f3f9e2b7de5346e18e49c1c274273cd`.
- `study_result`: seq 11745, record hash `b660b0c0eb77b782c4de615ff45ebb7636a7f9919b2f1faa5246519e42777622`.
- Full result: `reports/study_v2_006_result.json` on the laptop, SHA-256 `ae398bd68b18d9dbbf0c599041d447ce5a40de004d39189d628182142d0740f8`.
  The file is not in this repository yet; adding it waits for the owner's approval. The numbers above were copied from its text.
- After the run: ledger chain OK (11,745 records), 0 holdout accesses, kill switch unchanged, services healthy.
