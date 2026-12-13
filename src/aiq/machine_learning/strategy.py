"""Adapter: a trained classifier (or the causal HMM) as a standard long-only `Strategy`.

Exposure is 1 after P(up) rises above `entry` and returns to 0 when it falls below `exit` (hysteresis limits
turnover). The fitted model is bound after construction; `model_version` (content hash) is a parameter so the
strategy's config hash identifies the exact model. Passes `check_lookahead` because features are causal and the
model parameters are fixed."""
from __future__ import annotations

from typing import Any, ClassVar

import numpy as np
import pandas as pd

from ..strategies.base import Strategy
from ..strategies.indicators import stateful_long
from .features import build_features


class MLSignalStrategy(Strategy):
    name = "ml_signal"
    family = "machine_learning"
    rationale = "Supervised probability of a positive net forward return from causal price/volume features."
    known_weaknesses: ClassVar[list[str]] = [
        "non-stationary crypto returns: relationships learned on 2018-2022 may not persist",
        "low signal-to-noise; probabilities cluster near the base rate",
        "feature set limited to OHLCV-derived inputs"]
    source = "AIQ §9 ML baselines"
    default_params: ClassVar[dict[str, Any]] = {"model_version": "", "family": "", "entry": 0.55, "exit": 0.50}
    param_grid: ClassVar[dict[str, list[Any]]] = {}

    def validate_params(self) -> None:
        if not 0 <= self.params["exit"] <= self.params["entry"] <= 1:
            raise ValueError("need 0 <= exit <= entry <= 1")
        self._model = None
        self._columns: list[str] = []

    def bind(self, model, columns: list[str]) -> MLSignalStrategy:
        self._model, self._columns = model, list(columns)
        return self

    @property
    def warmup(self) -> int:
        return 250

    def probabilities(self, df: pd.DataFrame) -> pd.Series:
        if self._model is None:
            raise RuntimeError("no model bound: fail closed")
        X = build_features(df)
        if self.params["family"] == "hmm":
            X = X.dropna(subset=self._columns)
            return self._model.p_best(X).reindex(df.index)
        X = X[self._columns]
        ok = X.notna().all(axis=1).to_numpy()
        p = np.full(len(X), np.nan)
        if ok.any():
            p[ok] = self._model.predict_proba(X[ok])[:, 1]
        return pd.Series(p, index=df.index)

    def _exposure(self, df: pd.DataFrame) -> pd.Series:
        p = self.probabilities(df)
        return stateful_long(p > self.params["entry"], p < self.params["exit"])
