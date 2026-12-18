"""Monte Carlo operating characteristics of the degradation detector (SIMULATED returns; not trading evidence).

Runs the production functions (`standardise`, `cusum_path`, `cusum_threshold`) of src/aiq/monitoring/degradation.py
under config/degradation.yaml on simulated daily returns: Gaussian iid, Student-t(3) iid and Gaussian AR(1) 0.2.
Reports P(alarm within 1 / 2 years) when the edge is intact (false alarm) and when it is gone (detection).

    uv run python scripts/degradation_power.py [--runs 300] [--seed 0]
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np

from aiq.monitoring.degradation import cusum_path, cusum_threshold, load_config, standardise

ROOT = Path(__file__).resolve().parents[1]


def simulate(kind: str, sharpe: float, n: int, rng) -> np.ndarray:
    vol = 0.02
    mu = sharpe / math.sqrt(365) * vol
    if kind == "t3":
        e = rng.standard_t(3, n) / math.sqrt(3.0)          # unit variance
    elif kind == "ar02":
        e = np.empty(n)
        prev = 0.0
        for i, x in enumerate(rng.normal(size=n) * math.sqrt(1 - 0.04)):
            prev = 0.2 * prev + x
            e[i] = prev
    else:
        e = rng.normal(size=n)
    return mu + vol * e


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=300)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    p = load_config(ROOT / "config").detection
    rng = np.random.default_rng(a.seed)
    rows = []
    for validated in (1.0, 2.0):
        mu0 = validated * p.expected_sharpe_haircut / math.sqrt(365)
        k = (mu0 - p.degraded_sharpe / math.sqrt(365)) / 2
        h = cusum_threshold(k, p.target_false_alarm_days)
        for kind in ("gauss", "t3", "ar02"):
            for label, true_sr in (("edge_intact", validated * p.expected_sharpe_haircut), ("edge_lost", 0.0)):
                hits1 = hits2 = 0
                for _ in range(a.runs):
                    d = simulate(kind, true_sr, p.burn_in_days + 730, rng)
                    path = cusum_path(standardise(d, p.burn_in_days, p.z_clip), mu0, k)
                    hits1 += bool((path[:365] >= h).any())
                    hits2 += bool((path >= h).any())
                rows.append({"validated_sharpe": validated, "returns": kind, "case": label, "h": round(h, 2),
                             "p_alarm_1y": hits1 / a.runs, "p_alarm_2y": hits2 / a.runs})
    print(json.dumps({"simulated": True, "runs": a.runs, "seed": a.seed, "protocol": p.model_dump(),
                      "results": rows}, indent=2))


if __name__ == "__main__":
    main()
