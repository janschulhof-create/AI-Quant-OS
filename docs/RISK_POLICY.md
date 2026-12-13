# RISK_POLICY

Limits live in versioned files `config/risk/limits.v<N>.yaml`. They are enforced by `aiq.risk.engine.RiskEngine`, which
is deterministic code with no LLM involvement. Values in v1 are **illustrative simulation defaults** and must be reviewed
before any real-money deployment.

| Limit | v1 | Enforcement |
|---|---|---|
| Max planned risk per trade | 0.25% equity | (entry − stop)·qty + round-trip fee/slippage allowance; buys without a stop are rejected |
| Max daily loss | 1% | New risk-increasing orders blocked for the UTC day |
| Drawdown suspension | 10% from peak | New risk-increasing orders blocked |
| Leverage / shorting | disabled | Buys limited by cash; sells limited by holdings |
| Max position | 50% equity per symbol | |
| Max aggregate exposure | 100% | |
| Max correlated exposure | 75% (BTC+ETH group) | |
| Data freshness | 1.5 bars | Stale or missing data → reject (fail closed) |
| Duplicate client order id | rejected | |
| Live environment | rejected unless live enabled | Plus owner authorization per strategy version in the registry |

Kill switch modes (owner policy 2026-12-13): `HALT_NEW_ORDERS` (no new risk-increasing orders; protective orders
stay), `CANCEL_AND_HALT` (also cancel pending risk-increasing orders; protective stops stay) and `FLATTEN` (open buys
are cancelled, positions are sold through OCO exits that keep the stop until they fill). An exceptional cancel-all
that removes protective stops needs an owner-signed `kill_switch.cancel_all_protective` token and is logged with its
consequence (unprotected positions). Any actor may engage the switch. Only the owner may release it, with an
owner-signed `kill_switch.release` token (docs/SECURITY.md). In paper trading the switch is durable (`kill_switch_events`, append-only)
and is engaged automatically on a reconciliation mismatch or after repeated venue failures.
Risk-reducing orders (sells of at most the free holding: exits, protective stops, flatten) are evaluated by
`RiskEngine.evaluate_reducing` (since Phase 4 hardening, 2026-12-12). They cannot add exposure, so stale data, the
daily-loss and drawdown breakers, `HALT_NEW_ORDERS` and `FLATTEN` don't block them; under `CANCEL_AND_HALT` only
protective stops pass. A reducing order needs a positive quantity and an existing position and may never exceed the
free holding, so it cannot increase exposure or reverse the position (tested in `test_oco_protection.py`).

Derived constraint (no new limit value; kept at 1 % by owner decision 2026-12-13): the planned loss of all open positions to their stops
(unprotected quantity counted at full value) plus all working buys plus the new order may not exceed
`max_daily_loss_pct` of equity, so a day on which every stop is hit can't breach the daily loss limit by construction.
Outstanding orders are reserved atomically (cash, exposure, planned risk) under a database lock.

Protection policy in paper trading: every held unit is covered by a protective stop; if a stop can't be placed the
position is exited at market; if that fails too, an incident is raised and `HALT_NEW_ORDERS` is engaged.
Every decision returns auditable reasons and the limits version.

Stop-loss orders don't guarantee a maximum loss: gaps and illiquidity can fill beyond the stop. This is why sizing
includes a cost allowance and why daily-loss and drawdown circuit breakers exist on top.
