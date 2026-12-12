# ML baseline report (§9)

Source: `docs/evidence/ml/ml_study_20261212T222441Z.json` (run 2026-12-12T22:24:41.816504+00:00 -> 2026-12-12T22:27:01.321949+00:00). REAL Binance spot public-archive data. Methodology: `docs/ML_BASELINES.md`.

**System output: NO TRADE (ML).** 100 model configurations evaluated by purged CV on development data; 20 one-time looks at the 2023-2024 validation split (on top of 141 earlier validation looks in the ledger, all counted in the deflated Sharpe). Holdout accessed: no. Validation thresholds unchanged (`config/validation.yaml` v1).

## Validation (2023-2024), after costs

| Model | Val Sharpe [95% CI] | Net return | PF | Trades | Exposure | DSR | AUC | ECE | Dev WF Sharpe | B&H / SMA200 / Expo-matched Sharpe | Failed checks |
|---|---|---|---|---|---|---|---|---|---|---|---|
| logistic BTCUSDT 4h | 1.40 [0.36, 2.37] | 39.8% | 7.36 | 14 | 3% | 0.67 | 0.548 | 0.034 | 0.73 | 2.07 / 1.87 / 1.88 | min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched |
| random_forest BTCUSDT 4h | 1.54 [0.23, 2.64] | 97.6% | 2.07 | 94 | 16% | 0.73 | 0.564 | 0.033 | 0.57 | 2.07 / 1.87 / 2.11 | min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched, beats_logistic |
| lightgbm BTCUSDT 4h | 1.12 [-0.11, 2.47] | 61.4% | 1.62 | 95 | 18% | 0.51 | 0.559 | 0.039 | 0.62 | 2.07 / 1.87 / 2.10 | min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched, beats_logistic |
| xgboost BTCUSDT 4h | 1.08 [-0.09, 2.17] | 55.2% | 2.83 | 33 | 17% | 0.48 | 0.565 | 0.036 | 0.20 | 2.07 / 1.87 / 2.10 | min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched, beats_logistic |
| hmm BTCUSDT 4h | 0.30 [-0.88, 1.68] | 9.6% | 1.07 | 107 | 29% | 0.13 | n/a | n/a | -0.12 | 2.07 / 1.87 / 2.07 | min_oos_sharpe, min_oos_profit_factor, min_net_return_at_2x_costs, min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched |
| logistic BTCUSDT 1d | 0.86 [-0.30, 1.89] | 22.2% | 3.67 | 8 | 4% | 0.35 | 0.509 | 0.040 | -0.18 | 2.01 / 1.63 / 1.89 | min_oos_sharpe, min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched |
| random_forest BTCUSDT 1d | 1.36 [0.26, 2.49] | 95.5% | 8.70 | 9 | 25% | 0.65 | 0.523 | 0.054 | -0.13 | 2.01 / 1.63 / 2.04 | min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched |
| lightgbm BTCUSDT 1d | 1.44 [0.17, 2.59] | 123.0% | 2.91 | 16 | 32% | 0.69 | 0.506 | 0.097 | -0.10 | 2.01 / 1.63 / 2.00 | min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched |
| xgboost BTCUSDT 1d | 1.71 [0.30, 3.00] | 166.9% | 2.96 | 30 | 39% | 0.81 | 0.506 | 0.078 | 1.13 | 2.01 / 1.63 / 2.00 | min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched |
| hmm BTCUSDT 1d | 0.95 [-0.24, 2.11] | 56.7% | 2.44 | 18 | 21% | 0.41 | n/a | n/a | 0.38 | 2.01 / 1.63 / 2.02 | min_oos_sharpe, min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched |
| logistic ETHUSDT 4h | 0.94 [-0.03, 2.08] | 35.9% | 2.40 | 29 | 4% | 0.41 | 0.541 | 0.026 | 0.59 | 1.21 / 0.68 / 0.99 | min_oos_sharpe, min_deflated_sharpe, beats_buy_and_hold, beats_exposure_matched |
| random_forest ETHUSDT 4h | 1.09 [0.16, 2.00] | 60.0% | 1.69 | 86 | 8% | 0.49 | 0.543 | 0.016 | 0.88 | 1.21 / 0.68 / 1.15 | min_deflated_sharpe, beats_buy_and_hold, beats_exposure_matched, beats_logistic |
| lightgbm ETHUSDT 4h | 0.61 [-0.59, 1.79] | 27.3% | 1.28 | 96 | 11% | 0.24 | 0.535 | 0.032 | 0.74 | 1.21 / 0.68 / 1.15 | min_oos_sharpe, min_oos_profit_factor, min_net_return_at_2x_costs, min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched, beats_logistic |
| xgboost ETHUSDT 4h | 1.93 [0.85, 2.81] | 88.4% | 5.87 | 33 | 4% | 0.91 | 0.536 | 0.030 | 0.58 | 1.21 / 0.68 / 1.21 | min_deflated_sharpe |
| hmm ETHUSDT 4h | 0.56 [-0.75, 2.00] | 25.5% | 1.23 | 64 | 17% | 0.22 | n/a | n/a | 0.70 | 1.21 / 0.68 / 1.19 | min_oos_sharpe, min_oos_profit_factor, min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched |
| logistic ETHUSDT 1d | 0.67 [-1.21, 2.07] | 15.7% | 3.56 | 6 | 6% | 0.26 | 0.516 | 0.062 | 0.43 | 1.18 / 1.05 / 1.04 | min_oos_sharpe, min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched |
| random_forest ETHUSDT 1d | 0.96 [-0.23, 2.08] | 59.0% | 2.49 | 11 | 23% | 0.42 | 0.515 | 0.044 | -0.49 | 1.18 / 1.05 / 1.18 | min_oos_sharpe, min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched |
| lightgbm ETHUSDT 1d | 0.77 [-0.61, 1.90] | 52.9% | 1.59 | 28 | 38% | 0.31 | 0.505 | 0.051 | 0.01 | 1.18 / 1.05 / 1.19 | min_oos_sharpe, min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched, beats_logistic |
| xgboost ETHUSDT 1d | 0.81 [-0.74, 2.01] | 51.2% | 1.45 | 45 | 31% | 0.33 | 0.501 | 0.064 | 0.81 | 1.18 / 1.05 / 1.18 | min_oos_sharpe, min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched, beats_logistic |
| hmm ETHUSDT 1d | 0.91 [-0.60, 2.28] | 99.3% | 1.85 | 7 | 91% | 0.39 | n/a | n/a | 0.75 | 1.18 / 1.05 / 1.18 | min_oos_sharpe, min_deflated_sharpe, beats_buy_and_hold, beats_sma_200, beats_exposure_matched |

