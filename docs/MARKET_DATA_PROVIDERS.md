# Market-data providers: evaluation, configuration and integrity gate

Status: 2026-12-13. Scope: BTCUSDT and ETHUSDT spot, 1h, 4h and 1d (`config/research.yaml` universe).
Only **public** market data is used. No exchange account, API key or trading credential is needed or accepted.

## Evaluation

| Provider | Access | Latency | Integrity | Role | Status |
|---|---|---|---|---|---|
| Binance public REST (`data-api.binance.vision/api/v3/klines`) | public, no key; market data only | seconds to minutes | same exchange and symbols as research data | **primary** | implemented and mock-tested. Real connectivity is checked by the informational CI job `market-data`. Blocked in this development container (proxy 403). |
| Binance public daily archives (S3 origin of `data.binance.vision`) | public, no key | about 1 day (daily files) | SHA-256 per file | **fallback** | implemented and **verified for real** (see below) |
| Coinbase Exchange public candles (`api.exchange.coinbase.com`, BTC-USD/ETH-USD) | public, no key | minutes | independent venue | **reference cross-check only** (never a trading source) | implemented and mock-tested. Blocked in this container. Real check in the CI job. |
| `api.binance.com` | public, but geo-restricted in some jurisdictions (HTTP 451) | seconds | same as REST above | not used (`data-api.binance.vision` serves the same public klines) | n/a |
| CCXT, paid vendors (Kaiko, CoinAPI…) | library or paid | — | — | not adopted: a paid service needs owner approval; CCXT adds a large dependency for two symbols | rejected for now |

Why Binance is primary: the research, validation and backtests all use Binance spot data. Trading on another venue's
prices would create a basis between research and execution. Coinbase USD prices differ from USDT prices by the
USDT/USD basis (normally well below 0.5 %), so the reference check tolerates up to 2 %.

## Configuration (`config/markets/data_feeds.yaml`)

- Providers are tried in order. A provider that is unreachable (outage) is skipped and put on a 300 s cool-down. A provider whose bars fail the integrity gate is skipped for that request.
- Each paper report records which provider served each symbol/timeframe (`data_provider`) and every provider error (`feed_unavailable` events).
- On a VPS, allow outbound HTTPS to `data-api.binance.vision`, `api.exchange.coinbase.com` and `s3-ap-northeast-1.amazonaws.com`.

## Integrity and freshness gate

A decision is made only on data that passes every check below (`aiq.market_data.integrity`):

| Check | Failure handling |
|---|---|
| Incomplete dataset (fewer than `min_bars` closed bars) | provider rejected |
| Duplicate records | provider rejected |
| Timestamps not UTC, off the timeframe grid, not increasing, or a bar not yet closed | provider rejected |
| Missing bars within the last `gap_window` bars | provider rejected |
| Non-positive or non-finite prices, OHLC violations, negative volume | provider rejected |
| Close-to-close move above `max_bar_return` (35 %) | provider rejected (inconsistent price) |
| Last close deviates from the Coinbase reference by more than 2 % | provider rejected |
| Provider outage (HTTP or network error) | provider skipped plus cool-down; a reference outage is recorded but does not block |
| Staleness: last bar older than `max_data_age_seconds` (risk limits: 1h 5400 s, 4h 18000 s, 1d 108000 s) | NO TRADE for new exposure (existing positions keep their protective stops) |

If no provider passes, the symbol/timeframe gets **NO TRADE** with the reason in the paper report. Nothing is
interpolated, repaired or fabricated.

## Verified results

- **Archive fallback (real run, development container, 2026-12-13 11:41 UTC)**, from `aiq market-data-check --provider binance_public_archive_daily`, evidence in `docs/evidence/market_data/archive_check_20261213.json`:
  - all 6 series are available and pass integrity;
  - the last bars are 1h 2026-12-12 23:00 and 1d 2026-12-12;
  - age is 42,087 s;
  - **1d is fresh, 1h and 4h are stale**. Through the archive, 1h/4h strategies correctly produce NO TRADE.
- **Primary REST and Coinbase reference: externally verified.**
  - CI run 49105526385 (GitHub-hosted runner, commit c6c9131, 2026-12-13 11:45 UTC) ran `aiq market-data-check --provider binance_public_rest --require-fresh`.
  - **All 6 series fresh, integrity OK, tradable.** Last 1h bar 10:00 UTC (age 2,751 s), 4h 04:00, 1d 2026-12-12.
  - The Coinbase reference deviated by at most about 0.06 % (BTC 1h: 47,690.01 vs 47,664.32 USD).
  - Evidence: `docs/evidence/market_data/ci_binance_rest_check_run49105526385.json`.
  - Mocked-HTTP tests: `tests/unit/test_market_data_integrity.py`.
  - The VPS must allow these hosts (section Configuration). Until it does, the archive fallback keeps 1h/4h at NO TRADE.

Operators run `aiq market-data-check [--provider NAME] [--require-fresh]` (JSON; exit 1 if the first provider is not
fresh and valid).
