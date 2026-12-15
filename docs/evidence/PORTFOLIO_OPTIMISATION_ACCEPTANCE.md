# Portfolio optimisation — acceptance evidence

Owner instruction 2026-12-14 07:57 UTC, item 9.4; specification §6.10 (portfolio management) and §26 (staged capital
allocation). Branch `claude/portfolio-optimisation`. All results are from software tests on **SYNTHETIC** data; no
strategy is in paper trading yet, so there is no real allocation.

## Before this change
Inverse-volatility weights per strategy, then per-symbol, correlation-group caps. Correlation between BTC and ETH was
only handled by the group cap; challengers got the same allocation as champions.

## Design (`src/aiq/portfolio/optimizer.py`, `config/portfolio.yaml` v1, `config/paper.yaml` v3)
- Risk model: daily returns of each traded symbol (closed bars only, last partial day dropped, gaps not bridged),
  180-day lookback, sample covariance shrunk 20 % towards its diagonal. This is the risk of the allocation at FULL
  exposure (strategies are long-only spot, exposure 0..1). It is not a forecast of strategy returns and is an upper
  bound on portfolio risk only while the assets are non-negatively correlated.
- Equal risk contribution (cyclical coordinate descent on the convex risk-budgeting objective; the result is
  verified: risk shares within 1e-4 of the budgets, otherwise fallback). Budgets per strategy, summed per symbol;
  weights scaled to the aggregate exposure limit and split within a symbol by budget.
- **Staged capital (§26):** a strategy that is not the champion of its slot (a challenger in an undecided contest,
  or one promoted whose contest is not opened yet) has risk budget `challenger_stage_fraction` (0.25) and is also
  bounded absolutely by 0.25 × the weight it would get unstaged. After winning its contest it gets the full budget.
- Hard caps from `config/risk/limits.v1.yaml` (per symbol 50 %, correlation group 75 %, aggregate 100 %) are applied
  last and only scale down. Unchanged limits; the risk engine still checks every order.
- Fallbacks (reported in `paper_step` → `allocation.fallback_reason`): fewer than 60 common days, a covariance that is
  not finite / positive definite, or no convergence → inverse volatility, stage still applied. Unreadable policy →
  inverse volatility, known challengers staged. Unreadable contest state → every strategy at 0.25 (fail safe).
- Every paper step reports the allocation: method, budgets, staged ids, correlation, symbol volatility, symbol risk
  shares at full exposure, portfolio volatility, gross exposure after caps.

## Behaviour change
A single strategy still gets 50 % (per-symbol cap). With BTC and ETH both strategies are bound by the 75 % group cap,
as before. New: the split follows risk contributions on the correlated covariance, and challengers are staged.

## Limitations
- 1h frames hold about 83 days, so the 180-day window is reached only with 4h/1d data (the frame covering the most
  days per symbol is used).
- The allocation does not use strategy-level return history (too short and dependent on exposure); within a symbol
  strategies share by budget only.
- Live capital stays 0; staged capital applies to paper allocation only.

## Independent adversarial review
A quant-critic review found 0 critical, 2 high, 2 medium and 3 low findings. All are fixed:

| Finding | Fix | Test |
|---|---|---|
| H1 stage relative only: a lone challenger got full capital | absolute bound 0.25 × unstaged weight | `test_stage_is_absolute_even_for_a_lone_or_only_usable_challenger` |
| H2 unreadable policy gave challengers full capital | known challengers staged in that fallback | `test_paper_step_reports_the_allocation_and_falls_back_safely` |
| M3 promoted challenger unstaged before its contest exists | every non-champion of a slot with a champion is staged | `test_non_champions_trade_with_staged_capital` |
| M4 zero-vol strategy allocated by ERC | same `v > 0` filter on both paths | `test_zero_volatility_strategy_gets_nothing_on_both_paths` |
| L5 "conservative" wording | reworded, report fields renamed `..._at_full_exposure` | — |
| L6 partial last day, gaps | last day dropped, gaps not bridged | — |
| L7 overlap > lookback | policy validator | `test_policy_rejects_overlap_longer_than_lookback` |

Verified by the reviewer: solver update is the exact coordinate minimiser, caps can never be exceeded on any path,
no look-ahead (frames come from closed bars only), deterministic output.
