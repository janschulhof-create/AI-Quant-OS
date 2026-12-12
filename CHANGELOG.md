# Changelog

## 0.1.0 — 2026-12-12 (Phases 0–1)
- Phase 0: environment/connector discovery, reference project review, specification, architecture + ADRs, plans, policies.
- Market data: Binance public archive downloader with SHA-256 verification, ms/µs timestamp normalisation, quality
  validation, off-grid bar quarantine, content-addressed Parquet datasets, DuckDB query helper.
- Strategies: standard interface; MA trend, Donchian breakout, TS momentum, RSI and Bollinger mean reversion,
  volatility breakout, regime filter; benchmarks cash, buy-and-hold, SMA-200, constant/vol-matched exposure.
- Deterministic backtester and metrics (block-bootstrap Sharpe CI, PSR, DSR).
- Plateau grid optimiser, anchored walk-forward, look-ahead detector, Critic gates and verdicts.
- Registry with lifecycle state machine, hash-chained experiment ledger, holdout ledger, live authorization; PostgreSQL triggers.
- Deterministic Risk Engine with versioned limits and kill switch.
- First full research run: 42 jobs, all REJECTED → NO TRADE.
- Fixed during the session: DSR trial variance had pooled per-period Sharpes across timeframes. It now uses annualised
  dispersion rescaled per timeframe. The run made before the fix is superseded and not reported.
