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
- **Strict causality (since config v2).** An order fills only on a bar that OPENED AT OR AFTER the order's acceptance
  time. There is no grace period: an order accepted one second after a bar opened waits for the next bar. A fill can
  never be earlier than its acceptance (asserted in the venue, tested, and checked in the real-data replays).
- MARKET fills at the open of that bar × (1 ± 5 bps). Because the engine decides after a bar closed and the data
  became available, a paper fill comes one bar later than in the idealised research backtester (which fills at the
  open right after the signal bar). This difference is intentional: the backtester is an idealised historical
  assumption, paper trading is prospective execution.
- LIMIT fills if the bar trades through the limit; STOP_MARKET (protective sell) triggers on the bar low and fills at
  min(open, stop) × (1 − 5 bps), so gaps fill below the stop.
- At most 1 % of a bar's quote volume per order per bar; the rest stays open (partial fill) until filled, cancelled
  as stale (`max_order_age_bars`, default 2) or cancelled by the strategy.
- Funds are locked at acceptance (quote for buys incl. a 1 % buffer, base for sells) and released on fill/cancel.
- Precision and minimums from `config/markets/binance_spot.yaml` (values mirror Binance filters; not re-verifiable
  from this network, see the file header).

## 4. Execution guarantees
- **Risk first, atomically.** Under a per-account database lock (`named_locks`, `SELECT … FOR UPDATE` on PostgreSQL)
  the service recomputes the portfolio, adds every outstanding order as a reservation (cash, position, aggregate and
  correlated exposure, planned risk), checks the current strategy authorisation, refreshes the durable kill switch and
  runs the risk engine, then records the order. Two workers can never spend the same headroom.
- **Risk-increasing vs risk-reducing.** Buys go through `RiskEngine.evaluate` (limits v1, unchanged). Sells of held
  quantity (exits, protective stops, flatten) go through `RiskEngine.evaluate_reducing`: they are not blocked by stale
  data, breakers, HALT_NEW_ORDERS or FLATTEN; under CANCEL_AND_HALT only protective stops pass. They must have a
  positive quantity, an existing position, and can never exceed the free holding (no increase, no reversal).
  Owner policy 2026-12-13.
- **Aggregate planned risk.** Planned loss of all positions to their stops (unprotected quantity at full value) plus
  all working buys plus the new order may not exceed the daily loss limit (derived from limits v1, no new value).
- **Decision identity vs authorisation.** A decision has a deterministic `decision_key` (strategy, config hash,
  symbol, decision bar, side). Each transmission attempt is a numbered generation with its own client order id and its
  own fresh authorisation. A decision that is working or finished is never sent again.
- **No blind retransmission.** The order row is committed before the venue call. After a crash, `sync` looks it up
  at the venue: present → adopted; absent → `NOT_SENT` (after `pending_recovery_seconds`, 120 s). A NOT_SENT order is
  never sent; only a fresh decision (new generation, new kill-switch / authorisation / portfolio / freshness / risk
  check) can try again. Transmission re-reads the kill switch immediately before the venue call.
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
**Protection.** Every buy carries `attached_stop_price`. The venue adds each entry fill to a child STOP_MARKET at
the fill time and checks it against the rest of the same bar, so a position is protected from its first unit, across
partial fills, catch-up bars and process crashes (the child exists at the venue before the engine even syncs).
Every step, `ensure_protection` checks that each held unit not already being sold is covered:
1. shortfall → top-up stop (also under HALT_NEW_ORDERS and with stale data, because stops are risk-reducing);
2. stop cannot be placed → incident `protection_failed` → market exit of the unprotected quantity;
3. exit cannot be sent either → incident `unprotected_position` → kill switch HALT_NEW_ORDERS; retried every step.
**Exit hand-over (OCO).** A strategy sell or FLATTEN exit is placed as an OCO exit linked to the protective stop
(`oco_with`). It locks no extra units: it shares the stop's units, the stop keeps its full size until the exit
actually FILLS, and each exit fill shrinks the stop by exactly the filled quantity. If the stop fills first, the
linked exits are trimmed to what is still held. The venue rejects an OCO exit larger than the stop's unclaimed
quantity; cancelling the stop cancels its linked exits; the stop cannot be amended below its linked exits. The
position is therefore protected until the replacement exit is confirmed filled (simultaneous trigger, partial fill,
rejection, crash and restart are covered by `tests/integration/test_oco_protection.py`). Units not covered by a
stop get a plain market exit. A protective stop is not a guaranteed maximum loss: gaps fill beyond the stop.

