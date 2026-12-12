"""Performance and uncertainty metrics. Annualisation assumes 24/7 crypto trading."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy import stats

from .engine import BacktestResult

EULER = 0.5772156649015329


def max_drawdown(equity: pd.Series) -> float:
    peak = equity.cummax()
    return float((equity / peak - 1).min()) if len(equity) else 0.0


def sharpe(r: np.ndarray, ppy: int) -> float:
    sd = r.std(ddof=1) if len(r) > 1 else 0.0
    return float(r.mean() / sd * math.sqrt(ppy)) if sd > 0 else 0.0


def sharpe_ci_block_bootstrap(r: np.ndarray, ppy: int, block: int, n_boot: int = 500,
                              seed: int = 7, alpha: float = 0.05) -> tuple[float, float]:
    """Circular block bootstrap CI for the annualised Sharpe (dependence-aware)."""
    n = len(r)
    if n < 2 * block or r.std() == 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    nb = math.ceil(n / block)
    rr = np.concatenate([r, r[:block]])
    out = np.empty(n_boot)
    for b in range(n_boot):
        starts = rng.integers(0, n, nb)
        sample = np.concatenate([rr[s:s + block] for s in starts])[:n]
        out[b] = sharpe(sample, ppy)
    return float(np.quantile(out, alpha / 2)), float(np.quantile(out, 1 - alpha / 2))


def probabilistic_sharpe(sr: float, sr_bench: float, n: int, skew: float, kurt: float) -> float:
    """PSR (Bailey & Lopez de Prado 2012) with per-period Sharpe values; kurt is non-excess kurtosis."""
    if n < 3:
        return float("nan")
    denom = math.sqrt(max(1e-12, 1 - skew * sr + (kurt - 1) / 4 * sr ** 2))
    return float(stats.norm.cdf((sr - sr_bench) * math.sqrt(n - 1) / denom))


def deflated_sharpe(sr: float, n: int, skew: float, kurt: float, n_trials: int, trial_sr_var: float) -> float:
    """Deflated Sharpe Ratio (Bailey & Lopez de Prado 2014). Per-period Sharpe inputs."""
    if n_trials < 2 or trial_sr_var <= 0:
        return probabilistic_sharpe(sr, 0.0, n, skew, kurt)
    z = stats.norm.ppf
    sr0 = math.sqrt(trial_sr_var) * ((1 - EULER) * z(1 - 1 / n_trials) + EULER * z(1 - 1 / (n_trials * math.e)))
    return probabilistic_sharpe(sr, sr0, n, skew, kurt)


def compute_metrics(res: BacktestResult, ppy: int, benchmark: BacktestResult | None = None,
                    bootstrap_block: int | None = None) -> dict:
    eq = res.equity
    r = res.returns.to_numpy()[1:] if len(eq) > 1 else np.array([])
    years = len(eq) / ppy if len(eq) else 0
    total = float(eq.iloc[-1] / res.initial_cash - 1) if len(eq) else 0.0
    gross_final = eq.iloc[-1] + res.total_fees + res.total_impact if len(eq) else res.initial_cash
    cagr = (1 + total) ** (1 / years) - 1 if years > 0 and total > -1 else float("nan")
    mdd = max_drawdown(eq)
    downside = r[r < 0]
    dsd = math.sqrt((downside ** 2).sum() / len(r)) if len(r) else 0.0
    t = res.trades
    closed = t[~t["open"]] if len(t) else t
    wins, losses = (closed["pnl"][closed["pnl"] > 0], closed["pnl"][closed["pnl"] <= 0]) if len(closed) else ([], [])
    gp, gl = float(np.sum(wins)), float(-np.sum(losses))
    traded = sum(f.qty * f.price for f in res.fills)
    avg_eq = float(eq.mean()) if len(eq) else res.initial_cash
    skew = float(stats.skew(r)) if len(r) > 2 else 0.0
    kurt = float(stats.kurtosis(r, fisher=False)) if len(r) > 3 else 3.0
    var5 = float(np.quantile(r, 0.05)) if len(r) else 0.0
    m = {
        "bars": len(eq), "years": years, "start": str(eq.index[0]) if len(eq) else None,
        "end": str(eq.index[-1]) if len(eq) else None,
        "net_return": total, "gross_return": float(gross_final / res.initial_cash - 1),
        "cagr": cagr, "ann_vol": float(r.std(ddof=1) * math.sqrt(ppy)) if len(r) > 1 else 0.0,
        "sharpe": sharpe(r, ppy), "sharpe_per_period": float(r.mean() / r.std(ddof=1)) if len(r) > 1 and r.std() > 0 else 0.0,
        "sortino": float(r.mean() / dsd * math.sqrt(ppy)) if dsd > 0 else 0.0,
        "max_drawdown": mdd, "calmar": float(cagr / abs(mdd)) if mdd < 0 and not math.isnan(cagr) else 0.0,
        "n_trades": len(closed), "n_fills": len(res.fills),
        "win_rate": float(len(wins) / len(closed)) if len(closed) else 0.0,
        "avg_win": float(np.mean(wins)) if len(wins) else 0.0,
        "avg_loss": float(np.mean(losses)) if len(losses) else 0.0,
        "profit_factor": float(gp / gl) if gl > 0 else (float("inf") if gp > 0 else 0.0),
        "expectancy": float(closed["pnl"].mean()) if len(closed) else 0.0,
        "exposure": float(res.exposure.mean()) if len(eq) else 0.0,
        "turnover_ann": float(traded / avg_eq / years) if years > 0 else 0.0,
        "fees": res.total_fees, "impact_costs": res.total_impact,
        "cost_drag": float((res.total_fees + res.total_impact) / res.initial_cash),
        "skipped_orders": res.skipped_orders, "skew": skew, "kurtosis": kurt,
        "var_5": var5, "cvar_5": float(r[r <= var5].mean()) if len(r) and (r <= var5).any() else 0.0,
        "top5_trade_pnl_share": float(closed["pnl"].nlargest(5).sum() / gp) if gp > 0 else float("nan"),
    }
    if bootstrap_block:
        lo, hi = sharpe_ci_block_bootstrap(r, ppy, bootstrap_block)
        m["sharpe_ci95"] = [lo, hi]
    if benchmark is not None:
        br = benchmark.returns.reindex(res.equity.index).fillna(0.0).to_numpy()[1:]
        m["bench_net_return"] = float(benchmark.equity.iloc[-1] / benchmark.initial_cash - 1)
        m["excess_return"] = total - m["bench_net_return"]
        m["corr_to_bench"] = float(np.corrcoef(r, br)[0, 1]) if r.std() > 0 and br.std() > 0 else 0.0
        m["beta_to_bench"] = float(np.cov(r, br)[0, 1] / br.var(ddof=1)) if br.std() > 0 else 0.0
    return m
