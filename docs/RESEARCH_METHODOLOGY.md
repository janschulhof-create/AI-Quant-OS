# RESEARCH_METHODOLOGY (protocol v1)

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

## Holdout policy
The holdout is not used in protocol v1 runs. Access requires the Critic or owner actor and a stated purpose, and it is
recorded in `holdout_access_ledger`. After any access the holdout is no longer "untouched" and future reports must say so.

## Known methodological limitations (v1)
- One asset per strategy and no portfolio-level evaluation yet (Phase 3).
- The validation window (2023–2024) is a single bull regime. Out-of-sample evidence is regime-specific.
- No survivorship issue for BTC/ETH, but a broader universe will need delisting-aware data.
- Multiple-testing control covers only trials within one run. A cross-run trial counter is planned with the ledger query.
- No intrabar modelling of stops. Stop-loss fills are not guaranteed.
- Market-regime analysis and concentration analysis per regime are not yet implemented.
