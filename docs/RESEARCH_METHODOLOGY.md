# RESEARCH_METHODOLOGY (protocol v1)

> Since 2026-12-27 the v1 search on BTC/ETH is paused. New research follows `docs/STUDY_PROTOCOL_V2.md`.

## Data and splits
Real Binance spot OHLCV only (see DATA_SOURCES.md). Splits are chronological and non-overlapping (`config/research.yaml`):
development 2018-01-01 → 2022-12-31, validation 2023-01-01 → 2024-12-31, holdout 2025-01-01 → latest.
`ResearchSplits.history_until()` truncates data at the split end, so later bars are never visible to any computation.
Indicators may warm up on earlier data.

## Workflow per strategy × symbol × timeframe
1. Registration with hypothesis fingerprint (dedup; rejected hypotheses cannot be re-tested without new evidence).
2. Grid search on development only (budget ≤ 64 configs). Every config is ledgered, including invalid ones.
3. Selection by plateau score = 0.5·median + 0.5·min Sharpe over the config and its grid neighbours. This prefers stable
   regions to isolated peaks.
4. Anchored walk-forward inside development: for 2020, 2021 and 2022, re-select on data before the year and test on the year.
5. One evaluation on validation with the selected config (out-of-sample).
6. Cost stress at 2x and 3x costs; benchmarks: cash, buy-and-hold, SMA-200, exposure-matched, volatility-matched.
7. Look-ahead check (prefix invariance on random cut points).
8. Deflated Sharpe ratio using **all** development configurations tried in the run. Trial dispersion is measured on
   annualised Sharpes and rescaled per timeframe.
9. Critic gates (`config/validation.yaml`) → REJECTED / NEEDS_REVIEW / APPROVED_FOR_PAPER → lifecycle transition.

## Execution realism (backtester)
Signals are decided at bar close and filled at next bar open (configurable delay ≥ 1). Each side pays fee + half-spread +
slippage. Orders respect lot step and min notional, a 1% bar-volume participation cap, and a rebalance threshold. There
is no leverage or shorting. Data is never filled forward. Gaps stay gaps.

## Statistics
Sharpe (24/7 annualisation), Sortino, Calmar, max drawdown, profit factor, expectancy, win rate, exposure, turnover,
cost drag, VaR/CVaR, skew and kurtosis. Sharpe 95% CI uses a circular block bootstrap (block 168/42/10 bars for
1h/4h/1d, 500 resamples, fixed seed). PSR/DSR follow Bailey & López de Prado (2012, 2014).

## Continuous research loop (protocol v1, loop config v1)
Each cycle: (1) failure analysis over every Critic verdict in the ledger (gate failure rates overall and by
timeframe, near misses, component scores) producing explicit, logged planning adjustments; (2) planning of
`candidates_per_cycle` untested grammar structures (25% uniform exploration, 75% weighted by component scores and
adjustments; each pair in a cycle differs in at least two components); queued LLM proposals go first; (3) novelty
check: weekly mean dev exposure correlation > 0.95 with an evaluated strategy = behavioural duplicate, recorded in the
ledger and not evaluated further; (4) the full protocol above with a cross-run deflated Sharpe; (5) champion–challenger;
(6) the next cycle. Structures are never re-tested (fingerprint), so the search cannot loop on the same idea.

## Holdout policy
The holdout is not used in protocol v1 library runs. In the loop, only a candidate that passed EVERY gate and beats
the champion can trigger it: one Critic access per strategy, ledgered, threshold `holdout_min_sharpe`, never used
to tune anything. The cycle report states the total number of holdout accesses. Access requires the Critic or owner actor and a stated purpose, and it is
recorded in `holdout_access_ledger`. After any access the holdout is no longer "untouched" and future reports must say so.

## Known methodological limitations (v1)
- One asset per strategy and no portfolio-level evaluation yet (Phase 3).
- The validation window (2023–2024) is a single bull regime. Out-of-sample evidence is regime-specific.
- No survivorship issue for BTC/ETH, but a broader universe will need delisting-aware data.
- Multiple-testing control: library runs count trials within one run; loop candidates count every dev trial ever
  ledgered (cross-run). Trials are treated as independent, which overstates the effective number and is conservative.
- An early loop candidate faces fewer prior trials than a later one; the strategy monitor re-checks approvals under the
  current burden.
- No intrabar modelling of stops. Stop-loss fills are not guaranteed.
- Market-regime analysis and concentration analysis per regime are not yet implemented.
