# AI Quant OS daily report 2026-12-12

> Evidence copy: generated at 22:32 UTC from the development container's real PostgreSQL state by `aiq report daily --label 2026-12-12`, i.e. while the day was still in progress (scheduled reports cover closed periods only).

Period 2026-12-12T00:00:00+00:00 to 2026-12-13T00:00:00+00:00 (UTC, end exclusive). Generated 2026-12-12T22:32:44.188472+00:00.
Figures come from the platform's persistent state; paper figures are from the SIMULATED venue.

## Recommended actions
- NO TRADE remains the correct output: no strategy passed validation in this period. Continue research; no capital action.
- Connectors unhealthy: semantic_scholar (check network allow-list / rate limits).
- Market data is stale ({'BTCUSDT': 12, 'ETHUSDT': 12} days): check the data_refresh task.

## Realised performance (paper, simulated)
- no paper book yet

## Costs
- LLM: 0.0000 USD
- Infrastructure: not metered by the platform (container/host costs are outside its view)

## Risk
- Live trading: disabled (no live authorisation; paper/research only)
- Holdout accesses: 0

## Research
- Lifecycle transitions: {'DISCOVERED': 121, 'SPECIFIED': 121, 'IMPLEMENTED': 121, 'BACKTESTED': 121, 'REJECTED': 121}
- Experiments ledgered: {'critic_verdict': 121, 'grid_wf2021': 1212, 'ml_walk_forward': 40, 'novelty_reject': 7, 'oos_validation': 161, 'grid_wf2022': 1212, 'ml_cv': 184, 'ml_hmm_bic': 8, 'grid_dev': 1212, 'grid_wf2020': 1212, 'ml_promotion_decision': 40} (validation looks: 161)
- Research cycles: {'FINALIZED': 14, 'RUNNING': 1}; AI runs: {'PAUSED': 1}
- Successful (validated / paper): 0
- Failed / rejected / suspended: 121
  - ma_trend:BTCUSDT:1h -> REJECTED: failed hard gates: deflated_sharpe
  - ma_trend:BTCUSDT:4h -> REJECTED: failed hard gates: deflated_sharpe, trade_concentration
  - ma_trend:BTCUSDT:1d -> REJECTED: failed hard gates: deflated_sharpe, trade_concentration
  - ma_trend:ETHUSDT:1h -> REJECTED: failed hard gates: deflated_sharpe
  - ma_trend:ETHUSDT:4h -> REJECTED: failed hard gates: oos_sharpe, deflated_sharpe, trade_concentration
  - ma_trend:ETHUSDT:1d -> REJECTED: failed hard gates: oos_sharpe, deflated_sharpe
  - donchian_breakout:BTCUSDT:1h -> REJECTED: failed hard gates: deflated_sharpe, param_stability, walk_forward
  - donchian_breakout:BTCUSDT:4h -> REJECTED: failed hard gates: deflated_sharpe, trade_concentration
  - donchian_breakout:BTCUSDT:1d -> REJECTED: failed hard gates: deflated_sharpe, trade_concentration
  - donchian_breakout:ETHUSDT:1h -> REJECTED: failed hard gates: oos_sharpe, oos_profit_factor, deflated_sharpe
  - donchian_breakout:ETHUSDT:4h -> REJECTED: failed hard gates: oos_sharpe, deflated_sharpe, trade_concentration
  - donchian_breakout:ETHUSDT:1d -> REJECTED: failed hard gates: oos_sharpe, deflated_sharpe, trade_concentration
  - ts_momentum:BTCUSDT:1h -> REJECTED: failed hard gates: oos_sharpe, oos_profit_factor, net_return_2x_costs, deflated_sharpe, param_stability, walk_forward
  - ts_momentum:BTCUSDT:4h -> REJECTED: failed hard gates: deflated_sharpe, trade_concentration
  - ts_momentum:BTCUSDT:1d -> REJECTED: failed hard gates: deflated_sharpe, trade_concentration
  - ts_momentum:ETHUSDT:1h -> REJECTED: failed hard gates: oos_sharpe, oos_profit_factor, net_return_2x_costs, deflated_sharpe
  - ts_momentum:ETHUSDT:4h -> REJECTED: failed hard gates: oos_sharpe, oos_profit_factor, deflated_sharpe, trade_concentration
  - ts_momentum:ETHUSDT:1d -> REJECTED: failed hard gates: deflated_sharpe, trade_concentration
  - rsi_mean_reversion:BTCUSDT:1h -> REJECTED: failed hard gates: oos_sharpe, oos_profit_factor, deflated_sharpe, param_stability, trade_concentration, walk_forward
  - rsi_mean_reversion:BTCUSDT:4h -> REJECTED: failed hard gates: deflated_sharpe, param_stability, walk_forward
  - rsi_mean_reversion:BTCUSDT:1d -> REJECTED: failed hard gates: oos_sharpe, deflated_sharpe, trade_concentration
  - rsi_mean_reversion:ETHUSDT:1h -> REJECTED: failed hard gates: oos_sharpe, oos_profit_factor, deflated_sharpe, param_stability, trade_concentration
  - rsi_mean_reversion:ETHUSDT:4h -> REJECTED: failed hard gates: deflated_sharpe, param_stability, trade_concentration
  - rsi_mean_reversion:ETHUSDT:1d -> REJECTED: failed hard gates: oos_sharpe, oos_profit_factor, oos_net_return, net_return_2x_costs, deflated_sharpe, trade_concentration
  - bollinger_mean_reversion:BTCUSDT:1h -> REJECTED: failed hard gates: oos_sharpe, oos_profit_factor, oos_net_return, net_return_2x_costs, deflated_sharpe, param_stability, walk_forward
  - ... and 96 more (see JSON)

## Operations
- Tasks by status: {'PENDING': 6, 'SUCCEEDED': 134}
- LLM availability changes: 1
  - 2026-12-12 19:46:03.881907+00:00: PAUSED_DISABLED (kill switch AIQ_LLM_ENABLED=false or no API credential)
- Unhealthy connectors: ['semantic_scholar']
- Market data age (days): {'BTCUSDT': 12, 'ETHUSDT': 12}
