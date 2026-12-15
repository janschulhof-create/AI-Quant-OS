"""Engine-level regression tests for the Phase 4 execution audit. SYNTHETIC data (software tests only).

P0-3 protection policy (top-up, rejected stop -> exit, rejected exit -> incident + HALT, stale data),
P1-5 emergency FLATTEN / CANCEL_AND_HALT without a new bar or signal,
P1-7 frozen configurations (ORM + database guard, hash verification, authorisation)."""
from __future__ import annotations

import pandas as pd
import pytest
from sqlalchemy import text

from aiq.execution.paper_engine import PaperEnrollmentRow
from aiq.execution.paper_venue import FaultPlan
from aiq.registry.lifecycle import Actor, State
from aiq.risk.engine import Mode
from tests.paper_support import PARAMS, SPEC, bar_close, hourly, make_paper_strategy, stack


@pytest.fixture
def held(tmp_path):
    """A stack with an enrolled strategy that holds a protected position."""
    df = hourly()
    p = stack(tmp_path, df, faults=FaultPlan())
    sid = make_paper_strategy(p["reg"])
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    i = 100
    while not p["tracker"].book()["positions"] and i < 380:
        p["engine"].step(bar_close(df, i))
        i += 1
    assert p["tracker"].book()["positions"], "the synthetic trend should produce a position"
    p["engine"].step(bar_close(df, i))   # one more step: entry completely filled and protected
    return p, df, sid, i + 1


def _stops(p, sid):
    return p["service"].open_order_for(sid, "BTCUSDT", "STOP_MARKET")


def _covered(p, sid):
    return sum(o.quantity - o.filled_qty for o in _stops(p, sid))


def _held(p, sid):
    return p["tracker"].book()["strategy_positions"].get(sid, {}).get("BTCUSDT", 0.0)


def _rows(p):
    return p["engine"].enrollments()


def test_every_held_unit_is_protected_after_each_step(held):
    p, df, sid, i = held
    for j in range(i, i + 60):
        p["engine"].step(bar_close(df, j))
        h = _held(p, sid)
        # OCO exits share the stop's units, so the stop must still cover them (integration review: no hand-over gap)
        selling = sum(o.quantity - o.filled_qty for o in p["service"].open_order_for(sid, "BTCUSDT")
                      if o.side == "sell" and o.type != "STOP_MARKET" and not o.oco_with)
        assert _covered(p, sid) == pytest.approx(max(h - selling, 0.0), abs=2e-5)


def test_lost_stop_is_topped_up(held):
    p, df, sid, i = held
    now = bar_close(df, i)
    for o in _stops(p, sid):                                   # protection disappears (e.g. operator cancel)
        p["service"].cancel(o.client_order_id, now, "test")
    out = p["engine"].ensure_protection(_rows(p), {"BTCUSDT": float(df["close"].iloc[i])}, now)
    assert out[sid]["status"] == "stop_topped_up"
    assert _covered(p, sid) == pytest.approx(_held(p, sid))


def test_rejected_stop_triggers_incident_and_exit(held):
    p, df, sid, i = held
    now = bar_close(df, i)
    for o in _stops(p, sid):
        p["service"].cancel(o.client_order_id, now, "test")
    p["venue"].faults.reject_sells = 1                         # the stop is rejected, the exit goes through
    out = p["engine"].ensure_protection(_rows(p), {"BTCUSDT": float(df["close"].iloc[i])}, now)
    assert out[sid]["status"] == "unprotected_exit_sent"
    assert any(e["kind"] == "protection_failed" for e in p["service"].events())
    p["engine"].step(bar_close(df, i + 1))
    p["engine"].step(bar_close(df, i + 2))
    assert _held(p, sid) == pytest.approx(0.0, abs=1e-9)


