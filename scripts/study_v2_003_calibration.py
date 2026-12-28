"""SYNTHETIC calibration of study v2-003: how often do its gates pass panels without and with a planted edge?

    uv run python scripts/study_v2_003_calibration.py

Reads no market data and no ledger. Numbers quoted in docs/STUDY_PROTOCOL_V2.md section 10.
"""
from __future__ import annotations

import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.unit.test_study_v2 import CFG3, GATES, industry_panel, ps  # noqa: E402

CASES = {"none": ({}, range(100, 108)), "none, 30 % late": ({"stale": 0.3}, range(100, 108)),
         "weak": ({"edge": 0.03}, range(200, 204)), "medium": ({"edge": 0.05}, range(200, 204)),
         "strong": ({"edge": 0.08}, range(200, 204)), "market trends": ({"trend": 0.10}, range(200, 204))}


def one(job: tuple[str, dict, int]) -> tuple[str, dict]:
    name, kind, seed = job
    return name, ps.evaluate(industry_panel(seed=seed, **kind), CFG3, GATES, 3, 11)["hypotheses"]


def main() -> None:
    jobs = [(name, kind, seed) for name, (kind, seeds) in CASES.items() for seed in seeds]
    with ProcessPoolExecutor() as ex:
        results = list(ex.map(one, jobs))
    for name in CASES:
        for hyp in (h.id for h in CFG3.hypotheses):
            rows = [h[hyp] for n, h in results if n == name]
            fails = Counter(g for v in rows for g in v["failed_hard"])
            print(f"{name:16s} {hyp:17s} mean Sharpe {np.mean([v['metrics']['gate_sharpe'] for v in rows]):.2f}  "
                  f"passed {sum(not v['failed_hard'] for v in rows)} of {len(rows)}  "
                  f"top-5 share {max(v['metrics']['top5_trade_pnl_share'] for v in rows):.2f}  failed: {dict(fails)}")


if __name__ == "__main__":
    main()
