"""Temporal cross-validation with purging and embargo (López de Prado, AFML ch. 7).

A training sample i is PURGED from a fold when its label interval [t0_i, t1_i] overlaps the test interval, and
samples starting within `embargo` bars after the test interval are EMBARGOED (serial correlation of features)."""
from __future__ import annotations

from collections.abc import Iterator

import numpy as np
import pandas as pd


def _purge(t0: np.ndarray, t1: np.ndarray, test_start, test_end, embargo_end) -> np.ndarray:
    overlaps = (t0 <= test_end) & (t1 >= test_start)
    embargoed = (t0 > test_end) & (t0 <= embargo_end)
    return ~(overlaps | embargoed)


def purged_kfold(t1: pd.Series, n_splits: int = 5, embargo: int = 0) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """Contiguous (unshuffled) folds; training data on both sides of the test fold, purged + embargoed."""
    t0 = t1.index.to_numpy()
    t1v = t1.to_numpy()
    n = len(t1)
    bounds = np.linspace(0, n, n_splits + 1, dtype=int)
    for k in range(n_splits):
        a, b = bounds[k], bounds[k + 1]
        test = np.arange(a, b)
        test_start, test_end = t0[a], t1v[a:b].max()
        emb_end = t0[min(b - 1 + embargo, n - 1)]
        keep = _purge(t0, t1v, test_start, test_end, emb_end if embargo else test_end)
        keep[a:b] = False
        yield np.flatnonzero(keep), test


def purged_walk_forward(t1: pd.Series, n_splits: int = 5, min_train_frac: float = 0.4,
                        embargo: int = 0) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """Expanding window: train strictly before the test fold (purged of labels reaching into it) and test on the
    next contiguous block. Gives genuinely out-of-sample predictions for a trading simulation."""
    t0 = t1.index.to_numpy()
    t1v = t1.to_numpy()
    n = len(t1)
    start = int(n * min_train_frac)
    bounds = np.linspace(start, n, n_splits + 1, dtype=int)
    for k in range(n_splits):
        a, b = bounds[k], bounds[k + 1]
        if b <= a:
            continue
        cut = max(a - embargo, 0)
        train = np.arange(cut)
        train = train[t1v[train] < t0[a]]          # purge labels that end inside the test block
        yield train, np.arange(a, b)
