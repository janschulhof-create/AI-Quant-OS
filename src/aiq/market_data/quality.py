"""Deterministic data-quality validation. Never repairs or fabricates data."""
from __future__ import annotations

import pandas as pd

from .models import TIMEFRAME_FREQ, DataQualityReport


def validate_ohlcv(df: pd.DataFrame, symbol: str, timeframe: str) -> DataQualityReport:
    idx = df.index
    rep = DataQualityReport(symbol=symbol, timeframe=timeframe, rows=len(df),
                            start=idx.min() if len(df) else None, end=idx.max() if len(df) else None)
    if not len(df):
        return rep
    if idx.tz is None or str(idx.tz) != "UTC":
        raise ValueError("index must be tz-aware UTC")
    rep.duplicates = int(idx.duplicated().sum())
    rep.non_monotonic = int((idx.to_series().diff().dt.total_seconds().fillna(1) <= 0).sum()) - rep.duplicates
    freq = pd.Timedelta(TIMEFRAME_FREQ[timeframe])
    rep.misaligned_timestamps = int(((idx - idx.normalize()) % freq != pd.Timedelta(0)).sum())
    uniq = idx.unique().sort_values()
    deltas = uniq.to_series().diff().iloc[1:]
    for ts, d in deltas[deltas > freq].items():
        missing = int(d / freq) - 1
        rep.missing_bars += missing
        rep.gaps.append((str(ts - d), str(ts), missing))
    o, h, lo, c = df["open"], df["high"], df["low"], df["close"]
    rep.non_positive_prices = int(((df[["open", "high", "low", "close"]] <= 0).any(axis=1)).sum())
    rep.ohlc_violations = int(((h < pd.concat([o, c], axis=1).max(axis=1)) |
                               (lo > pd.concat([o, c], axis=1).min(axis=1)) | (h < lo)).sum())
    rep.negative_volume = int((df["volume"] < 0).sum())
    rep.zero_volume_bars = int((df["volume"] == 0).sum())
    return rep
