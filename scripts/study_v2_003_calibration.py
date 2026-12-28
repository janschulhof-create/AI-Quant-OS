"""SYNTHETIC calibration of study v2-003: how often do its gates pass panels without and with a planted edge?

    uv run python scripts/study_v2_003_calibration.py

Reads no market data and no ledger. Numbers quoted in docs/STUDY_PROTOCOL_V2.md section 10.
"""
from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.unit.test_study_v2 import CFG3, GATES, industry_panel, ps  # noqa: E402

EDGES = {"none": (0.0, range(100, 108)), "weak": (0.03, range(200, 204)), "medium": (0.05, range(200, 204)),
         "strong": (0.08, range(200, 204))}


def one(job: tuple[str, float, int]) -> tuple[str, dict]:
    name, edge, seed = job
    return name, ps.evaluate(industry_panel(seed=seed, edge=edge), CFG3, GATES, 3, 12)["hypotheses"]


def main() -> None:
    jobs = [(name, edge, seed) for name, (edge, seeds) in EDGES.items() for seed in seeds]
    with ProcessPoolExecutor() as ex:
        results = list(ex.map(one, jobs))
    for name in EDGES:
        for hyp in (h.id for h in CFG3.hypotheses):
            rows = [h[hyp] for n, h in results if n == name]
            print(f"{name:7s} {hyp:17s} mean Sharpe {np.mean([v['metrics']['sharpe'] for v in rows]):.2f}  "
                  f"passed {sum(not v['failed_hard'] for v in rows)} of {len(rows)}")


if __name__ == "__main__":
    main()
