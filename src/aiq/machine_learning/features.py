"""Time-aware feature engineering for the §9 ML baselines.

Every feature at bar t is a function of bars <= t only (rolling windows, lags, no centring, no full-sample
normalisation). Scaling is NOT done here: it is part of each model pipeline and therefore fitted on training rows
only ("train-only preprocessing")."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..strategies.indicators import atr, rsi, sma

FEATURE_VERSION = 1


def build_features(df: pd.DataFrame) -> pd.DataFrame:
    c = df["close"]
    lc = np.log(c)
    lr = lc.diff()
    f = pd.DataFrame(index=df.index)
    for n in (1, 3, 6, 12, 24):
        f[f"ret_{n}"] = lc.diff(n)
    for n in (12, 48):
        f[f"vol_{n}"] = lr.rolling(n, min_periods=n).std()
    f["vol_ratio"] = f["vol_12"] / f["vol_48"]
    for n in (20, 50, 200):
        f[f"sma_dist_{n}"] = c / sma(c, n) - 1.0
    f["sma20_slope_5"] = sma(c, 20).pct_change(5)
    f["rsi_14"] = rsi(c, 14) / 100.0
    lo, hi = df["low"].rolling(20, min_periods=20).min(), df["high"].rolling(20, min_periods=20).max()
    f["range_pos_20"] = (c - lo) / (hi - lo).replace(0, np.nan)
    f["atr_14_rel"] = atr(df, 14) / c
    lqv = np.log(df["quote_volume"].replace(0, np.nan))
    f["volume_z_20"] = (lqv - lqv.rolling(20, min_periods=20).mean()) / lqv.rolling(20, min_periods=20).std()
    f["bar_body"] = (c - df["open"]) / df["open"]
    return f.replace([np.inf, -np.inf], np.nan)


FEATURES: list[str] = list(build_features(pd.DataFrame(
    {k: np.linspace(1, 2, 260) for k in ("open", "high", "low", "close", "quote_volume")},
    index=pd.date_range("2020-01-01", periods=260, freq="D", tz="UTC"))).columns)
