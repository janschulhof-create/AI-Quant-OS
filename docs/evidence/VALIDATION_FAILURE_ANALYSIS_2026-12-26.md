# Why no strategy passes validation, 2026-12-26

Read-only analysis of the owner's deployment (`67c9005`, PostgreSQL ledger of 10,935 records, intact) plus recomputation
on the same Binance data in a separate container. Nothing was changed; holdout accesses: 0.

## Results
- 265 verdicts from 2026-12-14 to 2026-12-26 (207 grammar, 58 AI): all REJECTED.
- Failed gates (one strategy can fail several): deflated Sharpe 265, trade concentration 161, Sharpe 144, profit factor
  115, net return at 2x costs 91, parameter stability 74, net return 61, walk-forward 49, look-ahead 0.
- Best deflated Sharpe 0.477 (gate 0.95). 20 strategies failed only that hard gate; one of them passed the soft gates.
- 16 of 265 had a higher Sharpe than buy and hold (BTC about 2.0, ETH about 1.2).

## Causes
1. **Reused validation period.** Annual Sharpe needed to pass on two years of daily data:

   | Trials counted | Needed Sharpe |
   |---|---|
   | one hypothesis | 1.15 |
   | 10 preregistered | 2.3 |
   | 176 development trials (2026-12-15) | 3.0 |
   | 2,747 development trials and 265 validation looks (2026-12-26) | 3.85 |

   The values assume skew 0.4 and kurtosis 9, typical of the recorded strategies.
2. **Weak ideas.** For 8 leading strategies, the largest t-value of the return left after removing BTC was 2.71. The best of 265
   strategies without any edge reaches about 2.8 on average.
3. **Costs** on 1h bars (median about 200 trades in two years; median Sharpe BTC 0.41, ETH -0.52).
4. **Few trades** on 1d bars (median about 10): five trades then necessarily carry most of the profit.

## Is the pipeline at fault?
- 8 leading strategies recomputed outside the laptop: Sharpe identical to three decimals; two recorded deflated Sharpes
  reproduced to within 0.001.
- Positive control with planted future information: rejected by the look-ahead check; at Sharpe 4.3 it passed the
  deflated Sharpe and performance gates. Parameter stability was not exercised by this control.
- 199 verdicts predate the fixes of PR #29 and 66 follow them; both groups fail alike.
- One measurement flaw, no verdict affected: profit factor and trade concentration use closed trades only, so a strategy
  that never fully exits gets a profit factor of 0 (as buy and hold would). Not changed in v1; v2 measures it differently.

## Decision
Owner, 2026-12-27 (decision card): change the research. See `docs/STUDY_PROTOCOL_V2.md`.
