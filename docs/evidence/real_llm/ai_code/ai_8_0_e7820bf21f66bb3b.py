import math

import numpy as np
import pandas as pd

PARAMS = {"breakout_len": [20, 40], "squeeze_pct": [0.2, 0.3], "atr_mult": [3.0, 4.0], "time_stop": [60, 90]}

def signal(df, breakout_len=20, squeeze_pct=0.2, atr_mult=3.0, time_stop=60):
    n = len(df)
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    bl = int(breakout_len)
    ts = int(time_stop)
    ret = np.log(close).diff()
    vr = ret.rolling(10).std() / ret.rolling(50).std()
    e20 = close.ewm(span=20, adjust=False).mean()
    e50 = close.ewm(span=50, adjust=False).mean()
    e100 = close.ewm(span=100, adjust=False).mean()
    stack = pd.concat([e20, e50, e100], axis=1)
    spread = (stack.max(axis=1) - stack.min(axis=1)) / close
    q_vr = vr.rolling(250).quantile(squeeze_pct)
    q_sp = spread.rolling(250).quantile(squeeze_pct)
    flag = ((vr <= q_vr) & (spread <= q_sp)).astype(float)
    recent = flag.shift(1).rolling(5).sum() >= 3
    dh = high.shift(1).rolling(bl).max()
    pc = close.shift(1)
    tr = pd.concat([high - low, (high - pc).abs(), (low - pc).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1.0 / 14, adjust=False, min_periods=14).mean()
    c = close.to_numpy()
    d = dh.to_numpy()
    a = atr.to_numpy()
    r = recent.to_numpy()
    e = e100.to_numpy()
    out = np.zeros(n)
    inpos = False
    hc = 0.0
    stop = 0.0
    last_hi = 0
    last_exit = -1000
    expo = 0.0
    for i in range(n):
        if i < 300:
            continue
        if inpos:
            if c[i] > hc:
                hc = c[i]
                last_hi = i
            if not math.isnan(a[i]):
                ns = hc - atr_mult * a[i]
                if ns > stop:
                    stop = ns
            if c[i] < stop or (i - last_hi) >= ts:
                inpos = False
                last_exit = i
                out[i] = 0.0
            else:
                out[i] = expo
        else:
            if (i - last_exit) > 5 and not math.isnan(d[i]) and not math.isnan(a[i]) and not math.isnan(e[i]):
                if c[i] > d[i] and bool(r[i]) and c[i] > e[i]:
                    inpos = True
                    hc = c[i]
                    last_hi = i
                    stop = hc - atr_mult * a[i]
                    expo = 0.03 / (atr_mult * a[i] / c[i])
                    expo = min(1.0, max(0.25, expo))
                    out[i] = expo
    return pd.Series(out, index=df.index)