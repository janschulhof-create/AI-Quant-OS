"""Probabilistic-classification diagnostics: discrimination, calibration and importance."""
from __future__ import annotations

import numpy as np
from sklearn.inspection import permutation_importance
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score


def classification_metrics(y: np.ndarray, p: np.ndarray) -> dict:
    y = np.asarray(y, float)
    p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
    base = float(y.mean())
    return {"n": len(y), "base_rate": base,
            "auc": float(roc_auc_score(y, p)) if 0 < base < 1 else float("nan"),
            "log_loss": float(log_loss(y, p, labels=[0, 1])),
            "log_loss_base_rate": float(log_loss(y, np.full_like(p, min(max(base, 1e-6), 1 - 1e-6)), labels=[0, 1])),
            "brier": float(brier_score_loss(y, p)),
            "brier_base_rate": float(np.mean((y - base) ** 2)),
            "accuracy_at_0_5": float(np.mean((p > 0.5) == (y > 0.5)))}


def calibration_table(y: np.ndarray, p: np.ndarray, n_bins: int = 10) -> dict:
    """Reliability diagram (equal-count bins) and expected calibration error."""
    y, p = np.asarray(y, float), np.asarray(p, float)
    order = np.argsort(p)
    bins = np.array_split(order, n_bins)
    rows, ece = [], 0.0
    for b in bins:
        if len(b) == 0:
            continue
        mp, fy = float(p[b].mean()), float(y[b].mean())
        rows.append({"n": len(b), "mean_pred": mp, "observed": fy})
        ece += len(b) / len(p) * abs(mp - fy)
    return {"bins": rows, "ece": float(ece)}


def permutation_importances(model, X, y, seed: int = 7, n_repeats: int = 5) -> dict[str, float]:
    r = permutation_importance(model, X, y, scoring="neg_log_loss", n_repeats=n_repeats, random_state=seed, n_jobs=1)
    return {c: float(v) for c, v in sorted(zip(X.columns, r.importances_mean, strict=True), key=lambda x: -x[1])}
