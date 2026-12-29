"""SYNTHETIC calibration of study v2-005: how often does its alpha test find an edge, and how often do all gates pass?

    uv run python scripts/study_v2_005_calibration.py

Reads no market data and no ledger. Numbers quoted in docs/STUDY_PROTOCOL_V2.md section 13.
"""
from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.unit.test_study_futures import CFG5, GATES, futures_panel, ps  # noqa: E402

CASES = {"none": (0, 0), "weak": (0.15, 0.1), "medium": (0.25, 0.15), "strong": (0.35, 0.2), "very strong": (0.5, 0.3)}
SEEDS = range(500, 508)
QUICK = CFG5.model_copy(update={"statistics": {**CFG5.statistics, "report_parts": False, "report_alpha_at_costs": []},
                                "cost_stress_multipliers": [2.0]})


def one(job: tuple[str, int]) -> tuple[str, dict]:
    name, seed = job
    trend, carry = CASES[name]
    return name, ps.evaluate(futures_panel(seed, trend, carry, quiet=True), QUICK, GATES, 5, 13)["hypotheses"]["trend_carry"]


def main() -> None:
    with ProcessPoolExecutor() as ex:
        results = list(ex.map(one, [(name, seed) for name in CASES for seed in SEEDS]))
    for name in CASES:
        rows = [v for n, v in results if n == name]
        print(f"{name:12s} mean Sharpe {np.mean([v['metrics']['gate_sharpe'] for v in rows]):.2f}  "
              f"mean t {np.mean([v['alpha']['t'] for v in rows]):.2f}  "
              f"alpha found {sum(v['hard_gates']['alpha_after_market'] for v in rows)} of {len(rows)}  "
              f"all gates {sum(not v['failed_hard'] for v in rows)} of {len(rows)}  "
              f"failed {sorted({g for v in rows for g in v['failed_hard']})}")


if __name__ == "__main__":
    main()
