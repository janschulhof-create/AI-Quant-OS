# Paper trading evidence (Phase 4)

_All results here are SIMULATED fills on REAL market data. Nothing was traded with real money._

## 1. Real data feed (Binance public daily archives)
`docs/evidence/paper/feed_check_real.json`, run 2026-12-12 20:31 UTC (`uv run aiq paper feed-check`):

| Market | Last bar (open, UTC) | Age at check | Fresh enough for the risk limit? |
|---|---|---|---|
| BTCUSDT / ETHUSDT 1d | 2026-12-11 00:00 | 20.5 h | yes (limit 30 h) |
| BTCUSDT / ETHUSDT 4h | 2026-12-11 20:00 | 20.5 h | no (limit 5 h) → NO TRADE |
| BTCUSDT / ETHUSDT 1h | 2026-12-11 23:00 | 20.5 h | no (limit 1.5 h) → NO TRADE |

Daily archives were listed and downloaded from the S3 origin and every file matched Binance's published SHA-256.
Exchange API hosts (`api.binance.com`, `data-api.binance.vision`, `testnet.binance.vision`) were refused by the
network policy (HTTP 403 from the proxy), so no fresher source exists in this deployment.

## 2. Real paper step
`docs/evidence/paper/paper_step_real.json` (`uv run aiq paper step`, 2026-12-12 20:31 UTC, fresh database):
no strategy is in PAPER_TRADING (every research run so far ended NO TRADE), so nothing was enrolled, no order was
created, equity stayed at 100,000 USDT and reconciliation with the venue was OK. This is the expected NO TRADE.

## 3. Engine vs backtester parity replay (real development-split data)
`docs/evidence/paper/parity_replay_BTCUSDT_1d.json`, script `scripts/paper_parity_replay.py`.
- Engineering probe strategy `price_above_ma(50)`, **not validated**, enrolled only inside a temporary scratch
  database. Data: BTCUSDT 1d, 2021-01-01 → 2022-12-31 (development split; dataset id in the JSON).
- 729 engine steps, one per closed bar, through the full stack (feed → venue → service → risk → tracker).

| Check | Result |
|---|---|
| Reconciliation OK | 729 / 729 steps |
| Fills | 27 (26 market, 1 protective stop) vs 40 backtester fills |
| Market fill price vs the next-open model | max error 0.0 bps |
| In-position agreement per bar | 95.5 % (99.7 % before the strict-causality fix) |
| Incidents / kill switch events | none |
| Average gross exposure | paper 0.64 % of equity vs backtester 40.9 % |

Re-run 2026-12-12 after the Phase 4 hardening (`docs/evidence/PHASE4_EXECUTION_AUDIT.md`). Since fills are strictly
causal (no grace period), a paper fill comes one bar after the idealised backtester's fill; short signal flips that
the backtester trades within one bar are therefore partly skipped (fewer fills). The exposure gap is by design: the
risk engine caps planned loss to a 3×ATR stop at 0.25 % of equity per trade. Other disagreement: protective
stop-outs, which the backtester does not model.

## 3b. Multi-strategy replay (real development-split data, ENGINEERING SIMULATION)
`docs/evidence/paper/multi_strategy_replay.json`, script `scripts/paper_multi_replay.py`: three probe strategies
(BTCUSDT 1d, ETHUSDT 1d, BTCUSDT 4h) in 2022, 2,183 steps with a scripted restart and FLATTEN. Reconciliation OK in
every step, 0 unprotected positions, 0 fills before acceptance, 0 duplicates, 0 incidents. Details and per-strategy
paper vs theoretical results: `docs/evidence/PHASE4_EXECUTION_AUDIT.md`.

## 4. Status by category
| Item | Status |
|---|---|
| Venue, execution service, reconciliation, kill switch, tracker, allocator, auditor, forward validation | Implemented, tested with synthetic data; hardened after the independent review (45 more tests, 10 of them on PostgreSQL) |
| Feed from real daily archives | Real-world verified (checksums, freshness) |
| Full engine on real data | Verified by the development-split parity and multi-strategy replays (engineering simulations) |
| Forward paper results of a validated strategy | Not available: no strategy has reached PAPER_TRADING |
| 1h/4h paper trading | Blocked by data latency (NO TRADE) until a fresher source is approved |
| Real exchange adapter, live trading | Not implemented / disabled |
