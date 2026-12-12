# BACKTEST_REPORT

Generated from `reports/research_run_20261212T171019Z.json` by `scripts/render_backtest_report.py`. Numbers are copied from the run output, never edited by hand.

- Run: 2026-12-12T17:10:19.979037+00:00 → 2026-12-12T17:10:44.310176+00:00 (UTC)
- Research protocol v1, Critic gates v1
- Jobs (strategy × symbol × timeframe): 42; development-grid configurations tried: 480
- Experiment ledger verified: True (2004 hash-chained records)
- Holdout (2025-01-01 →) accessed: False
- **System output: NO TRADE**

Data: Binance spot public archive (BTCUSDT, ETHUSDT), checksums verified. Development 2018–2022 (grid search + anchored walk-forward 2020/2021/2022), validation 2023–2024 (single out-of-sample evaluation). Costs per side: 10 bps fee + 2 bps half-spread + 3 bps slippage; fills at next bar open; 1% volume participation cap.

Important context: 2023–2024 was a strong bull market (buy-and-hold BTC ≈ +460%, Sharpe ≈ 2.0). Every strategy is compared with buy-and-hold, exposure-matched and volatility-matched benchmarks.

| Strategy | Verdict | Params | OOS Sharpe [95% CI] | OOS net | Max DD | PF | Trades | Expo | 2x cost net | DSR | WF Sharpe | Stability | B&H Sharpe | Failed hard gates |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| ma_trend:BTCUSDT:1h | REJECTED | `{"fast": 10, "slow": 200}` | 1.32 [-0.26, 2.60] | 126.1% | -34.2% | 1.57 | 98 | 0.55 | 68.5% | 0.089 | 0.47 | 1.00 | 2.05 | deflated_sharpe |
| ma_trend:BTCUSDT:4h | REJECTED | `{"fast": 10, "slow": 200}` | 1.84 [0.39, 3.21] | 242.8% | -31.8% | 3.27 | 22 | 0.62 | 220.9% | 0.271 | 0.94 | 1.00 | 2.07 | deflated_sharpe, trade_concentration |
| ma_trend:BTCUSDT:1d | REJECTED | `{"fast": 50, "slow": 100}` | 1.16 [-0.20, 2.36] | 121.8% | -31.3% | 2.52 | 4 | 0.68 | 118.8% | 0.055 | 0.59 | 1.00 | 2.01 | deflated_sharpe, trade_concentration |
| ma_trend:ETHUSDT:1h | REJECTED | `{"fast": 10, "slow": 100}` | 1.06 [-0.27, 2.38] | 96.8% | -28.9% | 1.40 | 151 | 0.53 | 24.6% | 0.043 | 1.36 | 1.00 | 1.20 | deflated_sharpe |
| ma_trend:ETHUSDT:4h | REJECTED | `{"fast": 10, "slow": 200}` | 0.66 [-0.88, 1.89] | 44.5% | -42.0% | 1.42 | 26 | 0.53 | 33.7% | 0.011 | 1.84 | 1.00 | 1.21 | oos_sharpe, deflated_sharpe, trade_concentration |
| ma_trend:ETHUSDT:1d | REJECTED | `{"fast": 10, "slow": 100}` | 0.87 [-0.45, 1.98] | 78.9% | -46.7% | 2.11 | 5 | 0.66 | 76.0% | 0.023 | 1.02 | 1.00 | 1.18 | oos_sharpe, deflated_sharpe |
| donchian_breakout:BTCUSDT:1h | REJECTED | `{"entry": 20, "exit": 30}` | 1.13 [-0.43, 2.66] | 103.7% | -43.0% | 1.35 | 138 | 0.65 | 34.5% | 0.054 | -0.46 | 0.50 | 2.05 | deflated_sharpe, param_stability, walk_forward |
| donchian_breakout:BTCUSDT:4h | REJECTED | `{"entry": 55, "exit": 10}` | 1.43 [-0.26, 2.73] | 97.5% | -29.7% | 1.92 | 38 | 0.29 | 76.2% | 0.118 | 1.43 | 1.00 | 2.07 | deflated_sharpe, trade_concentration |
| donchian_breakout:BTCUSDT:1d | REJECTED | `{"entry": 20, "exit": 10}` | 1.46 [0.01, 2.77] | 151.2% | -30.7% | 2.47 | 11 | 0.55 | 142.7% | 0.120 | 0.88 | 1.00 | 2.01 | deflated_sharpe, trade_concentration |
| donchian_breakout:ETHUSDT:1h | REJECTED | `{"entry": 55, "exit": 30}` | 0.66 [-0.69, 1.93] | 40.6% | -31.0% | 1.25 | 94 | 0.44 | 5.9% | 0.011 | 1.22 | 1.00 | 1.20 | oos_sharpe, oos_profit_factor, deflated_sharpe |
| donchian_breakout:ETHUSDT:4h | REJECTED | `{"entry": 80, "exit": 20}` | 0.62 [-0.85, 1.88] | 33.4% | -39.2% | 1.36 | 24 | 0.30 | 24.1% | 0.010 | 0.92 | 1.00 | 1.21 | oos_sharpe, deflated_sharpe, trade_concentration |
| donchian_breakout:ETHUSDT:1d | REJECTED | `{"entry": 20, "exit": 30}` | 0.80 [-0.64, 2.03] | 69.3% | -42.4% | 1.70 | 6 | 0.70 | 66.1% | 0.018 | 0.91 | 1.00 | 1.18 | oos_sharpe, deflated_sharpe, trade_concentration |
| ts_momentum:BTCUSDT:1h | REJECTED | `{"lookback": 120, "vol_target": 0.0, "vol_window": 30}` | 0.61 [-1.00, 2.04] | 36.3% | -44.6% | 1.13 | 354 | 0.55 | -53.0% | 0.010 | -0.09 | 0.00 | 2.05 | oos_sharpe, oos_profit_factor, net_return_2x_costs, deflated_sharpe, param_stability, walk_forward |
| ts_momentum:BTCUSDT:4h | REJECTED | `{"lookback": 120, "vol_target": 0.0, "vol_window": 30}` | 1.86 [0.40, 3.32] | 250.7% | -26.1% | 2.22 | 66 | 0.63 | 187.7% | 0.282 | 0.93 | 1.00 | 2.07 | deflated_sharpe, trade_concentration |
| ts_momentum:BTCUSDT:1d | REJECTED | `{"lookback": 20, "vol_target": 0.0, "vol_window": 30}` | 1.67 [0.20, 3.01] | 211.1% | -35.3% | 2.51 | 34 | 0.63 | 181.0% | 0.193 | 1.02 | 1.00 | 2.01 | deflated_sharpe, trade_concentration |
| ts_momentum:ETHUSDT:1h | REJECTED | `{"lookback": 120, "vol_target": 0.0, "vol_window": 30}` | 0.21 [-1.24, 1.72] | 1.1% | -52.0% | 1.00 | 323 | 0.54 | -61.8% | 0.002 | 0.80 | 1.00 | 1.20 | oos_sharpe, oos_profit_factor, net_return_2x_costs, deflated_sharpe |
| ts_momentum:ETHUSDT:4h | REJECTED | `{"lookback": 60, "vol_target": 0.0, "vol_window": 30}` | 0.72 [-0.75, 2.12] | 51.6% | -43.1% | 1.28 | 120 | 0.53 | 5.8% | 0.014 | 1.03 | 1.00 | 1.21 | oos_sharpe, oos_profit_factor, deflated_sharpe, trade_concentration |
| ts_momentum:ETHUSDT:1d | REJECTED | `{"lookback": 40, "vol_target": 0.0, "vol_window": 30}` | 1.10 [-0.17, 2.24] | 116.3% | -35.4% | 2.57 | 28 | 0.63 | 98.6% | 0.046 | 0.62 | 1.00 | 1.18 | deflated_sharpe, trade_concentration |
| rsi_mean_reversion:BTCUSDT:1h | REJECTED | `{"period": 21, "entry": 20, "exit": 50}` | 0.16 [-0.81, 0.96] | 2.2% | -10.6% | 1.28 | 6 | 0.01 | 0.4% | 0.001 | -0.12 | 0.00 | 2.05 | oos_sharpe, oos_profit_factor, deflated_sharpe, param_stability, trade_concentration, walk_forward |
| rsi_mean_reversion:BTCUSDT:4h | REJECTED | `{"period": 21, "entry": 30, "exit": 50}` | 1.23 [0.17, 2.22] | 48.0% | -12.6% | 6.51 | 15 | 0.08 | 41.5% | 0.071 | -0.71 | 0.00 | 2.07 | deflated_sharpe, param_stability, walk_forward |
| rsi_mean_reversion:BTCUSDT:1d | REJECTED | `{"period": 21, "entry": 30, "exit": 60}` | 0.33 [-0.68, 1.34] | 4.8% | -9.2% | inf | 1 | 0.06 | 4.5% | 0.003 | 0.16 | 1.00 | 2.01 | oos_sharpe, deflated_sharpe, trade_concentration |
| rsi_mean_reversion:ETHUSDT:1h | REJECTED | `{"period": 21, "entry": 20, "exit": 50}` | 0.18 [-0.48, 1.24] | 3.1% | -19.2% | 1.29 | 9 | 0.02 | 0.3% | 0.002 | 0.44 | 0.38 | 1.20 | oos_sharpe, oos_profit_factor, deflated_sharpe, param_stability, trade_concentration |
| rsi_mean_reversion:ETHUSDT:4h | REJECTED | `{"period": 21, "entry": 20, "exit": 50}` | 1.23 [0.24, 2.04] | 34.6% | -7.3% | 19.95 | 5 | 0.04 | 32.6% | 0.054 | 0.37 | 0.12 | 1.21 | deflated_sharpe, param_stability, trade_concentration |
| rsi_mean_reversion:ETHUSDT:1d | REJECTED | `{"period": 21, "entry": 20, "exit": 50}` | 0.00 [nan, nan] | 0.0% | 0.0% | 0.00 | 0 | 0.00 | 0.0% | 0.000 | 0.00 | 0.75 | 1.18 | oos_sharpe, oos_profit_factor, oos_net_return, net_return_2x_costs, deflated_sharpe, trade_concentration |
| bollinger_mean_reversion:BTCUSDT:1h | REJECTED | `{"window": 40, "k": 2.5}` | -0.30 [-1.30, 0.95] | -19.1% | -31.3% | 0.84 | 132 | 0.20 | -45.5% | 0.000 | -0.58 | 0.00 | 2.05 | oos_sharpe, oos_profit_factor, oos_net_return, net_return_2x_costs, deflated_sharpe, param_stability, walk_forward |
| bollinger_mean_reversion:BTCUSDT:4h | REJECTED | `{"window": 10, "k": 2.5}` | -0.26 [-1.23, 0.79] | -8.1% | -21.2% | 0.74 | 27 | 0.06 | -15.2% | 0.000 | 0.06 | 0.25 | 2.07 | oos_sharpe, oos_profit_factor, oos_net_return, net_return_2x_costs, deflated_sharpe, param_stability, trade_concentration |
| bollinger_mean_reversion:BTCUSDT:1d | REJECTED | `{"window": 10, "k": 2.5}` | 0.41 [-0.93, 1.04] | 3.8% | -2.4% | inf | 1 | 0.02 | 3.5% | 0.001 | -0.11 | 0.25 | 2.01 | oos_sharpe, deflated_sharpe, param_stability, trade_concentration, walk_forward |
| bollinger_mean_reversion:ETHUSDT:1h | REJECTED | `{"window": 40, "k": 2.5}` | -0.34 [-1.48, 0.95] | -25.7% | -48.1% | 0.82 | 137 | 0.20 | -50.7% | 0.000 | -0.24 | 0.00 | 1.20 | oos_sharpe, oos_profit_factor, oos_net_return, net_return_2x_costs, deflated_sharpe, param_stability, walk_forward |
| bollinger_mean_reversion:ETHUSDT:4h | REJECTED | `{"window": 20, "k": 2.0}` | -0.52 [-1.59, 0.76] | -34.8% | -52.5% | 0.70 | 75 | 0.24 | -47.9% | 0.000 | -0.30 | 0.00 | 1.21 | oos_sharpe, oos_profit_factor, oos_net_return, net_return_2x_costs, deflated_sharpe, param_stability, walk_forward |
| bollinger_mean_reversion:ETHUSDT:1d | REJECTED | `{"window": 40, "k": 1.5}` | 0.13 [-0.92, 1.39] | -0.5% | -30.7% | 0.98 | 7 | 0.23 | -2.6% | 0.001 | 0.22 | 0.00 | 1.18 | oos_sharpe, oos_profit_factor, oos_net_return, net_return_2x_costs, deflated_sharpe, param_stability, trade_concentration |
| volatility_breakout:BTCUSDT:1h | REJECTED | `{"window": 10, "k": 2.5}` | -0.60 [-2.00, 0.74] | -20.9% | -31.8% | 0.80 | 136 | 0.08 | -47.4% | 0.000 | 0.50 | 1.00 | 2.05 | oos_sharpe, oos_profit_factor, oos_net_return, net_return_2x_costs, deflated_sharpe |
| volatility_breakout:BTCUSDT:4h | REJECTED | `{"window": 40, "k": 2.5}` | 1.85 [0.26, 3.20] | 166.9% | -23.9% | 2.08 | 41 | 0.34 | 136.0% | 0.276 | 1.10 | 1.00 | 2.07 | deflated_sharpe, trade_concentration |
| volatility_breakout:BTCUSDT:1d | REJECTED | `{"window": 40, "k": 2.5}` | 1.78 [0.57, 2.92] | 209.4% | -20.1% | 8.15 | 7 | 0.45 | 203.0% | 0.234 | 1.46 | 1.00 | 2.01 | deflated_sharpe, trade_concentration |
| volatility_breakout:ETHUSDT:1h | REJECTED | `{"window": 40, "k": 2.5}` | -0.49 [-1.79, 0.78] | -31.4% | -48.5% | 0.83 | 171 | 0.28 | -58.9% | 0.000 | 1.21 | 1.00 | 1.20 | oos_sharpe, oos_profit_factor, oos_net_return, net_return_2x_costs, deflated_sharpe |
| volatility_breakout:ETHUSDT:4h | REJECTED | `{"window": 40, "k": 2.5}` | 0.92 [-0.46, 2.33] | 62.3% | -28.6% | 1.55 | 42 | 0.31 | 43.1% | 0.027 | 1.12 | 1.00 | 1.21 | oos_sharpe, deflated_sharpe, trade_concentration |
| volatility_breakout:ETHUSDT:1d | REJECTED | `{"window": 40, "k": 1.0}` | 0.58 [-0.88, 1.88] | 34.7% | -46.3% | 1.41 | 16 | 0.47 | 28.4% | 0.008 | 1.29 | 1.00 | 1.18 | oos_sharpe, deflated_sharpe, trade_concentration |
| regime_filtered:BTCUSDT:1h | REJECTED | `{"base": "volatility_breakout", "trend_window": 200, "vol_window": 30, "vol_lookback": 365, "vol_max_pct": 1.0}` | 0.03 [-1.53, 1.49] | -5.3% | -37.5% | 0.98 | 297 | 0.23 | -61.1% | 0.001 | -0.55 | 0.00 | 2.05 | oos_sharpe, oos_profit_factor, oos_net_return, net_return_2x_costs, deflated_sharpe, param_stability, walk_forward |
| regime_filtered:BTCUSDT:4h | REJECTED | `{"base": "volatility_breakout", "trend_window": 100, "vol_window": 30, "vol_lookback": 365, "vol_max_pct": 0.8}` | 0.81 [-0.68, 2.23] | 35.8% | -26.2% | 1.32 | 92 | 0.22 | 3.1% | 0.020 | 0.59 | 0.50 | 2.07 | oos_sharpe, deflated_sharpe, param_stability |
| regime_filtered:BTCUSDT:1d | REJECTED | `{"base": "volatility_breakout", "trend_window": 200, "vol_window": 30, "vol_lookback": 365, "vol_max_pct": 1.0}` | 1.64 [0.26, 2.93] | 150.9% | -17.6% | 3.46 | 17 | 0.39 | 138.4% | 0.174 | 0.57 | 0.50 | 2.01 | deflated_sharpe, param_stability, trade_concentration |
| regime_filtered:ETHUSDT:1h | REJECTED | `{"base": "volatility_breakout", "trend_window": 100, "vol_window": 30, "vol_lookback": 365, "vol_max_pct": 1.0}` | -0.54 [-2.09, 0.82] | -33.6% | -47.7% | 0.85 | 338 | 0.25 | -76.0% | 0.000 | 1.11 | 0.75 | 1.20 | oos_sharpe, oos_profit_factor, oos_net_return, net_return_2x_costs, deflated_sharpe |
| regime_filtered:ETHUSDT:4h | REJECTED | `{"base": "volatility_breakout", "trend_window": 100, "vol_window": 30, "vol_lookback": 365, "vol_max_pct": 1.0}` | 0.86 [-0.45, 2.11] | 50.7% | -22.9% | 1.38 | 82 | 0.27 | 17.8% | 0.023 | 1.15 | 0.50 | 1.21 | oos_sharpe, deflated_sharpe, param_stability |
| regime_filtered:ETHUSDT:1d | REJECTED | `{"base": "volatility_breakout", "trend_window": 200, "vol_window": 30, "vol_lookback": 365, "vol_max_pct": 0.8}` | 0.83 [-0.54, 2.06] | 51.4% | -25.0% | 1.85 | 16 | 0.27 | 44.3% | 0.019 | 1.09 | 0.88 | 1.18 | oos_sharpe, deflated_sharpe, trade_concentration |

## Interpretation

- Each verdict comes from deterministic gates (`config/validation.yaml`). Thresholds are research targets, not proof of profitability, and were not changed after seeing results.
- The deflated Sharpe ratio accounts for all configurations tried in the run. With hundreds of trials, a 2-year out-of-sample Sharpe of about 1.5–1.9 is not statistically distinguishable from the best of many random trials.
- No strategy beat buy-and-hold's Sharpe over the validation period. The trend strategies' main benefit was lower drawdown at lower exposure. That is a risk-profile difference, not demonstrated alpha.
- If no strategy passes, the correct system output is NO TRADE. That is the outcome here.
