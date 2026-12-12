"""Label construction aligned with the execution model.

The decision is taken at the CLOSE of bar t and executed at the OPEN of bar t+1 (the backtester's convention).
The label therefore describes the trade that decision would open: buy at open[t+1], sell at open[t+1+h].
`t1` is the timestamp of the last bar whose price enters the label; it drives purging and the split-boundary
check (a development label may never use validation prices)."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class Labels:
    y: pd.Series          # 1 if the forward return beats the round-trip cost threshold, else 0 (NaN at the end)
    fwd_return: pd.Series
    t1: pd.Series         # timestamp of the last price used by the label


def forward_return_labels(df: pd.DataFrame, horizon: int, threshold: float) -> Labels:
    if horizon < 1:
        raise ValueError("horizon must be >= 1")
    o = df["open"]
    entry, exit_ = o.shift(-1), o.shift(-(1 + horizon))
    fwd = exit_ / entry - 1.0
    y = (fwd > threshold).astype(float).where(fwd.notna())
    idx = pd.Series(df.index, index=df.index)
    t1 = idx.shift(-(1 + horizon))
    return Labels(y, fwd, t1)
