"""Prospective forward validation of a FROZEN strategy configuration.

Only bars that opened at or after the strategy's `forward_start` (first bar after paper enrolment) are evaluated;
earlier bars are used solely as indicator warm-up. These bars did not exist when the configuration was frozen, so
no research process could have selected on them. Results are evidence only: they are never fed back into
optimisation, and the configuration can't be changed (a change is a new version that restarts forward validation).
"""
from __future__ import annotations

import pandas as pd

from ..backtesting.costs import CostModel, ExecutionConstraints
from ..backtesting.engine import run_backtest
from ..backtesting.metrics import compute_metrics
from ..market_data.models import BARS_PER_YEAR, TIMEFRAME_FREQ
from ..strategies.base import Strategy


def forward_validate(strategy: Strategy, df: pd.DataFrame, timeframe: str, forward_start: pd.Timestamp,
                     cfg: dict, costs: CostModel, *, validation_max_drawdown: float | None = None,
                     initial_cash: float = 100_000.0) -> dict:
    fwd = df[df.index >= forward_start]
    days = len(fwd) * pd.Timedelta(TIMEFRAME_FREQ[timeframe]) / pd.Timedelta("1D")
    out = {"forward_start": str(forward_start), "forward_bars": len(fwd), "forward_days": round(days, 2),
           "config_hash": strategy.config_hash(), "thresholds": cfg}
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
    fails = []
    if m["sharpe"] < cfg["min_sharpe"]:
        fails.append(f"forward Sharpe {m['sharpe']:.2f} < {cfg['min_sharpe']}")
    if validation_max_drawdown is not None and validation_max_drawdown < 0:
        limit = validation_max_drawdown * cfg["max_drawdown_multiple"]
        if m["max_drawdown"] < limit:
            fails.append(f"forward max drawdown {m['max_drawdown']:.2%} worse than {limit:.2%}")
    return {**out, "status": "FAIL" if fails else "PASS", "reasons": fails or ["all forward checks passed"]}
