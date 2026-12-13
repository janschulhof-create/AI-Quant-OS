"""Prospective forward validation of a FROZEN strategy configuration.

Only bars that opened at or after the strategy's `forward_start` (first bar after paper enrolment) are evaluated;
earlier bars are used solely as indicator warm-up. These bars did not exist when the configuration was frozen, so
no research process could have selected on them. Results are evidence only: they are never fed back into
optimisation, and the configuration can't be changed (a change is a new version that restarts forward validation).

This is the THEORETICAL forward backtest of the frozen configuration (idealised fills at the next bar open). Actual
paper execution performance is measured separately from the paper fill ledger (monitoring/paper_auditor.py).
Data integrity: missing bars inside the forward window and a delayed feed are reported; a window with missing bars
can never PASS (status DATA_INCOMPLETE) because the metrics would silently skip market moves.
"""
from __future__ import annotations

import pandas as pd

from ..backtesting.costs import CostModel, ExecutionConstraints
from ..backtesting.engine import run_backtest
from ..backtesting.metrics import compute_metrics
from ..market_data.models import BARS_PER_YEAR, TIMEFRAME_FREQ
from ..strategies.base import Strategy


def data_integrity(df: pd.DataFrame, timeframe: str, start: pd.Timestamp, now: pd.Timestamp | None = None) -> dict:
    """Missing bars between `start` and the last available bar, and how late the newest bar is."""
    freq = pd.Timedelta(TIMEFRAME_FREQ[timeframe])
    fwd = df[df.index >= start]
    if not len(fwd):
        return {"expected_bars": 0, "missing_bars": 0, "gaps": [], "last_bar_close": None, "delay_seconds": None}
    expected = pd.date_range(start, fwd.index[-1], freq=freq)
    missing = expected.difference(fwd.index)
    gaps: list[list[str]] = []
    for ts in missing:   # contiguous runs, for the report
        if gaps and pd.Timestamp(gaps[-1][1]) + freq == ts:
            gaps[-1][1] = str(ts)
        else:
            gaps.append([str(ts), str(ts)])
    last_close = fwd.index[-1] + freq
    return {"expected_bars": len(expected), "missing_bars": len(missing), "gaps": gaps[:20],
            "last_bar_close": str(last_close),
            "delay_seconds": (now - last_close).total_seconds() if now is not None else None}


def forward_validate(strategy: Strategy, df: pd.DataFrame, timeframe: str, forward_start: pd.Timestamp,
                     cfg: dict, costs: CostModel, *, validation_max_drawdown: float | None = None,
                     initial_cash: float = 100_000.0, now: pd.Timestamp | None = None) -> dict:
    fwd = df[df.index >= forward_start]
    days = len(fwd) * pd.Timedelta(TIMEFRAME_FREQ[timeframe]) / pd.Timedelta("1D")
    out = {"kind": "theoretical_forward_backtest",
           "source": "idealised backtest of the frozen configuration on forward bars (fills at next bar open)",
           "forward_start": str(forward_start), "forward_bars": len(fwd), "forward_days": round(days, 2),
           "config_hash": strategy.config_hash(), "thresholds": cfg,
           "data": data_integrity(df, timeframe, forward_start, now)}
    if len(fwd) < 2:
        return {**out, "status": "INSUFFICIENT_DATA", "reasons": ["fewer than 2 forward bars"]}
    res = run_backtest(df, strategy.target_exposure(df), costs, ExecutionConstraints(), initial_cash,
                       start=forward_start)
    m = compute_metrics(res, BARS_PER_YEAR[timeframe])
    out["metrics"] = {k: m[k] for k in ("net_return", "sharpe", "max_drawdown", "n_trades", "n_fills", "ann_vol")}
    if days < cfg["min_forward_days"] or m["n_trades"] < cfg["min_trades"]:
        return {**out, "status": "INSUFFICIENT_DATA",
                "reasons": [f"{days:.1f} forward days (min {cfg['min_forward_days']}), "
                            f"{m['n_trades']} trades (min {cfg['min_trades']})"]}
    if out["data"]["missing_bars"]:
        return {**out, "status": "DATA_INCOMPLETE",
                "reasons": [f"{out['data']['missing_bars']} missing bars in the forward window"]}
    fails = []
    if m["sharpe"] < cfg["min_sharpe"]:
        fails.append(f"forward Sharpe {m['sharpe']:.2f} < {cfg['min_sharpe']}")
    if validation_max_drawdown is not None and validation_max_drawdown < 0:
        limit = validation_max_drawdown * cfg["max_drawdown_multiple"]
        if m["max_drawdown"] < limit:
            fails.append(f"forward max drawdown {m['max_drawdown']:.2%} worse than {limit:.2%}")
    return {**out, "status": "FAIL" if fails else "PASS", "reasons": fails or ["all forward checks passed"]}
