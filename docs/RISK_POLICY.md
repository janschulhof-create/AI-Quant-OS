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

Kill switch modes: `HALT_NEW_ORDERS` (no new orders), `CANCEL_AND_HALT` (also cancel pending orders, including
protective stops) and `FLATTEN` (only risk-reducing sells; open buys are cancelled, positions are sold). Any actor may
engage it. Only the owner may release it. In paper trading the switch is durable (`kill_switch_events`, append-only)
and is engaged automatically on a reconciliation mismatch or after repeated venue failures.
Note: under `HALT_NEW_ORDERS` the existing protective stops stay at the venue, but a stop can't be re-placed (the
risk engine blocks all new orders in that mode). Use `FLATTEN` to reduce risk actively.
Every decision returns auditable reasons and the limits version.

Stop-loss orders don't guarantee a maximum loss: gaps and illiquidity can fill beyond the stop. This is why sizing
includes a cost allowance and why daily-loss and drawdown circuit breakers exist on top.