**Emergency actions** (owner policy 2026-12-13) run every step and need no new bar or signal. Every suspension
(HALT_NEW_ORDERS, CANCEL_AND_HALT, FLATTEN) cancels risk-increasing working buys, including recorded-but-unsent
ones (marked NOT_SENT), and KEEPS protective stops; protection is topped up under every mode. FLATTEN also sends OCO
exits for every position. Removing protective stops (exceptional cancel-all) needs an owner-signed
`kill_switch.cancel_all_protective` token (`PaperEngine.cancel_all_including_protective`) and logs a
`protective_orders_cancelled` incident stating that the positions are then unprotected.

## 6. Forward-only rule and data hygiene
- `forward_start` is the first bar that opens after enrolment. No earlier bar is matched, evaluated or reported.
  Earlier bars are only indicator warm-up for today's decision.
- Paper and forward results are never written to the research experiment ledger and never used for optimisation
  (`test_research_code_never_reads_paper_or_forward_results`).
  Changing a strategy creates a new configuration that has to go through research and validation again.
- The frozen configuration can't be modified: an ORM guard and a database trigger (SQLite and PostgreSQL) reject any
  update of config hash, spec, params, symbol, timeframe, version or forward start. Every step recomputes the config
  hash; a mismatch suspends the enrolment with an incident. Every risk-increasing order re-checks enrolment ACTIVE,
  registry state PAPER_TRADING and the config hash at submission time.
- Reinstatement: a SUSPENDED strategy returns to paper trading only with an owner-signed token (`aiq reinstate`). The
  engine closes the old position first (a remainder too small to sell is carried over), then opens a new forward period (`paper_reinstatements`) and a new prospective
  registration from zero with a smaller alpha. All forward measurements use the latest period only.
- The auditor reports `paper_execution` (from the paper fill ledger and snapshots) and
  `theoretical_forward_backtest` (idealised backtest of the frozen config on the same forward bars) separately.
  Missing bars in the forward window are reported (`data.missing_bars`, `gaps`, `delay_seconds`); a window with
  missing bars can't PASS (`DATA_INCOMPLETE`).
- Order timestamps: market event (bar close), data availability, decision, submission, venue acceptance; fills carry
  the simulated fill time.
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
uv run aiq reinstate <strategy_id> --token-file owner_token.json --reason "..."   # prints the scope to sign without a token
uv run aiq kill-switch show | engage --mode FLATTEN --reason "..." | release --token-file owner_token.json --reason "..."
uv run python scripts/paper_parity_replay.py BTCUSDT 1d   # engineering check on development-split data
```
Kill switch modes act on the paper venue: HALT_NEW_ORDERS (no new risk-increasing orders), CANCEL_AND_HALT (also
cancel pending risk-increasing orders; protective stops stay), FLATTEN (cancel buys, OCO exits for every position).
Schema upgrades and backups: `aiq db current|backup|upgrade`, docs/BACKUP_AND_RECOVERY.md.

## 9. What is not here
- No real exchange adapter (CCXT/testnet) and no credentials. Adding one is an owner decision.
- No live trading. Promotion beyond PAPER_TRADING is owner-only (Phase 7).
- So far no strategy has reached PAPER_TRADING (all research ends NO TRADE), so the engine currently idles with
  NO TRADE, which is a valid output.
