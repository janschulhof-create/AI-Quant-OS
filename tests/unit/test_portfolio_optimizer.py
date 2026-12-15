"""Portfolio optimisation: risk budgets, staged challengers, caps, fallback. SYNTHETIC data only."""
from __future__ import annotations

import numpy as np
import pandas as pd

from aiq.config import load_yaml
from aiq.portfolio.optimizer import PortfolioPolicy, optimise, risk_budget_solution, risk_contributions
from aiq.risk.engine import RiskLimits
from tests.conftest import REPO

LIMITS = RiskLimits(**load_yaml(REPO / "config" / "risk" / "limits.v1.yaml"))
POLICY = PortfolioPolicy(**load_yaml(REPO / "config" / "portfolio.yaml"))


def _closes(days=300, vols=(0.02, 0.04), rho=0.6, seed=1):
    """SYNTHETIC correlated daily closes for BTCUSDT / ETHUSDT."""
    rng = np.random.default_rng(seed)
    z = rng.standard_normal((days, 2))
    z[:, 1] = rho * z[:, 0] + np.sqrt(1 - rho ** 2) * z[:, 1]
    idx = pd.date_range("2024-01-01", periods=days, freq="1D", tz="UTC")
    return {s: pd.Series(100 * np.exp(np.cumsum(z[:, i] * vols[i])), index=idx)
            for i, s in enumerate(("BTCUSDT", "ETHUSDT"))}


def test_solver_equalises_risk_contributions_for_equal_budgets():
    cov = np.array([[0.04, 0.012], [0.012, 0.09]])
    w = risk_budget_solution(cov, np.array([1.0, 1.0]), 2000, 1e-10)
    assert w is not None and abs(w.sum() - 1) < 1e-9
    assert np.allclose(risk_contributions(cov, w), [0.5, 0.5], atol=1e-6)
    w2 = risk_budget_solution(cov, np.array([1.0, 3.0]), 2000, 1e-10)
    assert np.allclose(risk_contributions(cov, w2), [0.25, 0.75], atol=1e-6)


def test_lower_risk_symbol_gets_more_capital_and_caps_hold():
    w, rep = optimise(_closes(), {"a": 0.4, "b": 0.8}, {"a": "BTCUSDT", "b": "ETHUSDT"}, LIMITS, POLICY)
    assert rep["method_used"] == "risk_budget" and w["a"] > w["b"] > 0
    assert w["a"] <= LIMITS.max_position_pct / 100 + 1e-12
    assert w["a"] + w["b"] <= LIMITS.max_correlated_exposure_pct / 100 + 1e-12
    assert 0.3 < rep["correlation"]["BTCUSDT"]["ETHUSDT"] < 0.9          # synthetic rho 0.6 recovered


def test_challenger_in_contest_trades_with_staged_capital():
    syms = {"champ": "BTCUSDT", "chal": "BTCUSDT"}
    w, rep = optimise(_closes(), {"champ": 0.4, "chal": 0.4}, syms, LIMITS, POLICY, staged={"chal"})
    assert rep["staged"] == ["chal"]
    w_full, _ = optimise(_closes(), {"champ": 0.4, "chal": 0.4}, syms, LIMITS, POLICY)
    # both bounds hold: relative risk budget and the absolute stage of its unstaged weight
    assert 0 < w["chal"] <= POLICY.challenger_stage_fraction * w["champ"] + 1e-12
    assert w["chal"] <= POLICY.challenger_stage_fraction * w_full["chal"] + 1e-12
    assert w["champ"] + w["chal"] <= LIMITS.max_position_pct / 100 + 1e-12
    assert w["chal"] < w_full["chal"]                                    # after winning: full budget


def test_short_history_falls_back_to_inverse_volatility_and_keeps_the_stage():
    w, rep = optimise(_closes(days=30), {"a": 0.4, "b": 0.8}, {"a": "BTCUSDT", "b": "ETHUSDT"}, LIMITS, POLICY,
                      staged={"b"})
    assert rep["method_used"] == "inverse_volatility" and "common daily returns" in rep["fallback_reason"]
    w_full, _ = optimise(_closes(days=30), {"a": 0.4, "b": 0.8}, {"a": "BTCUSDT", "b": "ETHUSDT"}, LIMITS, POLICY)
    assert abs(w["b"] - w_full["b"] * POLICY.challenger_stage_fraction) < 1e-12


def test_no_usable_volatility_means_no_allocation():
    w, rep = optimise(_closes(), {"a": float("nan")}, {"a": "BTCUSDT"}, LIMITS, POLICY)
    assert w == {"a": 0.0} and rep["method_used"] == "none"


def test_stage_is_absolute_even_for_a_lone_or_only_usable_challenger():
    c = _closes()
    alone, _ = optimise(c, {"x": 0.5}, {"x": "ETHUSDT"}, LIMITS, POLICY, staged={"x"})
    full, _ = optimise(c, {"x": 0.5}, {"x": "ETHUSDT"}, LIMITS, POLICY)
    assert abs(alone["x"] - POLICY.challenger_stage_fraction * full["x"]) < 1e-12 and alone["x"] > 0
    w, _ = optimise(c, {"a": float("nan"), "x": 0.5}, {"a": "BTCUSDT", "x": "ETHUSDT"}, LIMITS, POLICY, staged={"x"})
    assert w["a"] == 0.0 and w["x"] <= POLICY.challenger_stage_fraction * full["x"] + 1e-12


def test_zero_volatility_strategy_gets_nothing_on_both_paths():
    w, rep = optimise(_closes(), {"a": 0.0, "b": 0.8}, {"a": "BTCUSDT", "b": "ETHUSDT"}, LIMITS, POLICY)
    assert rep["method_used"] == "risk_budget" and w["a"] == 0.0 and w["b"] > 0


def test_policy_rejects_overlap_longer_than_lookback():
    import pytest
    with pytest.raises(ValueError):
        PortfolioPolicy(**{**POLICY.model_dump(), "min_overlap_days": 400, "cov_lookback_days": 200})
