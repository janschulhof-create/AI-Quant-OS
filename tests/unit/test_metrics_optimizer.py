import numpy as np
import pytest

from aiq.backtesting.metrics import deflated_sharpe, probabilistic_sharpe, sharpe
from aiq.optimization.grid import BudgetExceeded, plateau_select, run_grid


def test_sharpe_basic():
    r = np.array([0.01, -0.005, 0.02, 0.0])
    assert sharpe(r, 1) == pytest.approx(r.mean() / r.std(ddof=1))


def test_deflated_sharpe_penalises_more_trials():
    a = deflated_sharpe(0.08, 730, 0.0, 3.0, n_trials=2, trial_sr_var=0.001)
    b = deflated_sharpe(0.08, 730, 0.0, 3.0, n_trials=500, trial_sr_var=0.001)
    assert a > b and 0 <= b <= 1
    assert probabilistic_sharpe(0.0, 0.0, 100, 0, 3) == pytest.approx(0.5)


def test_plateau_prefers_stable_region_over_isolated_peak():
    grid = {"a": [1, 2, 3, 4, 5]}
    # isolated peak at a=5 next to a cliff at a=4
    scores = {(("a", 1),): 0.2, (("a", 2),): 0.9, (("a", 3),): 1.0, (("a", 4),): -1.0, (("a", 5),): 3.0}
    best, diag = plateau_select(grid, scores)
    assert best == {"a": 2}
    assert diag["best_raw_sharpe"] == 3.0


def test_grid_budget_enforced():
    with pytest.raises(BudgetExceeded):
        run_grid({"a": list(range(10)), "b": list(range(10))}, lambda c: 0.0, budget=50)
