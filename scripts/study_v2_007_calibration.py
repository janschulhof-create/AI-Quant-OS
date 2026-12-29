"""SYNTHETIC calibration of study v2-007: how often does its alpha test find an edge, and how often do all gates pass?

    uv run python scripts/study_v2_007_calibration.py

Reads no market data and no ledger. Numbers quoted in docs/STUDY_PROTOCOL_V2.md section 15.
"""
from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.unit.test_study_currencies import CFG7, GATES, currency_panel, ps  # noqa: E402

CASES = {"none": 0.0, "weak": 0.15, "medium": 0.3, "strong": 0.45, "very strong": 0.6}  # yearly Sharpe of the cheapest currency
SEEDS = range(500, 508)
QUICK = CFG7.model_copy(update={"statistics": {**CFG7.statistics, "report_alpha_at_costs": []},
                                "cost_stress_multipliers": [2.0]})


def one(job: tuple[str, int]) -> tuple[str, dict]:
    name, seed = job
    return name, ps.evaluate(currency_panel(seed, CASES[name]), QUICK, GATES, 7, 15)["hypotheses"]["currency_value"]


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
