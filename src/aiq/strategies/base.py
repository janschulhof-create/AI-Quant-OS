"""Standardized strategy interface.

A strategy maps OHLCV history to a TARGET EXPOSURE in [0, 1] (fraction of equity held long) decided at the
CLOSE of each bar. The backtester executes changes no earlier than the next bar's open. Strategies are pure,
deterministic functions of their parameters and input data. Long-only spot: no leverage, no shorts.
"""
from __future__ import annotations

import hashlib
import inspect
import json
from abc import ABC, abstractmethod
from typing import Any, ClassVar

import pandas as pd


class Strategy(ABC):
    name: ClassVar[str]
    family: ClassVar[str]
    rationale: ClassVar[str]
    known_weaknesses: ClassVar[list[str]]
    source: ClassVar[str]
    default_params: ClassVar[dict[str, Any]]
    param_grid: ClassVar[dict[str, list[Any]]]

    def __init__(self, **params: Any) -> None:
        unknown = set(params) - set(self.default_params)
        if unknown:
            raise ValueError(f"{self.name}: unknown params {unknown}")
        self.params = {**self.default_params, **params}
        self.validate_params()

    def validate_params(self) -> None:  # noqa: B027 - optional hook, override for constraints
        pass

    @abstractmethod
    def _exposure(self, df: pd.DataFrame) -> pd.Series: ...

    def target_exposure(self, df: pd.DataFrame) -> pd.Series:
        out = self._exposure(df).reindex(df.index).fillna(0.0).clip(0.0, 1.0)
        return out.astype(float)

    @property
    def warmup(self) -> int:
        return max([v for v in self.params.values() if isinstance(v, int) and not isinstance(v, bool)] or [1])

    @classmethod
    def code_hash(cls) -> str:
        return hashlib.sha256(inspect.getsource(cls).encode()).hexdigest()[:16]

    def config_hash(self) -> str:
        blob = json.dumps({"name": self.name, "code": self.code_hash(), "params": self.params}, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]