def test_rejected_stop_and_rejected_exit_engage_halt(held):
    p, df, sid, i = held
    now = bar_close(df, i)
    for o in _stops(p, sid):
        p["service"].cancel(o.client_order_id, now, "test")
    p["venue"].faults.reject_sells = 2
    out = p["engine"].ensure_protection(_rows(p), {"BTCUSDT": float(df["close"].iloc[i])}, now)
    assert out[sid]["status"] == "UNPROTECTED"
    assert p["kill"].refresh() is Mode.HALT_NEW_ORDERS
    assert any(e["kind"] == "unprotected_position" and e["severity"] == "incident" for e in p["service"].events())
    # next step re-protects (stops are risk-reducing, allowed under HALT_NEW_ORDERS)
    p["engine"].step(bar_close(df, i + 1))
    assert _covered(p, sid) == pytest.approx(_held(p, sid))


def test_protection_does_not_depend_on_fresh_data(held):
    p, df, sid, i = held
    now = bar_close(df, i - 1, eps_s=5 * 3600)                 # 5 h later: data stale for decisions
    p["feed"].frames[("BTCUSDT", "1h")] = df.iloc[:i]
    for o in _stops(p, sid):
        p["service"].cancel(o.client_order_id, now, "test")
    rep = p["engine"].step(now)
    assert rep["protection"][sid]["status"] == "stop_topped_up"
    assert _covered(p, sid) == pytest.approx(_held(p, sid))


def test_strategy_sell_with_failed_stop_amend_is_deferred_and_stays_protected(held, monkeypatch):
    p, df, sid, i = held
    monkeypatch.setattr(p["service"], "amend", lambda *a, **k: False)
    e = _rows(p)[0]
    ok = p["engine"]._resize_stops(e, 0.0, bar_close(df, i), "test")
    assert ok is False and _covered(p, sid) == pytest.approx(_held(p, sid))


def test_rejected_strategy_exit_is_reprotected_in_the_same_step(held):
    p, df, sid, i = held
    now = bar_close(df, i)
    e = _rows(p)[0]
    h = _held(p, sid)
    assert p["engine"]._resize_stops(e, 0.0, now, "free units for strategy sell")   # as before a strategy sell
    p["venue"].faults.reject_sells = 1
    from aiq.execution.paper_engine import decision_key
    row = p["service"].submit(p["engine"]._intent(e, "sell", h, None), {"BTCUSDT": float(df["close"].iloc[i])},
                              __import__("aiq.risk.engine", fromlist=["MarketState"]).MarketState(
                                  last_bar_close_time={}), now, decision_key=decision_key("test-exit", now))
    assert row.status == "REJECTED" and _covered(p, sid) == 0.0
    p["engine"].ensure_protection(_rows(p), {"BTCUSDT": float(df["close"].iloc[i])}, now)
    assert _covered(p, sid) == pytest.approx(h)


# ---- P1-5 emergency ----------------------------------------------------------------------------------------------
def test_flatten_acts_without_a_new_bar(held):
    p, df, sid, i = held
    now = bar_close(df, i - 1, eps_s=600)                      # same bar as the last step: no new bar, no signal
    p["kill"].engage(Mode.FLATTEN, "risk_guardian", "test")
    rep = p["engine"].step(now)
    fl = rep["emergency"]["flatten"][sid]
    assert [st for _, st, _ in fl["orders"]] == ["NEW"]
    assert _covered(p, sid) == pytest.approx(_held(p, sid))    # OCO: the stop stays until the exit has filled
    assert rep["decisions"] == {} and "FLATTEN" in rep["no_trade"][sid]
    p["engine"].step(bar_close(df, i))
    p["engine"].step(bar_close(df, i + 1))
    assert p["tracker"].book()["positions"] == {}


