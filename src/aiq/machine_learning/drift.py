"""Data-drift monitoring: Population Stability Index per feature against a reference stored with the model.

The reference (quantile bin edges + proportions of the TRAINING features) is saved in the model manifest, so drift
can be checked later without the training data. PSI < 0.1 stable, 0.1-0.25 moderate, > 0.25 significant drift
(conventional thresholds; configurable)."""
from __future__ import annotations

import numpy as np
import pandas as pd

EPS = 1e-4


def reference_profile(X: pd.DataFrame, n_bins: int = 10) -> dict:
    prof = {}
    for c in X.columns:
        v = X[c].dropna().to_numpy(float)
        edges = np.unique(np.quantile(v, np.linspace(0, 1, n_bins + 1)[1:-1]))
        counts = np.bincount(np.searchsorted(edges, v, side="right"), minlength=len(edges) + 1)
        prof[c] = {"edges": edges.tolist(), "props": (counts / counts.sum()).tolist()}
    return prof


def psi(profile: dict, values: np.ndarray) -> float:
    edges = np.asarray(profile["edges"])
    ref = np.asarray(profile["props"])
    v = values[~np.isnan(values)]
    if len(v) == 0:
        return float("nan")
    cur = np.bincount(np.searchsorted(edges, v, side="right"), minlength=len(edges) + 1) / len(v)
    ref, cur = np.clip(ref, EPS, None), np.clip(cur, EPS, None)
    return float(np.sum((cur - ref) * np.log(cur / ref)))


def drift_report(reference: dict, X: pd.DataFrame, warn: float = 0.1, alert: float = 0.25) -> dict:
    per = {c: psi(reference[c], X[c].to_numpy(float)) for c in reference if c in X}
    worst = max((v for v in per.values() if np.isfinite(v)), default=0.0)
    status = "drift" if worst > alert else "warning" if worst > warn else "ok"
    return {"status": status, "max_psi": worst, "n_rows": len(X),
            "drifted": sorted([c for c, v in per.items() if v > alert], key=lambda c: -per[c]),
            "psi": dict(sorted(per.items(), key=lambda x: -x[1]))}
