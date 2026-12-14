"""Paper trading engine end to end on SYNTHETIC data (software test only, not trading evidence).

Covers: forward-only enrolment, next-bar-open fills, risk gating with protective stops, partial fills, stale data,
feed outage, restart without duplicate orders, kill switch modes, reconciliation every step, auditor rules."""
from __future__ import annotations

import pandas as pd
import pytest

from aiq.execution.paper_venue import FaultPlan
from aiq.registry.lifecycle import State
from aiq.risk.engine import Mode
from tests.paper_support import PARAMS, SPEC, bar_close, hourly, make_paper_strategy, stack


def T(x) -> pd.Timestamp:
    t = pd.Timestamp(x)
    return t.tz_localize("UTC") if t.tzinfo is None else t


def _run(p, df, start, end, eps=60):
    reps = []
    for i in range(start, end):
        reps.append(p["engine"].step(bar_close(df, i, eps)))
    return reps


@pytest.fixture
def env(tmp_path):
    df = hourly()
    p = stack(tmp_path, df, faults=FaultPlan())
    sid = make_paper_strategy(p["reg"])
    return p, df, sid


def test_enrolment_requires_paper_trading_state(tmp_path):
    p = stack(tmp_path)
    p["reg"].register_strategy("gen:not-validated", "composed", "x", "t", "t", [])
    with pytest.raises(PermissionError):
        p["engine"].enrol("gen:not-validated", SPEC, PARAMS, bar_close(hourly(), 100))


def test_forward_only_run_fills_next_open_with_stops_and_clean_reconciliation(env):
    p, df, sid = env
    t_enrol = bar_close(df, 99)
    e = p["engine"].enrol(sid, SPEC, PARAMS, t_enrol)
    assert T(e.forward_start) == df.index[100] + pd.Timedelta("1h") or \
        T(e.forward_start) > T(t_enrol)
    reps = _run(p, df, 100, 300)
    assert all(r["reconciliation"]["ok"] for r in reps)
    fills = p["tracker"].fills()
    assert fills, "the synthetic trend strategy should trade"
    fs = T(e.forward_start)
    impact = 5 / 1e4
    for f in fills:
        ts = T(f.ts)
        assert ts >= fs                                   # nothing before forward start
        o = p["service"].order(f.client_order_id)
        assert ts > T(o.decision_ts) - pd.Timedelta("1h")
        if o.type == "MARKET":                            # next bar open +/- impact
            expect = df.loc[ts, "open"] * (1 + impact if f.side == "buy" else 1 - impact)
            assert f.price == pytest.approx(expect)
    # every buy passed the risk engine with a stop, and protective stops exist while a position is held
    buys = [o for o in p["service"].orders() if o.side == "buy"]
    assert all(o.risk.get("approved") for o in buys if o.status not in ("RISK_REJECTED", "PRECHECK_REJECTED"))
    if p["tracker"].book()["positions"]:
        assert p["service"].open_order_for(sid, "BTCUSDT", "STOP_MARKET")
    # portfolio == venue and equity snapshots per step
    assert len(p["tracker"].equity_curve()) == 200


def test_rerunning_a_step_creates_no_duplicate_orders_and_restart_resumes(env, tmp_path):
    p, df, sid = env
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    _run(p, df, 100, 160)
    n_orders = len(p["service"].orders())
    p["engine"].step(bar_close(df, 159))                  # same instant again (e.g. scheduler retry)
    assert len(p["service"].orders()) == n_orders
    # "restart": a fresh stack on the same database continues where the old one stopped
    p2 = stack(tmp_path, df, faults=FaultPlan())
    reps = _run(p2, df, 160, 220)
    assert all(r["reconciliation"]["ok"] for r in reps)
    ids = [o.client_order_id for o in p2["service"].orders()]
    assert len(ids) == len(set(ids))


def test_stale_data_means_no_trade(env):
    p, df, sid = env
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    p["feed"].frames[("BTCUSDT", "1h")] = df.iloc[:151]               # the feed stops delivering after bar 150
    rep = p["engine"].step(bar_close(df, 150, eps_s=3 * 3600))     # last bar closed 3h ago > 1.5 bars
    d = rep["decisions"][sid]
    assert d["action"] == "NO_TRADE" and "stale" in d["reason"]
    assert p["service"].orders() == []