def test_cancel_and_halt_cancels_unsent_orders_and_keeps_stops_without_a_new_bar(held):
    from aiq.execution.service import ExecOrderRow
    p, df, sid, i = held
    now = bar_close(df, i - 1, eps_s=600)
    with p["sf"].begin() as s:                                 # a recorded-but-unsent order from a crash
        s.add(ExecOrderRow(client_order_id="aiq-unsent-000000000000000000000000", account="paper-default",
                           environment="paper", decision_key="unsent", generation=0, strategy_id=sid,
                           strategy_version=1, purpose="rebalance", symbol="BTCUSDT", side="buy", type="MARKET",
                           requested_qty=0.01, quantity=0.01, status="PENDING_SUBMIT", decision_ts=now,
                           created_at=now, updated_at=now))
    p["kill"].engage(Mode.CANCEL_AND_HALT, "owner", "test")
    rep = p["engine"].step(now)
    assert rep["emergency"]["canceled_buys"] >= 1
    assert p["service"].order("aiq-unsent-000000000000000000000000").status == "NOT_SENT"
    assert [o.type for o in p["venue"].open_orders()] == ["STOP_MARKET"]   # owner policy: protection preserved
    assert _covered(p, sid) == pytest.approx(_held(p, sid))
    assert not any(e["kind"] == "positions_unprotected" for e in p["service"].events())


def test_halt_new_orders_cancels_working_buys(held):
    p, df, sid, i = held
    now = bar_close(df, i)
    p["kill"].engage(Mode.HALT_NEW_ORDERS, "risk_guardian", "test")
    rep = p["engine"].step(now)
    assert all(o.side != "buy" for o in p["service"].orders({"NEW", "PARTIALLY_FILLED", "PENDING_SUBMIT"}))
    assert "canceled_buys" in rep["emergency"]
    assert _covered(p, sid) == pytest.approx(_held(p, sid))   # protection stays


# ---- P1-7 frozen configuration -----------------------------------------------------------------------------------
def test_frozen_configuration_cannot_be_modified(tmp_path):
    df = hourly()
    p = stack(tmp_path, df)
    sid = make_paper_strategy(p["reg"])
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    with pytest.raises(PermissionError):
        with p["sf"].begin() as s:
            s.get(PaperEnrollmentRow, sid).params = {"e_n": 20}
    with pytest.raises(Exception, match="frozen"):            # database trigger blocks raw SQL as well
        with p["sf"].begin() as s:
            s.execute(text("UPDATE paper_enrollments SET params = '{\"e_n\": 20}' WHERE strategy_id = :s"),
                      {"s": sid})
    with p["sf"].begin() as s:                                 # bookkeeping fields stay writable
        s.get(PaperEnrollmentRow, sid).status_reason = "note"
    assert p["engine"].enrollments()[0].params == PARAMS


def test_config_hash_mismatch_suspends_and_blocks_new_risk(tmp_path, monkeypatch):
    df = hourly()
    p = stack(tmp_path, df)
    sid = make_paper_strategy(p["reg"])
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    monkeypatch.setattr(type(p["engine"]), "_config_hash", staticmethod(lambda e: "tampered"))
    rep = p["engine"].step(bar_close(df, 120))
    assert rep["frozen_mismatch"] == [sid]
    assert p["engine"].enrollments()[0].status == "SUSPENDED"
    assert not [o for o in p["service"].orders() if o.side == "buy"]


def test_authorisation_is_rechecked_at_submission(tmp_path):
    df = hourly()
    p = stack(tmp_path, df)
    sid = make_paper_strategy(p["reg"])
    e = p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    check = p["engine"]._authorizer(e)
    assert check() is None
    p["reg"].transition(sid, State.SUSPENDED, Actor.OWNER, "test")
    assert "SUSPENDED" in check()


