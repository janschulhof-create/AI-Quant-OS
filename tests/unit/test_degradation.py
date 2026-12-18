"""Strategy degradation detection (SYNTHETIC data and simulated returns: software tests, not trading evidence)."""
from __future__ import annotations

import math
import shutil
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest
import yaml

from aiq.backtesting.costs import CostModel
from aiq.monitoring.degradation import (
    DEGRADED,
    ERROR,
    INSUFFICIENT_DATA,
    NO_REFERENCE,
    OK,
    DegradationCheckRow,
    DegradationConfig,
    DegradationMonitor,
    DegradationReferenceRow,
    cusum_path,
    cusum_threshold,
    latest_checks,
    siegmund_arl,
    standardise,
)
from aiq.registry.db import Base, make_session_factory
from tests.conftest import REPO, synthetic_ohlcv

COSTS = CostModel(fee_bps=10, half_spread_bps=2, slippage_bps=3)


class AlwaysLong:
    """Stub strategy: fully invested on every bar (makes forward returns = market returns minus costs)."""
    def target_exposure(self, df: pd.DataFrame) -> pd.Series:
        return pd.Series(1.0, index=df.index)


@pytest.fixture
def mon(tmp_path):
    import aiq.research.loop  # noqa: F401  (CandidateRow table)
    cfg = tmp_path / "config"
    shutil.copytree(REPO / "config", cfg)
    sf = make_session_factory(f"sqlite:///{tmp_path / 'd.db'}")
    Base.metadata.create_all(sf.kw["bind"])
    return DegradationMonitor(sf, cfg, COSTS), sf, cfg


def _approve(sf, sid, oos_sharpe=2.0):
    from aiq.research.loop import CandidateRow
    with sf.begin() as s:
        s.add(CandidateRow(fingerprint=sid, strategy_id=sid, origin="generator", spec={}, status="EVALUATED",
                           verdict="APPROVED_FOR_PAPER", metrics={"oos_sharpe": oos_sharpe}))


def _market(drift, n=900, seed=5):
    return synthetic_ohlcv(n=n, seed=seed, freq="1D", start="2021-01-01", drift=drift, vol=0.02)   # SYNTHETIC


def _check(m, df, sid="s1", start_i=100, end_i=None):
    end_i = len(df) if end_i is None else end_i
    start = df.index[start_i].to_pydatetime()
    now = (df.index[end_i - 1] + pd.Timedelta("1D") + timedelta(minutes=1)).to_pydatetime()
    return m.check(sid, "cfg", start, AlwaysLong(), df[df.index < df.index[end_i - 1] + pd.Timedelta("1D")], now)


def test_threshold_reaches_the_target_false_alarm_run_length():
    for k in (0.01, 0.026, 0.08):
        h = cusum_threshold(k, 1825)
        assert siegmund_arl(k, h) == pytest.approx(1825, rel=1e-6)
        assert cusum_threshold(k, 3650) > h            # longer run length -> higher threshold


def test_siegmund_approximation_matches_monte_carlo():
    """In-control CUSUM run length vs simulation (SIMULATED Gaussian data): within 15 % of the approximation."""
    rng = np.random.default_rng(0)
    k = 0.25
    h = cusum_threshold(k, 200)
    runs = []
    for _ in range(400):
        c, t = 0.0, 0
        while c < h:
            c = max(0.0, c + rng.normal() - k)
            t += 1
        runs.append(t)
    assert np.mean(runs) == pytest.approx(200, rel=0.15)


def test_standardisation_is_causal_and_clipped():
    rng = np.random.default_rng(1)
    x = rng.normal(0, 0.02, 120)
    z = standardise(x, 30, 4.0)
    y = x.copy()
    y[100:] = -5.0                      # a future crash never changes earlier z-scores
    zy = standardise(y, 30, 4.0)
    assert np.allclose(z[:70], zy[:70]) and zy[70:].min() >= -4.0 and len(z) == 90
    flat = np.zeros(40)
    flat[35] = -0.01                    # first move after a flat start: maximal loss score, not a division by zero
    assert standardise(flat, 30, 4.0)[5] == -4.0


