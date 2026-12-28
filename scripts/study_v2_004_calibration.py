"""SYNTHETIC calibration of study v2-004: how often does its alpha test find an edge, and how often do all gates pass?

    uv run python scripts/study_v2_004_calibration.py

Reads no market data and no ledger. Numbers quoted in docs/STUDY_PROTOCOL_V2.md section 11.
"""
from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.unit.test_study_v2 import CFG4, GATES, ps, region_panel  # noqa: E402

CASES = {"none": {}, "none, 30 % late": {"stale": 0.3}, "edge 0.02": {"edge": 0.02}, "edge 0.03": {"edge": 0.03},
         "edge 0.05": {"edge": 0.05}, "edge 0.08": {"edge": 0.08}}
SEEDS = range(300, 316)


def one(job: tuple[str, int]) -> tuple[str, dict]:
    name, seed = job
    return name, ps.evaluate(region_panel(seed=seed, **CASES[name]), CFG4, GATES, 4, 12)["hypotheses"]["xs_momentum"]


def main() -> None:
    with ProcessPoolExecutor() as ex:
        results = list(ex.map(one, [(name, seed) for name in CASES for seed in SEEDS]))
    for name in CASES:
        rows = [v for n, v in results if n == name]
        print(f"{name:16s} mean Sharpe {np.mean([v['metrics']['gate_sharpe'] for v in rows]):.2f}  "
              f"mean alpha {np.mean([v['alpha']['alpha_ann'] for v in rows]):.3f}  "
              f"mean t {np.mean([v['alpha']['t'] for v in rows]):.2f}  "
              f"alpha found {sum(v['hard_gates']['alpha_after_market'] for v in rows)} of {len(rows)}  "
              f"all gates {sum(not v['failed_hard'] for v in rows)} of {len(rows)}")


if __name__ == "__main__":
    main()
