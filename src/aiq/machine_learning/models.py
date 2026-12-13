"""Model factories for the §9 baselines. All models are deterministic given `seed` (single-threaded where the
library's multithreading could change results). Preprocessing lives inside the estimator so it is fitted on the
training rows of each fold only."""
from __future__ import annotations

import itertools
import random
from typing import Any

from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

FAMILIES = ("logistic", "random_forest", "lightgbm", "xgboost")
# Complexity order: a model must beat every simpler family to show incremental value (§9).
SIMPLER = {"logistic": [], "random_forest": ["logistic"], "lightgbm": ["logistic"], "xgboost": ["logistic"]}


def make_model(family: str, params: dict[str, Any], seed: int = 7):
    if family == "logistic":
        return Pipeline([("scale", StandardScaler()),
                         ("clf", LogisticRegression(alpha=params.get("alpha", 1.0), max_iter=2000))])
    if family == "random_forest":
        return RandomForestClassifier(n_estimators=params.get("n_estimators", 300), max_depth=params.get("max_depth"),
                                      min_samples_leaf=params.get("min_samples_leaf", 50),
                                      max_features=params.get("max_features", "sqrt"), random_state=seed, n_jobs=1)
    if family == "lightgbm":
        from lightgbm import LGBMClassifier
        return LGBMClassifier(n_estimators=params.get("n_estimators", 200),
                              learning_rate=params.get("learning_rate", 0.03), num_leaves=params.get("num_leaves", 15),
                              min_child_samples=params.get("min_child_samples", 100),
                              subsample=params.get("subsample", 0.8), subsample_freq=1,
                              colsample_bytree=params.get("colsample_bytree", 0.8),
                              reg_lambda=params.get("reg_lambda", 1.0), random_state=seed, n_jobs=1,
                              deterministic=True, force_col_wise=True, verbose=-1)
    if family == "xgboost":
        from xgboost import XGBClassifier
        return XGBClassifier(n_estimators=params.get("n_estimators", 200), max_depth=params.get("max_depth", 3),
                             learning_rate=params.get("learning_rate", 0.03), subsample=params.get("subsample", 0.8),
                             colsample_bytree=params.get("colsample_bytree", 0.8),
                             reg_lambda=params.get("reg_lambda", 1.0), min_child_weight=params.get("min_child_weight", 5),
                             random_state=seed, n_jobs=1, tree_method="hist", eval_metric="logloss")
    raise ValueError(f"unknown model family {family!r}")


def sample_configs(space: dict[str, list[Any]], budget: int, seed: int) -> list[dict[str, Any]]:
    """Bounded hyperparameter search: the full grid if it fits the budget, else a seeded random subset.
    The budget is a hard cap; every evaluated config is ledgered by the caller."""
    keys = sorted(space)
    grid = [dict(zip(keys, vals, strict=True)) for vals in itertools.product(*(space[k] for k in keys))]
    if len(grid) <= budget:
        return grid
    return random.Random(seed).sample(grid, budget)


def importances(model, feature_names: list[str]) -> dict[str, float]:
    """Native importances: |standardised coefficient| for logistic regression, impurity/gain for trees."""
    est = model.named_steps["clf"] if isinstance(model, Pipeline) else model
    if hasattr(est, "coef_"):
        vals = abs(est.coef_[0])
    else:
        vals = est.feature_importances_
    tot = float(sum(vals)) or 1.0
    return {f: float(v) / tot for f, v in sorted(zip(feature_names, vals, strict=True), key=lambda x: -x[1])}
