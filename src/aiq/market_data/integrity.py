"""Decision-time market-data integrity gate.

A strategy decision is made only on a bar window that passes every check below; otherwise the paper engine
records NO TRADE for that symbol/timeframe (`FeedUnavailable`). Nothing is repaired, interpolated or fabricated.

Checks (config/markets/data_feeds.yaml `integrity`):
- incomplete dataset: fewer closed bars than `min_bars`
- unexpected timestamps: not UTC, off the timeframe grid, not strictly increasing, or a bar that has not closed yet
- duplicate records
- missing bars inside the recent `gap_window` bars
- inconsistent prices: non-positive prices, OHLC violations, negative volume, a close-to-close move larger than
  `max_bar_return`, or a last close that deviates from an independent reference source by more than
  `max_reference_deviation`
Staleness (age of the last closed bar) is enforced by the risk limits (`max_data_age_seconds`) in the engine.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import numpy as np
import pandas as pd

from .models import TIMEFRAME_FREQ


@dataclass(frozen=True)
class IntegrityPolicy:
    min_bars: int = 200
    gap_window: int = 200
    max_bar_return: float = 0.35
    max_reference_deviation: float = 0.02

    @classmethod
    def from_config(cls, cfg: dict | None) -> IntegrityPolicy:
        return cls(**(cfg or {}))


REQUIRED_COLUMNS = ("open", "high", "low", "close", "volume", "quote_volume")


@dataclass
class IntegrityResult:
    ok: bool
    issues: list[str] = field(default_factory=list)


def check_bars(df: pd.DataFrame, timeframe: str, now: datetime, policy: IntegrityPolicy,
               reference_close: float | None = None) -> IntegrityResult:
    issues: list[str] = []
    if df is None or not len(df):
        return IntegrityResult(False, ["no bars"])
    idx = df.index
    if not isinstance(idx, pd.DatetimeIndex) or idx.tz is None or str(idx.tz) != "UTC":
        return IntegrityResult(False, ["index is not tz-aware UTC"])
    absent = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if absent:      # the fill model and the backtester need every one of them: fail over, never crash mid-step
        return IntegrityResult(False, [f"missing columns {absent}"])
    freq = pd.Timedelta(TIMEFRAME_FREQ[timeframe])
    if len(df) < policy.min_bars:
        issues.append(f"incomplete: {len(df)} closed bars < {policy.min_bars}")
    dups = int(idx.duplicated().sum())
    if dups:
        issues.append(f"{dups} duplicate timestamps")
    if not idx.is_monotonic_increasing:
        issues.append("timestamps not increasing")
    off = int(((idx - idx.normalize()) % freq != pd.Timedelta(0)).sum())
    if off:
        issues.append(f"{off} timestamps off the {timeframe} grid")
    if (idx + freq > pd.Timestamp(now)).any():
        issues.append("bar not yet closed (future timestamp)")
    recent = idx[-policy.gap_window:].unique().sort_values()
    gaps = recent.to_series().diff().iloc[1:]
    missing = int(sum(int(d / freq) - 1 for d in gaps[gaps > freq]))
    if missing:
        issues.append(f"{missing} missing bars in the last {policy.gap_window}")
    px = df[["open", "high", "low", "close"]].astype(float)
    if not np.isfinite(px.to_numpy()).all() or (px <= 0).any().any():
        issues.append("non-positive or non-finite prices")
    hi, lo = px["high"], px["low"]
    bad = (hi < px[["open", "close"]].max(axis=1)) | (lo > px[["open", "close"]].min(axis=1)) | (hi < lo)
    if int(bad.sum()):
        issues.append(f"{int(bad.sum())} OHLC violations")
    vol = df[["volume", "quote_volume"]].astype(float)
    if not np.isfinite(vol.to_numpy()).all() or (vol < 0).any().any():
        issues.append("negative or non-finite volume")
    rets = px["close"].iloc[-policy.gap_window:].pct_change().abs()
    if (rets > policy.max_bar_return).any():
        issues.append(f"close-to-close move above {policy.max_bar_return:.0%} (inconsistent price)")
    if reference_close is not None:
        last = float(px["close"].iloc[-1])
        dev = abs(last / reference_close - 1.0) if reference_close > 0 else float("inf")
        if dev > policy.max_reference_deviation:
            issues.append(f"last close deviates {dev:.2%} from the reference source "
                          f"(max {policy.max_reference_deviation:.0%})")
    return IntegrityResult(not issues, issues)
