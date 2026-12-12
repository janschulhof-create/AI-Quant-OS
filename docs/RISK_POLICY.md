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

Kill switch modes: `HALT_NEW_ORDERS` (no new orders), `CANCEL_AND_HALT` (also cancel pending orders; execution side
arrives in Phase 4) and `FLATTEN` (only risk-reducing sells). Any actor may engage it. Only the owner may release it.
Every decision returns auditable reasons and the limits version.

Stop-loss orders don't guarantee a maximum loss: gaps and illiquidity can fill beyond the stop. This is why sizing
includes a cost allowance and why daily-loss and drawdown circuit breakers exist on top.
