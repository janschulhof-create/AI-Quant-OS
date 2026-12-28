"""SYNTHETIC calibration of study v2-002: how often do its gates pass panels without and with a planted edge?

    uv run python scripts/study_v2_002_calibration.py

Reads no market data and no ledger. Numbers quoted in docs/STUDY_PROTOCOL_V2.md section 9.
"""
from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.unit.test_study_v2 import CFG2, GATES, extras_panel, ps  # noqa: E402

EDGES = {"none": (0.0, range(100, 116)), "weak": (0.0010, range(200, 208)), "medium": (0.0015, range(208, 216)),
         "strong": (0.0020, range(216, 224))}


def one(job: tuple[str, float, int]) -> tuple[str, dict]:
    name, edge, seed = job
    panel = extras_panel(n=60, seed=seed, flow_edge=edge, funding_edge=edge)
    return name, ps.evaluate(panel, CFG2, GATES, 2, 9)["hypotheses"]


def main() -> None:
    jobs = [(name, edge, seed) for name, (edge, seeds) in EDGES.items() for seed in seeds]
    with ProcessPoolExecutor() as ex:
        results = list(ex.map(one, jobs))
    for name in EDGES:
        rows = [(k, v) for n, h in results if n == name for k, v in h.items() if name == "none" or k != "uncrowded_market"]
        sharpes = [v["metrics"]["sharpe"] for k, v in rows if k != "uncrowded_market"]
        print(f"{name:7s} mean Sharpe {np.mean(sharpes):.2f}  passed {sum(not v['failed_hard'] for _, v in rows)} of {len(rows)}")


if __name__ == "__main__":
    main()