def test_feed_outage_is_no_trade_and_engine_recovers(env):
    p, df, sid = env
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    p["feed"].down = True
    rep = p["engine"].step(bar_close(df, 120))
    assert "unavailable" in rep["no_trade"]["BTCUSDT:1h"] and rep["decisions"] == {}
    p["feed"].down = False
    assert all(r["reconciliation"]["ok"] for r in _run(p, df, 121, 200))


def test_partial_fills_in_engine_and_stale_remainders_cancelled(tmp_path):
    df = hourly(quote_volume=2e5)       # 1% participation = 2,000 USDT per bar: large orders fill partially
    p = stack(tmp_path, df, faults=FaultPlan())
    sid = make_paper_strategy(p["reg"])
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    _run(p, df, 100, 260)
    sts = {o.status for o in p["service"].orders() if o.type == "MARKET"}
    assert "CANCELED" in sts or "PARTIALLY_FILLED" in sts
    assert any(e["kind"] == "canceled" and "stale" in e.get("reason", "") for e in p["service"].events(["canceled"]))
    assert p["service"].reconcile(bar_close(df, 259))["ok"]


def test_kill_switch_flatten_and_cancel(env):
    p, df, sid = env
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    i = 100
    while not p["tracker"].book()["positions"] and i < 380:
        p["engine"].step(bar_close(df, i))
        i += 1
    assert p["tracker"].book()["positions"], "needs a position for this test"
    p["kill"].engage(Mode.FLATTEN, "risk_guardian", "test")
    for j in range(i, i + 3):
        p["engine"].step(bar_close(df, j))
    assert p["tracker"].book()["positions"] == {}
    p["kill"].engage(Mode.CANCEL_AND_HALT, "risk_guardian", "test")
    p["engine"].step(bar_close(df, i + 3))
    assert p["venue"].open_orders() == []
    rep = p["engine"].step(bar_close(df, i + 4))
    assert rep["kill_switch"] == "CANCEL_AND_HALT"
    assert all(o.status != "NEW" for o in p["service"].orders())


def test_auditor_suspends_but_never_promotes(env):
    p, df, sid = env
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    _run(p, df, 100, 300)
    p["auditor"].cfg = {**p["auditor"].cfg, "auditor": {**p["auditor"].cfg["auditor"], "max_shortfall_multiple": -100,
                                                        "min_fills_for_shortfall": 1}}
    rep = p["auditor"].audit(bar_close(df, 299))
    r = rep["strategies"][sid]
    assert r["forward_validation"]["status"] == "INSUFFICIENT_DATA"   # 200 hourly bars << 90 days
    assert r["action"] == "SUSPENDED" and p["reg"].get(sid).state == State.SUSPENDED.value
    assert all(t.to_state != State.LIVE_CANDIDATE.value for t in p["reg"].history(sid))
    # suspended strategy is flattened by the engine
    for j in range(300, 304):
        p["engine"].step(bar_close(df, j))
    assert p["tracker"].book()["strategy_positions"].get(sid, {}).get("BTCUSDT", 0.0) == 0.0


def test_registry_paper_strategies_are_enrolled_automatically(tmp_path):
    from aiq.research.loop import CandidateRow
    df = hourly()
    p = stack(tmp_path, df)
    sid = make_paper_strategy(p["reg"], "gen:auto-enrol")
    with p["sf"].begin() as s:
        s.add(CandidateRow(fingerprint="f" * 64, strategy_id=sid, origin="generator", spec=SPEC, status="EVALUATED",
                           verdict="APPROVED_FOR_PAPER", metrics={"params": PARAMS, "oos_max_dd": -0.2}))
    rep = p["engine"].step(bar_close(df, 120))
    assert rep["enrollments"]["enrolled"] == [sid]
    # the research loop's key (oos_max_dd) reaches the frozen enrolment: the prospective drawdown check is active
    assert p["engine"].enrollments()[0].validation_max_drawdown == -0.2
    p["reg"].transition(sid, State.RETIRED, __import__("aiq.registry.lifecycle", fromlist=["Actor"]).Actor.OWNER, "t")
    rep = p["engine"].step(bar_close(df, 121))
    assert rep["enrollments"]["deactivated"] == [sid]
