"""Budgeted grid search on authorised (development) data with plateau-based selection.

Every configuration is recorded (including failures). Selection prefers stable parameter regions:
each config is scored by 0.5 * median + 0.5 * minimum Sharpe of itself and its immediate grid neighbours,
which rewards broad plateaus and penalises peaks next to cliffs (and edge points with few neighbours)."""
from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

import numpy as np


class BudgetExceeded(RuntimeError):
    pass


def expand_grid(grid: dict[str, list[Any]]) -> list[dict[str, Any]]:
    keys = list(grid)
    return [dict(zip(keys, vals, strict=False)) for vals in itertools.product(*(grid[k] for k in keys))]


def neighbours(cfg: dict, grid: dict[str, list[Any]], evaluated: dict[tuple, float]) -> list[float]:
    out = []
    for other_key, score in evaluated.items():
        other = dict(other_key)
        if all(abs(grid[k].index(other[k]) - grid[k].index(cfg[k])) <= 1 for k in grid):
            out.append(score)
    return out


def plateau_select(grid: dict[str, list[Any]], scores: dict[tuple, float]) -> tuple[dict, dict]:
    """scores: {tuple(sorted(cfg.items())): sharpe}. Returns (best_cfg, diagnostics)."""
    if not scores:
        raise ValueError("no valid configurations evaluated")
    plateau = {}
    for key in scores:
        nb = neighbours(dict(key), grid, scores)
        plateau[key] = (0.5 * float(np.median(nb)) + 0.5 * float(np.min(nb)), float(np.mean([s > 0 for s in nb])), len(nb))
    best = max(plateau, key=lambda k: (plateau[k][0], scores[k]))
    return dict(best), {
        "plateau_score": plateau[best][0], "neighbour_positive_share": plateau[best][1],
        "neighbours": plateau[best][2], "selected_raw_sharpe": scores[best],
        "best_raw_sharpe": max(scores.values()), "grid_positive_share": float(np.mean([s > 0 for s in scores.values()])),
        "n_configs": len(scores),
    }


def run_grid(grid: dict[str, list[Any]], evaluate: Callable[[dict], float | None], budget: int) -> tuple[dict, dict, dict]:
    cfgs = expand_grid(grid) if grid else [{}]
    if len(cfgs) > budget:
        raise BudgetExceeded(f"grid of {len(cfgs)} exceeds budget {budget}")
    scores: dict[tuple, float] = {}
    for cfg in cfgs:
        s = evaluate(cfg)  # returns None for invalid configs (recorded by caller)
        if s is not None:
            scores[tuple(sorted(cfg.items()))] = s
    if not grid:
        return {}, {"n_configs": 1, "neighbour_positive_share": 1.0 if next(iter(scores.values()), 0) > 0 else 0.0}, scores
    best, diag = plateau_select({k: grid[k] for k in sorted(grid)}, scores)
    return best, diag, scores
