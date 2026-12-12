# PAPER_TRADING_GUIDE

Paper trading runs validated strategies **forward** on real market data against a **simulated** venue. No exchange
credentials exist, no real order is ever sent, and live trading stays disabled (`Settings._fail_closed`; the paper
stack also refuses the live environment and any non-simulated venue). Every paper number is SIMULATED.

## 1. Flow
```
registry (PAPER_TRADING, set by the Critic after the one-time holdout confirmation, or by the owner)
  -> PaperTradingEngine.sync_enrollments: frozen spec + params + config_hash, forward_start = next bar open
  -> paper_step (hourly):  feed (closed bars) -> venue matches new bars -> fills synced -> protective stops
                           -> strategy target exposure at the latest close -> sizing -> OrderIntent
                           -> RiskEngine.evaluate -> ExecutionService -> PaperVenue
                           -> portfolio snapshot -> reconciliation -> audit event
  -> paper_reconcile (15 min): sync + independent comparison with the venue
  -> paper_audit (daily):  shortfall, drawdown, forward validation -> may SUSPEND; never promotes to live
```

## 2. Components
| Module | Role |
|---|---|
| `execution/models.py` | Symbol rules (tick, step, min qty, min notional), order/fill models, adapter errors, `ExchangeAdapter` protocol, deterministic client ids |
| `execution/paper_venue.py` | Simulated exchange with its own persistent book (orders, fills, balances, match cursor) |
| `execution/service.py` | The only component that talks to a venue: risk gate, idempotency, retries, sync, cancels, reconciliation, audit log |
| `execution/paper_engine.py` | Enrolment, forward-only stepping, sizing, protective stops, decisions |
| `execution/paper_runtime.py` | Wiring; fails closed outside paper |
| `portfolio/tracker.py` | Event-sourced book from fills: cash, positions, average cost, realised P&L, fees, per-strategy attribution, snapshots |
| `portfolio/allocator.py` | Inverse-volatility weights, capped by position, correlation-group and gross limits |
| `risk/persistence.py` | Durable kill switch (append-only events; owner-only release) |
| `market_data/live_feed.py` | `ArchiveBarFeed` (real: Binance daily archives, checksum-verified), `FrameFeed` (tests and replays) |
| `validation/forward.py` | Forward validation of the frozen configuration on post-enrolment bars only |
| `monitoring/paper_auditor.py` | Paper Performance Auditor |

## 3. Fill model (venue)
Same assumptions as research (`config/research.yaml` costs): 10 bps fee, 2 bps half-spread, 3 bps slippage.
- MARKET fills at the open of the first bar that opened at or after the order was accepted (5-minute grace for an
  order sent right after the previous close), at open × (1 ± 5 bps).
- LIMIT fills if the bar trades through the limit; STOP_MARKET (protective sell) triggers on the bar low and fills at
  min(open, stop) × (1 − 5 bps), so gaps fill below the stop.
- At most 1 % of a bar's quote volume per order per bar; the rest stays open (partial fill) until filled, cancelled
  as stale (`max_order_age_bars`, default 2) or cancelled by the strategy.
- Funds are locked at acceptance (quote for buys incl. a 1 % buffer, base for sells) and released on fill/cancel.
- Precision and minimums from `config/markets/binance_spot.yaml` (values mirror Binance filters; not re-verifiable
  from this network, see the file header).

## 4. Execution guarantees
- **Risk first.** Every intent is checked by `RiskEngine.evaluate` (limits v1, unchanged). Rejections are stored with
  reasons and never sent.
- **Idempotency.** `client_order_id = hash(account, strategy, config_hash, symbol, decision bar, purpose)`, so a
  retried or re-run step produces the same id. A known id is never sent twice; a venue duplicate is adopted.
- **Write-ahead.** The order row is committed before the venue call. After a crash, `sync` looks the order up at the
  venue; if absent it is sent only while fresh (15 min), otherwise it is EXPIRED, never sent late.
- **Retries.** Network errors and throttling are retried at most `max_submit_retries` (4) times with backoff. After a
  network error the order is looked up by client id first, because the request may have arrived.
- **Unknown outcome.** If no confirmation arrives the order is `SUBMIT_UNKNOWN` (incident); the next sync resolves it.
- **Venue down.** 3 consecutive venue failures engage the kill switch (HALT_NEW_ORDERS).
- **Reconciliation.** Cash, base balances, open orders and filled quantities are compared with the venue every step
  and every 15 minutes. Any difference is an incident and engages HALT_NEW_ORDERS until the owner releases it.

## 5. Sizing and stops
Target quantity = exposure × (weight × equity) / price, capped so that the planned loss to a 3×ATR(14) protective stop
plus round-trip costs stays within `max_risk_per_trade_pct` (0.25 %). With crypto volatility this keeps paper positions
small (a few % of equity per strategy); paper returns are therefore much smaller than unconstrained backtest returns.
A protective STOP_MARKET always covers the held quantity (re-placed when it changes).

## 6. Forward-only rule and data hygiene
- `forward_start` is the first bar that opens after enrolment. No earlier bar is matched, evaluated or reported.
  Earlier bars are only indicator warm-up for today's decision.
- Paper and forward results are never written to the research experiment ledger and never used for optimisation.
  Changing a strategy creates a new configuration that has to go through research and validation again.
- Research splits (`config/research.yaml`) are unchanged.

## 7. Data feed and its limitation
Exchange REST/WebSocket hosts are blocked by this deployment's network policy. The real feed is Binance's public
**daily** archive (S3 origin), checksum-verified, so the newest bar is about 1 day old. With the risk limits'
freshness rules (1.5 bars) this means:
- **1d** strategies can be paper traded (a day bar is fresh for 30 h);
- **1h/4h** strategies get **NO TRADE (stale data)** until a fresher source is approved (e.g. allowing
  `data-api.binance.vision` or `api.binance.com` for public market data, which needs the owner's decision).

## 8. Operations
```
uv run aiq paper feed-check       # latest real bars per symbol/timeframe and whether they are fresh enough
uv run aiq paper step             # one engine step now (the orchestrator does this hourly)
uv run aiq paper status           # cash, positions, enrolments, open orders, recent incidents
uv run aiq paper reconcile        # sync + reconciliation report
uv run aiq paper audit            # Performance Auditor report (may suspend)
uv run aiq kill-switch show | engage --mode FLATTEN --reason "..." | release --i-am-the-owner --reason "..."
uv run python scripts/paper_parity_replay.py BTCUSDT 1d   # engineering check on development-split data
```
Kill switch modes act on the paper venue: HALT_NEW_ORDERS (no new orders), CANCEL_AND_HALT (cancel everything incl.
stops), FLATTEN (cancel buys, sell positions).

## 9. What is not here
- No real exchange adapter (CCXT/testnet) and no credentials. Adding one is an owner decision.
- No live trading. Promotion beyond PAPER_TRADING is owner-only (Phase 7).
- So far no strategy has reached PAPER_TRADING (all research ends NO TRADE), so the engine currently idles with
  NO TRADE, which is a valid output.
