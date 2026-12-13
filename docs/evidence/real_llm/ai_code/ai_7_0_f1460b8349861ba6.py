import numpy as np
import pandas as pd
import math

PARAMS = {"rank_min": [0.0, 30.0, 50.0], "rank_max": [90.0, 100.0], "trail_mult": [2.5, 3.5]}


def signal(df, rank_min=0.0, rank_max=100.0, trail_mult=2.5, **kw):
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    prev_close = close.shift(1)
    tr = pd.concat([(high - low), (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1, skipna=False)
    atr14 = tr.ewm(alpha=1.0 / 14, adjust=False, min_periods=14).mean()
    atr100 = tr.ewm(alpha=1.0 / 100, adjust=False, min_periods=100).mean()
    ratio = (atr14 / atr100).to_numpy()
    n = len(close)
    rank = np.full(n, np.nan)
    w = 365
    for i in range(w - 1, n):
        win = ratio[i - w + 1:i + 1]
        if np.isnan(win).any():
            continue
        rank[i] = 100.0 * np.sum(win <= ratio[i]) / w
    ret60 = (close / close.shift(60) - 1.0).to_numpy()
    sma100 = close.rolling(100, min_periods=100).mean().to_numpy()
    low20_prev = low.shift(1).rolling(20, min_periods=20).min().to_numpy()
    c = close.to_numpy()
    a = atr14.to_numpy()
    out = np.zeros(n)
    in_pos = False
    highest = 0.0
    stop = 0.0
    for i in range(n):
        if in_pos:
            if c[i] > highest:
                highest = c[i]
            if not np.isnan(a[i]):
                cand = highest - trail_mult * a[i]
                if cand > stop:
                    stop = cand
            exit_now = False
            if not np.isnan(low20_prev[i]) and c[i] < low20_prev[i]:
                exit_now = True
            if c[i] < stop:
                exit_now = True
            if exit_now:
                in_pos = False
                out[i] = 0.0
            else:
                out[i] = 1.0
        else:
            r = rank[i]
            if np.isnan(r) or np.isnan(ret60[i]) or np.isnan(sma100[i]) or np.isnan(a[i]):
                continue
            if ret60[i] > 0 and c[i] > sma100[i] and r >= rank_min and r <= rank_max:
                in_pos = True
                highest = c[i]
                stop = c[i] - trail_mult * a[i]
                out[i] = 1.0
    return pd.Series(out, index=df.index)