DSR = deflated Sharpe probability, the stricter of the ML-configuration context and the validation-reuse context (threshold 0.95). Every model must also beat buy & hold, SMA-200, the exposure-matched benchmark and every simpler ML family by >= 0.2 Sharpe (incremental value after costs).

## Discrimination and calibration

| Symbol / TF | Dev base rate | Val base rate | Dev walk-forward log-loss vs base-rate forecast (logistic) | Max validation AUC | Research drift (validation vs dev, max PSI) |
|---|---|---|---|---|---|
| BTCUSDT 4h | 0.461 | 0.443 | 0.6875 vs 0.6897 | 0.565 | 1.44 (drift; top: vol_48 1.44, atr_14_rel 1.01, sma_dist_200 0.65) |
| BTCUSDT 1d | 0.506 | 0.514 | 0.7035 vs 0.6924 | 0.523 | 3.20 (drift; top: vol_48 3.20, sma_dist_200 3.09, atr_14_rel 1.66) |
| ETHUSDT 4h | 0.480 | 0.450 | 0.6937 vs 0.6930 | 0.543 | 1.70 (drift; top: vol_48 1.70, atr_14_rel 1.58, vol_12 1.05) |
| ETHUSDT 1d | 0.505 | 0.523 | 0.7063 vs 0.6906 | 0.516 | 6.22 (drift; top: vol_48 6.22, atr_14_rel 2.82, sma_dist_200 2.21) |

