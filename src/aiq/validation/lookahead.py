"""Look-ahead bias detection by prefix invariance.

A causal strategy's decision at bar t must not change when bars after t are removed. We recompute
exposures on several truncated histories and compare them with the full-history exposures."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..strategies.base import Strategy


def check_lookahead(strategy: Strategy, df: pd.DataFrame, n_cuts: int = 6, seed: int = 11) -> dict:
    rng = np.random.default_rng(seed)
    lo = max(20, min(strategy.warmup + 10, len(df) // 2))
    cuts = sorted(set(rng.integers(lo, len(df) - 1, n_cuts).tolist())) if len(df) > lo + 2 else []
    # shortest history first, the full one last: no evaluation runs after one that has already seen later bars
    parts = {cut: strategy.target_exposure(df.iloc[:cut]) for cut in cuts}
    full = strategy.target_exposure(df)
    violations = []
    for cut in cuts:
        diff = (parts[cut] - full.iloc[:cut]).abs()
        if (diff > 1e-12).any():
            violations.append({"cut": str(df.index[cut - 1]), "first_diff": str(diff[diff > 1e-12].index[0]),
                               "n_diff": int((diff > 1e-12).sum())})
    return {"passed": not violations and bool(cuts), "cuts_tested": len(cuts), "violations": violations}