def test_cusum_rises_only_on_underperformance():
    mu0, k = 0.05, 0.025
    assert cusum_path(np.full(300, mu0), mu0, k).max() == 0.0          # as expected -> never accumulates
    assert cusum_path(np.full(300, 0.0), mu0, k)[-1] == pytest.approx(300 * (mu0 - k))


def test_lost_edge_is_detected_and_a_working_edge_is_not(mon):
    m, sf, _ = mon
    _approve(sf, "s1"), _approve(sf, "s2")
    bad = _check(m, _market(-0.003), "s1")       # SYNTHETIC persistent losses after the freeze
    assert bad["status"] == DEGRADED and bad["max_statistic"] >= bad["threshold"]
    assert bad["first_alarm_day"] is not None and "CUSUM" in bad["reason"]
    good = _check(m, _market(0.003), "s2")       # SYNTHETIC persistent gains
    assert good["status"] == OK and good["max_statistic"] < good["threshold"]


def test_alarm_is_the_first_crossing_and_stays_raised(mon):
    m, sf, _ = mon
    _approve(sf, "s1")
    df = pd.concat([_market(-0.004, n=400), _market(0.004, n=600, seed=9)])
    df.index = pd.date_range("2021-01-01", periods=len(df), freq="1D", tz="UTC", name="ts")
    out = _check(m, df, "s1")
    # later recovery lowers the current statistic but the recorded alarm (max over the path) remains
    assert out["status"] == DEGRADED and out["statistic"] < out["max_statistic"]


def test_burn_in_and_missing_reference(mon):
    m, sf, _ = mon
    _approve(sf, "s1")
    assert _check(m, _market(-0.003), "s1", end_i=120)["status"] == INSUFFICIENT_DATA
    assert _check(m, _market(-0.003), "unknown")["status"] == NO_REFERENCE      # no approved candidate
    _approve(sf, "weak", oos_sharpe=-0.2)          # expected Sharpe not above the lost-edge hypothesis
    assert _check(m, _market(-0.003), "weak")["status"] == NO_REFERENCE


def test_reference_is_frozen_and_records_are_append_only(mon):
    m, sf, cfg = mon
    _approve(sf, "s1")
    first = _check(m, _market(0.001), "s1")
    y = yaml.safe_load((cfg / "degradation.yaml").read_text())
    y["detection"]["target_false_alarm_days"] = 400          # a later edit never moves an existing reference
    (cfg / "degradation.yaml").write_text(yaml.safe_dump(y))
    again = _check(m, _market(0.001), "s1")
    assert again["threshold"] == first["threshold"] and again["reference"] == first["reference"]
    with sf() as s:
        assert len(list(s.query(DegradationReferenceRow))) == 1
        assert len(list(s.query(DegradationCheckRow))) == 2
    with pytest.raises(PermissionError), sf.begin() as s:
        s.delete(s.query(DegradationCheckRow).first())
    with pytest.raises(PermissionError), sf.begin() as s:
        s.query(DegradationReferenceRow).first().h = 1.0
    assert {r["strategy_id"] for r in latest_checks(sf)} == {"s1"}


def test_invalid_config_is_an_error_not_a_suspension(mon):
    m, sf, cfg = mon
    _approve(sf, "s1")
    (cfg / "degradation.yaml").write_text("version: 1\ndetection: {}\n")
    assert _check(m, _market(-0.003), "s1")["status"] == ERROR
    with pytest.raises(ValueError):
        DegradationConfig(**{**yaml.safe_load((REPO / "config/degradation.yaml").read_text()),
                             "detection": {**yaml.safe_load((REPO / "config/degradation.yaml").read_text())[
                                 "detection"], "degraded_sharpe": 0.8}})


def test_repository_policy_values():
    c = DegradationConfig(**yaml.safe_load((REPO / "config/degradation.yaml").read_text()))
    assert c.detection.degraded_sharpe < c.detection.expected_sharpe_haircut * 1.0
    assert c.detection.target_false_alarm_days >= 1825 and math.isfinite(cusum_threshold(0.02, 1825))