## Feature importance (permutation, last walk-forward fold; top 5)

- logistic BTCUSDT 4h: ret_6 +0.0053, atr_14_rel +0.0010, vol_48 +0.0010, volume_z_20 +0.0008, sma20_slope_5 +0.0007
- lightgbm BTCUSDT 4h: ret_6 +0.0019, atr_14_rel +0.0006, volume_z_20 +0.0003, sma_dist_50 +0.0003, vol_ratio +0.0003
- logistic BTCUSDT 1d: ret_6 +0.0088, ret_24 +0.0031, bar_body +0.0027, ret_1 +0.0024, sma20_slope_5 +0.0022
- lightgbm BTCUSDT 1d: atr_14_rel +0.0136, ret_6 +0.0059, vol_48 +0.0019, vol_ratio +0.0017, ret_1 +0.0014
- logistic ETHUSDT 4h: ret_6 +0.0039, ret_24 +0.0032, vol_48 +0.0021, range_pos_20 +0.0018, rsi_14 +0.0009
- lightgbm ETHUSDT 4h: ret_6 +0.0041, vol_48 +0.0021, sma20_slope_5 +0.0020, ret_24 +0.0020, rsi_14 +0.0015
- logistic ETHUSDT 1d: ret_1 +0.0051, bar_body +0.0050, sma_dist_50 +0.0026, ret_6 +0.0023, sma20_slope_5 +0.0012
- lightgbm ETHUSDT 1d: ret_1 +0.0050, bar_body +0.0049, vol_12 +0.0027, vol_ratio +0.0020, range_pos_20 +0.0019

## HMM regimes

- BTCUSDT 4h: 3 states by BIC (2: 48248, 3: 38729); converged=True; state means (z: return, vol) [[0.0023, -0.7786], [0.023, -0.0578], [-0.0467, 1.3946]]
- BTCUSDT 1d: 3 states by BIC (2: 8894, 3: 7444); converged=True; state means (z: return, vol) [[0.0138, -0.8711], [0.0364, -0.0607], [-0.0783, 1.2703]]
- ETHUSDT 4h: 3 states by BIC (2: 49050, 3: 40747); converged=True; state means (z: return, vol) [[0.0049, -0.7324], [0.0072, 0.0404], [-0.0257, 1.5451]]
- ETHUSDT 1d: 3 states by BIC (2: 9016, 3: 7859); converged=True; state means (z: return, vol) [[0.0347, -0.7749], [-0.0041, 0.0901], [-0.0684, 1.529]]

## Interpretation

- No model passes: the correct output is NO TRADE for the ML track. Several models have positive validation Sharpe, but none beats simply holding the asset over 2023-2024 by the required margin, and none survives the deflated Sharpe once all configurations and validation looks are counted.
- Out-of-sample AUCs are close to 0.5: the OHLCV features carry little predictable signal about the cost-adjusted forward return. Gradient boosting does not add reliable value over logistic regression.
- The best single result (XGBoost ETHUSDT 4h) passes every check except the deflated Sharpe. It is a single lucky draw among many looks until shown otherwise; it is NOT promoted and must not be re-tuned on validation. Any follow-up needs a new, pre-registered study version, and its evidence would come from forward data.
- Validation features drift strongly relative to development (PSI > 0.25), driven by the volatility features (vol_48, atr_14_rel, vol_12): 2023-2024 was a calmer regime than 2018-2022. Relationships learned in development therefore transfer poorly; volatility-normalised features are a candidate for study v2.
