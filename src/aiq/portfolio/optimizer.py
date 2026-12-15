"""Portfolio optimisation (§6.10): risk-budget allocation among paper strategies, with staged capital for challengers.

Deterministic, no LLM. Inputs are only closed bars up to the decision time (causal).

1. Risk model: daily returns of each traded SYMBOL over `cov_lookback_days`, sample covariance shrunk towards its
   diagonal (`shrinkage`), so two strategies on correlated assets (BTC, ETH) are not treated as independent bets.
   A strategy's capital is at most invested in its symbol (long-only spot, exposure 0..1), so the symbol covariance
   is the risk of the allocation at FULL exposure. It is not a forecast of strategy returns, and it is an upper bound
   on the portfolio risk only while the assets are non-negatively correlated. Strategies on one symbol share its
   weight by budget alone (their own volatility estimates are not used for that split).
2. Risk budgets: every active strategy has budget 1; a staged strategy (a challenger that has not won its
   Champion–Challenger contest) has `challenger_stage_fraction`. Strategy budgets are summed per symbol. Staged
   capital is also an ABSOLUTE bound: a staged strategy never gets more than `challenger_stage_fraction` times the
   weight it would get unstaged, even when it is the only usable strategy.
3. Symbol weights: equal-risk-contribution solution for those budgets (each symbol's share of portfolio variance
   equals its share of the budget), scaled to the aggregate exposure limit; then split among the symbol's
   strategies in proportion to their budgets.
4. Hard caps from the risk limits (per symbol, correlation group, aggregate), unchanged and applied last. The risk
   engine still checks every order independently.

Fallback: with fewer than `min_overlap_days` common daily returns, a non-finite or non-positive-definite covariance,
or a solver that does not converge, the existing inverse-volatility allocation is used, and the report says so.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..risk.engine import RiskLimits
from .allocator import apply_caps, inverse_vol_weights

CONSERVATIVE_STAGE_FRACTION = 0.25   # used when the policy itself cannot be read


class PortfolioPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    method: str = Field(pattern="^(risk_budget|inverse_volatility)$")
    cov_lookback_days: int = Field(ge=30, le=730)
    min_overlap_days: int = Field(ge=20)
    shrinkage: float = Field(ge=0.0, le=1.0)
    challenger_stage_fraction: float = Field(gt=0.0, le=1.0)
    max_iterations: int = Field(ge=10, le=100_000)
    tolerance: float = Field(gt=0, le=1e-3)

    @model_validator(mode="after")
    def _overlap_within_lookback(self) -> PortfolioPolicy:
        if self.min_overlap_days > self.cov_lookback_days:
            raise ValueError("min_overlap_days must not exceed cov_lookback_days")
        return self


def daily_symbol_returns(closes: dict[str, pd.Series], lookback_days: int) -> pd.DataFrame:
    """closes: symbol -> close series (tz-aware bar-open index). Daily simple returns on common UTC days. The last
    (possibly partial) day is dropped; a missing day leaves a gap instead of a multi-day return."""
    cols = {}
    for sym, c in closes.items():
        d = c.sort_index().resample("1D").last().iloc[:-1]    # calendar days, last partial day dropped
        cols[sym] = d.pct_change(fill_method=None)
    df = pd.DataFrame(cols).dropna()
    return df.iloc[-lookback_days:]


def shrunk_covariance(returns: pd.DataFrame, shrinkage: float) -> np.ndarray:
    s = np.cov(returns.to_numpy(), rowvar=False, ddof=1)
    s = np.atleast_2d(s)
    return (1 - shrinkage) * s + shrinkage * np.diag(np.diag(s))


def risk_budget_solution(cov: np.ndarray, budgets: np.ndarray, max_iter: int, tol: float) -> np.ndarray | None:
    """Long-only weights (sum 1) whose risk contributions w_i (Σw)_i / wᵀΣw equal budgets/sum(budgets).
    Cyclical coordinate descent on the convex Spinu / Roncalli formulation; None if it does not converge."""
    n = len(budgets)
    b = budgets / budgets.sum()
    x = 1.0 / np.sqrt(np.diag(cov))
    for _ in range(max_iter):
        x_old = x.copy()
        for i in range(n):
            c = float(cov[i] @ x - cov[i, i] * x[i])
            a = float(cov[i, i])
            x[i] = (-c + math.sqrt(c * c + 4 * a * b[i])) / (2 * a)
        if np.max(np.abs(x - x_old)) <= tol * np.max(np.abs(x)):
            w = x / x.sum()
            rc = w * (cov @ w) / float(w @ cov @ w)
            return w if np.max(np.abs(rc - b)) < 1e-4 else None
    return None


def risk_contributions(cov: np.ndarray, w: np.ndarray) -> np.ndarray:
    var = float(w @ cov @ w)
    return w * (cov @ w) / var if var > 0 else np.zeros_like(w)


def _usable(v) -> bool:
    return v is not None and math.isfinite(v) and v > 0


def optimise(closes: dict[str, pd.Series], vols: dict[str, float], symbols: dict[str, str], limits: RiskLimits,
             policy: PortfolioPolicy, staged: set[str] = frozenset()) -> tuple[dict[str, float], dict]:
    """Strategy weights (fractions of equity) and a report. `staged`: strategy ids trading at a reduced stage."""
    budgets = {k: (policy.challenger_stage_fraction if k in staged else 1.0) for k in symbols}
    report: dict = {"policy_version": policy.version, "budgets": budgets, "staged": sorted(staged & set(symbols))}

    def fallback(reason: str) -> tuple[dict[str, float], dict]:
        w = inverse_vol_weights(vols, symbols, limits)
        # staged capital also holds in the fallback: a challenger never gets more than its stage fraction of the
        # allocation a full strategy on the same symbol would get
        for k in w:
            if k in staged:
                w[k] *= policy.challenger_stage_fraction
        return w, {**report, "method_used": "inverse_volatility", "fallback_reason": reason}

    if policy.method == "inverse_volatility":
        return fallback("policy method inverse_volatility")
    if staged & set(symbols):   # absolute bound: never more than the stage fraction of the unstaged weight
        full, _ = optimise(closes, vols, symbols, limits, policy)
        w, out_report = _optimise(closes, vols, symbols, limits, policy, budgets, report, fallback)
        return {k: (min(x, policy.challenger_stage_fraction * full[k]) if k in staged else x)
                for k, x in w.items()}, out_report
    return _optimise(closes, vols, symbols, limits, policy, budgets, report, fallback)


def _optimise(closes, vols, symbols, limits, policy, budgets, report, fallback):
    syms = sorted({s for k, s in symbols.items() if k in vols and _usable(vols[k])})
    if not syms:
        return {k: 0.0 for k in symbols}, {**report, "method_used": "none", "fallback_reason": "no usable data"}
    rets = daily_symbol_returns({s: closes[s] for s in syms if s in closes}, policy.cov_lookback_days)
    if set(rets.columns) != set(syms) or len(rets) < policy.min_overlap_days:
        return fallback(f"{len(rets)} common daily returns < {policy.min_overlap_days}")
    rets = rets[syms]
    cov = shrunk_covariance(rets, policy.shrinkage)
    if not np.all(np.isfinite(cov)) or np.min(np.linalg.eigvalsh(cov)) <= 0:
        return fallback("covariance not finite or not positive definite")
    sym_budget = np.array([sum(budgets[k] for k in symbols if symbols[k] == s and k in vols and _usable(vols[k]))
                           for s in syms])
    sw = risk_budget_solution(cov, sym_budget, policy.max_iterations, policy.tolerance)
    if sw is None:
        return fallback("risk-budget solver did not converge")
    gross = limits.max_aggregate_exposure_pct / 100
    w: dict[str, float] = {k: 0.0 for k in symbols}
    for s, x, bsum in zip(syms, sw, sym_budget, strict=True):
        for k in symbols:
            if symbols[k] == s and k in vols and _usable(vols[k]):
                w[k] = gross * float(x) * budgets[k] / float(bsum)
    capped = apply_caps(w, symbols, limits)
    sym_w = np.array([sum(capped[k] for k in symbols if symbols[k] == s) for s in syms])
    corr = rets.corr().round(4)
    report.update({
        "method_used": "risk_budget", "days": len(rets), "symbols": syms,
        "correlation": {a: {b: float(corr.loc[a, b]) for b in syms} for a in syms},
        "annualised_vol": {s: float(math.sqrt(cov[i, i] * 365)) for i, s in enumerate(syms)},
        "symbol_target_risk_share_at_full_exposure": dict(zip(
            syms, (sym_budget / sym_budget.sum()).round(4).tolist(), strict=True)),
        "symbol_risk_share_at_full_exposure_after_caps": dict(zip(
            syms, risk_contributions(cov, sym_w).round(4).tolist(), strict=True)),
        "portfolio_vol_annualised": float(math.sqrt(max(sym_w @ cov @ sym_w, 0.0) * 365)),
        "gross_after_caps": float(sum(capped.values()))})
    return capped, report
