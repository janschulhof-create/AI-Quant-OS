"""Causal indicators: every value at bar t uses only bars <= t."""
from __future__ import annotations

import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def rsi(close: pd.Series, n: int) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = up / dn.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(dn != 0, 100.0).where(up.notna())


def atr(df: pd.DataFrame, n: int) -> pd.Series:
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.rolling(n, min_periods=n).mean()


def realized_vol(close: pd.Series, n: int) -> pd.Series:
    return np.log(close).diff().rolling(n, min_periods=n).std()


def stateful_long(entry: pd.Series, exit_: pd.Series) -> pd.Series:
    """1 after an entry signal until an exit signal (exit wins on the same bar). Causal by construction."""
    e = entry.fillna(False).to_numpy(bool)
    x = exit_.fillna(False).to_numpy(bool)
    pos = np.zeros(len(e))
    cur = 0.0
    for i in range(len(e)):
        if cur == 0.0 and e[i] and not x[i]:
            cur = 1.0
        elif cur == 1.0 and x[i]:
            cur = 0.0
        pos[i] = cur
    return pd.Series(pos, index=entry.index)
