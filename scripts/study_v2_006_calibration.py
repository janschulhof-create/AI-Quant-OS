"""SYNTHETIC calibration of study v2-006: how often does its alpha test find an edge, and how often do all gates pass?

    uv run python scripts/study_v2_006_calibration.py

Reads no market data and no ledger. Numbers quoted in docs/STUDY_PROTOCOL_V2.md section 14.
"""
from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.unit.test_study_factors import CFG6, GATES, factor_panel, ps  # noqa: E402

CASES = {"none": 0.0, "weak": 0.3, "medium": 0.5, "strong": 0.7, "very strong": 0.9}      # yearly Sharpe of every single factor
SEEDS = range(500, 508)
QUICK = CFG6.model_copy(update={"statistics": {**CFG6.statistics, "report_parts": False, "report_alpha_at_costs": []},
                                "cost_stress_multipliers": [2.0]})


def one(job: tuple[str, int]) -> tuple[str, dict]:
    name, seed = job
    return name, ps.evaluate(factor_panel(seed, CASES[name]), QUICK, GATES, 6, 14)["hypotheses"]["accounting_factors"]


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