def test_research_code_never_reads_paper_or_forward_results():
    """Forward results must not leak into optimisation: research modules may not import paper/forward code."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2] / "src" / "aiq"
    banned = ("paper_engine", "paper_venue", "paper_auditor", "validation.forward", "exec_fills",
              "portfolio_snapshots", "paper_enrollments", "execution.service")
    offenders = []
    for d in ("research", "backtesting", "strategies"):
        for f in (root / d).rglob("*.py"):
            src = f.read_text()
            offenders += [f"{f.name}:{b}" for b in banned if b in src]
    assert offenders == []


def test_engine_paper_and_theoretical_metrics_are_reported_separately(held):
    p, df, sid, i = held
    for j in range(i, i + 40):
        p["engine"].step(bar_close(df, j))
    rep = p["auditor"].audit(bar_close(df, i + 39))
    r = rep["strategies"][sid]
    assert r["paper_execution"]["source"] == "paper fills and portfolio snapshots (SIMULATED execution)"
    assert r["theoretical_forward_backtest"]["source"].startswith("idealised backtest")
    assert r["paper_execution"]["fills"] >= 1
    assert isinstance(pd.Timestamp(rep["ts"]), pd.Timestamp)


def test_forward_validation_reports_gaps_and_delay_and_never_passes_with_missing_bars():
    from aiq.backtesting.costs import CostModel
    from aiq.research.spec import ComposedStrategy, StrategySpec
    from aiq.validation.forward import forward_validate
    df = hourly(n=400)
    start = df.index[100]
    holey = df.drop(df.index[[150, 151, 152, 300]])           # delayed / missing archive bars
    strat = ComposedStrategy(StrategySpec(**SPEC), **PARAMS)
    cfg = {"min_forward_days": 0, "min_trades": 0, "min_sharpe": -99, "max_drawdown_multiple": 99}
    now = df.index[-1] + pd.Timedelta("5h")
    r = forward_validate(strat, holey, "1h", start, cfg, CostModel(), now=now)
    assert r["kind"] == "theoretical_forward_backtest"
    assert r["data"]["missing_bars"] == 4 and r["data"]["gaps"][0] == [str(df.index[150]), str(df.index[152])]
    assert r["data"]["delay_seconds"] == pytest.approx(4 * 3600)
    assert r["status"] == "DATA_INCOMPLETE"
    assert forward_validate(strat, df, "1h", start, cfg, CostModel(), now=now)["status"] in ("PASS", "FAIL")


def test_mixed_timeframes_align_forward_start_to_their_own_bar_grid():
    from datetime import UTC, datetime

    from aiq.execution.paper_engine import next_bar_open
    t = datetime(2026, 3, 1, 5, 30, tzinfo=UTC)
    assert next_bar_open(t, "1h") == datetime(2026, 3, 1, 6, tzinfo=UTC)
    assert next_bar_open(t, "4h") == datetime(2026, 3, 1, 8, tzinfo=UTC)
    assert next_bar_open(t, "1d") == datetime(2026, 3, 2, tzinfo=UTC)


def test_replay_finding_partial_strategy_sell_leaves_no_unprotected_lot(held):
    """Found by the multi-strategy replay: the stop was resized with the UNROUNDED sell quantity, so after the
    (lot-floored) sell filled, one lot step stayed unprotected and below the exchange minimum (unsellable dust)."""
    p, df, sid, i = held
    e = _rows(p)[0]
    h = _held(p, sid)
    raw_sell = h * 0.1734567891                                  # strategy target change, not on the lot grid
    rules = p["service"].rules["BTCUSDT"]
    assert p["engine"]._resize_stops(e, h - rules.floor_qty(raw_sell), bar_close(df, i), "test")
    assert _covered(p, sid) == pytest.approx(h - rules.floor_qty(raw_sell), abs=1e-12)


def test_paper_step_reports_the_allocation_and_falls_back_safely(held, monkeypatch):
    """SYNTHETIC hourly data: ~16 days is too short for the covariance -> documented inverse-volatility fallback."""
    p, df, sid, i = held
    rep = p["engine"].step(bar_close(df, i))
    alloc = rep["allocation"]
    assert alloc["method_used"] == "inverse_volatility" and "common daily returns" in alloc["fallback_reason"]
    assert alloc["staged"] == []
    # unreadable contest state: nobody may be sized as a full champion
    import aiq.portfolio.champion_challenger as cc
    monkeypatch.setattr(cc, "staged_strategies", lambda sf, symbols: (_ for _ in ()).throw(RuntimeError("db")))
    rep = p["engine"].step(bar_close(df, i + 1))
    assert rep["allocation"]["fallback_reason"] == "contest state unreadable"
