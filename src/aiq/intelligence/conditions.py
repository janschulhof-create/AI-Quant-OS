"""Deterministic market conditions (no LLM): volatility, volume, liquidity and regime from verified market data.

Operational monitoring only. The values describe the most recent bars, which lie inside the sealed final holdout
(2025-01-01 ->): they are shown on the dashboard, used for risk warnings and reports, and are NEVER passed to
research agents, optimisation or validation (that would leak holdout information into research).
"""
from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..market_data.models import BARS_PER_YEAR
from ..market_data.store import load_dataset
from ..registry.db import Base
from .models import IntelConditionRow

VOL_WINDOW = {"1h": 24 * 7, "4h": 6 * 14, "1d": 20}
BASELINE = {"1h": 24 * 365, "4h": 6 * 365, "1d": 365}
TREND = {"1h": 24 * 20, "4h": 6 * 50, "1d": 200}


def _pct_rank(series: pd.Series, value: float) -> float | None:
    s = series.dropna()
    return float((s <= value).mean()) if len(s) >= 30 and np.isfinite(value) else None


def measure(df: pd.DataFrame, timeframe: str) -> dict:
    """Metrics for the LAST bar of `df` (uses only bars up to it)."""
    c, qv = df["close"].astype(float), df["quote_volume"].astype(float)
    r = np.log(c).diff()
    w, base, tw = VOL_WINDOW[timeframe], BASELINE[timeframe], TREND[timeframe]
    vol = r.rolling(w).std() * np.sqrt(BARS_PER_YEAR[timeframe])
    tail = slice(-base, None)
    vol_now = float(vol.iloc[-1])
    vol_pct = _pct_rank(vol.iloc[tail], vol_now)
    qv_med = float(qv.iloc[-base:].median())
    qv_now = float(qv.iloc[-w:].mean())
    lqv = np.log(qv.replace(0, np.nan))
    vol_z = float((lqv.iloc[-1] - lqv.iloc[tail].mean()) / lqv.iloc[tail].std()) if lqv.iloc[tail].std() > 0 else None
    amihud = (r.abs() / qv.replace(0, np.nan)).rolling(w).mean()
    illiq_pct = _pct_rank(amihud.iloc[tail], float(amihud.iloc[-1]))
    sma = c.rolling(tw).mean()
    trend_up = bool(c.iloc[-1] > sma.iloc[-1]) if np.isfinite(sma.iloc[-1]) else None
    slope = float(sma.iloc[-1] / sma.iloc[-min(20, len(sma) - 1)] - 1) if np.isfinite(sma.iloc[-1]) else None
    dd = float(c.iloc[-1] / c.iloc[-base:].max() - 1)
    return {"close": float(c.iloc[-1]), "realized_vol_ann": vol_now, "vol_percentile_1y": vol_pct,
            "quote_volume_recent_avg": qv_now, "quote_volume_median_1y": qv_med,
            "volume_ratio": qv_now / qv_med if qv_med > 0 else None, "log_volume_z": vol_z,
            "illiquidity_percentile_1y": illiq_pct, "above_trend_sma": trend_up, "trend_sma_slope": slope,
            "drawdown_from_1y_high": dd, "bars_used": int(len(df))}


def classify(m: dict) -> tuple[str, list[dict]]:
    vp = m.get("vol_percentile_1y")
    vol_state = "unknown" if vp is None else "high_vol" if vp >= 0.8 else "low_vol" if vp <= 0.2 else "normal_vol"
    trend = "unknown" if m.get("above_trend_sma") is None else (
        "uptrend" if m["above_trend_sma"] and (m.get("trend_sma_slope") or 0) > 0 else
        "downtrend" if not m["above_trend_sma"] and (m.get("trend_sma_slope") or 0) < 0 else "range")
    warnings = []
    if vp is not None and vp >= 0.9:
        warnings.append({"kind": "volatility", "severity": "high", "detail": f"volatility at {vp:.0%} of its 1-year range"})
    ip = m.get("illiquidity_percentile_1y")
    if ip is not None and ip >= 0.9:
        warnings.append({"kind": "liquidity", "severity": "high", "detail": f"illiquidity at {ip:.0%} of its 1-year range"})
    vr = m.get("volume_ratio")
    if vr is not None and vr < 0.5:
        warnings.append({"kind": "volume", "severity": "medium", "detail": f"volume {vr:.2f}x the 1-year median"})
    if m.get("drawdown_from_1y_high", 0) <= -0.3:
        warnings.append({"kind": "drawdown", "severity": "medium",
                         "detail": f"{m['drawdown_from_1y_high']:.0%} below the 1-year high"})
    return f"{trend}/{vol_state}", warnings


class MarketConditions:
    def __init__(self, sf: sessionmaker[Session], data_dir, symbols=("BTCUSDT", "ETHUSDT"),
                 timeframes=("1h", "4h", "1d"), clock=lambda: datetime.now(UTC), loader=load_dataset):
        Base.metadata.create_all(sf.kw["bind"], tables=[IntelConditionRow.__table__])
        self.sf, self.data_dir, self.symbols, self.timeframes = sf, data_dir, symbols, timeframes
        self.clock, self.loader = clock, loader

    def compute(self) -> list[dict]:
        out = []
        now = self.clock()
        for sym in self.symbols:
            for tf in self.timeframes:
                try:
                    df, ds_id = self.loader(self.data_dir, sym, tf)
                except FileNotFoundError:
                    out.append({"symbol": sym, "timeframe": tf, "status": "no dataset"})
                    continue
                if len(df) < TREND[tf] + 5:
                    out.append({"symbol": sym, "timeframe": tf, "status": "insufficient history"})
                    continue
                m = measure(df, tf)
                regime, warnings = classify(m)
                as_of = df.index[-1].to_pydatetime()
                m["data_age_hours"] = round((now - as_of).total_seconds() / 3600, 2)
                if m["data_age_hours"] > {"1h": 6, "4h": 12, "1d": 48}[tf]:
                    warnings.append({"kind": "freshness", "severity": "high",
                                     "detail": f"latest bar is {m['data_age_hours']:.0f} h old"})
                with self.sf.begin() as s:
                    prev = s.scalar(select(IntelConditionRow).where(IntelConditionRow.symbol == sym,
                                                                    IntelConditionRow.timeframe == tf)
                                    .order_by(IntelConditionRow.id.desc()).limit(1))
                    changed = prev is not None and prev.regime != regime
                    if changed:
                        warnings.append({"kind": "regime_change", "severity": "medium",
                                         "detail": f"{prev.regime} -> {regime}"})
                    s.add(IntelConditionRow(ts=now, symbol=sym, timeframe=tf, as_of=as_of, dataset_id=ds_id,
                                            metrics=m, regime=regime, regime_changed=changed, warnings=warnings))
                out.append({"symbol": sym, "timeframe": tf, "regime": regime, "warnings": warnings,
                            "as_of": as_of.isoformat()})
        return out

    def latest_regimes(self) -> dict:
        with self.sf() as s:
            rows = s.scalars(select(IntelConditionRow).order_by(IntelConditionRow.id.desc()).limit(50)).all()
        out: dict = {}
        for r in rows:
            out.setdefault(f"{r.symbol}:{r.timeframe}", r.regime)
        return out
