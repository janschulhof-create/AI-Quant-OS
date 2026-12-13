"""Regression tests for the independent risk-security review of the Phase 4 hardening (R1–R9 in
docs/evidence/PHASE4_EXECUTION_AUDIT.md). Each test reproduces the reviewer's failing scenario. SYNTHETIC prices."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from aiq.config import load_yaml
from aiq.execution.models import Bar, OrderType, load_markets
from aiq.execution.paper_venue import FaultPlan, PaperVenue
from aiq.execution.service import ExecutionService
from aiq.portfolio.tracker import PortfolioTracker
from aiq.registry.db import make_session_factory
from aiq.risk.engine import MarketState, Mode, OrderIntent, RiskEngine, RiskLimits
from aiq.risk.persistence import PersistentKillSwitch
from tests.conftest import REPO
from tests.paper_support import PARAMS, SPEC, bar_close, hourly, make_paper_strategy, stack

T0 = datetime(2026, 1, 1, 10, tzinfo=UTC)
PX = {"BTCUSDT": 100.0}
RULES, _ = load_markets(REPO / "config" / "markets" / "binance_spot.yaml")
LIMITS = RiskLimits(**load_yaml(REPO / "config" / "risk" / "limits.v1.yaml"))


def bar(i, o=100.0, low=99.95, qv=1e9):
    ts = T0 + timedelta(hours=i)
    return Bar(symbol="BTCUSDT", timeframe="1h", ts=ts, close_time=ts + timedelta(hours=1), open=o, high=o + 1,
               low=low, close=o, quote_volume=qv)


def worker(sf, kill=None):
    v = PaperVenue(sf, RULES, account="a", orders_per_second=1e6)
    risk = RiskEngine(LIMITS, kill_switch=kill) if kill else RiskEngine(LIMITS)
    return v, ExecutionService(sf, v, risk, PortfolioTracker(sf, "a", 100_000.0), account="a",
                               sleeper=lambda s: None, client_orders_per_second=1e6)


def buy(svc, key, qty, now):
    it = OrderIntent(client_order_id="assigned-by-service", strategy_id="s", strategy_version=1, environment="paper",
                     symbol="BTCUSDT", side="buy", quantity=qty, timeframe="1h")
    return svc.submit(it, PX, MarketState(last_bar_close_time={"BTCUSDT": now - timedelta(minutes=5)}), now,
                      decision_key=key, attached_stop_price=99.9)


@pytest.fixture
def sf(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'r.db'}")
    v, _ = worker(sf)
    v.fund("USDT", 100_000.0)
    v.mark_price("BTCUSDT", T0, 100.0)
    return sf


def test_r3_stalled_transmission_cannot_land_after_recovery_and_redecision(sf):
    va, a = worker(sf)
    vb, b = worker(sf)
    real = va.place_order
    seen = {}

    def stalled(req, now):   # worker A stalls > pending_recovery_seconds between record and venue call
        later = now + timedelta(seconds=200)
        b.sync(later)
        seen["b"] = buy(b, "same-decision", 400.0, later)
        return real(req, now)
    va.place_order = stalled
    r = buy(a, "same-decision", 400.0, T0)
    assert seen["b"].generation == 1 and seen["b"].status == "NEW"
    assert r.generation == 0 and r.status == "NOT_SENT"            # its client id was voided at the venue
    assert len(va.open_orders()) == 1                               # pre-fix: two 40 % buys for one decision


def test_r4_cancel_and_halt_during_in_flight_transmission_leaves_nothing_at_the_venue(sf):
    va, a = worker(sf)
    real = va.place_order

    def racing(req, now):
        a.cancel_all(now, "CANCEL_AND_HALT from another process")
        return real(req, now)
    va.place_order = racing
    r = buy(a, "race", 1.0, T0)
    assert r.status == "NOT_SENT" and va.open_orders() == []       # pre-fix: a NEW buy was live at the venue


def test_r4_kill_switch_is_rechecked_before_every_retry(sf):
    kill = PersistentKillSwitch(sf, scope="paper:a")
    va, a = worker(sf, kill)
    va.faults.fail_before_accept = 1
    a.sleeper = lambda s: kill.engage(Mode.HALT_NEW_ORDERS, "owner", "engaged during backoff")
    r = buy(a, "retry", 1.0, T0)
    assert r.status == "NOT_SENT" and r.attempts == 1 and va.open_orders() == []


def test_r5_reservations_include_fills_not_yet_copied_to_the_ledger(sf):
    va, a = worker(sf)
    r = buy(a, "k1", 400.0, T0)
    va.process_bar(bar(0))                                          # filled at the venue by another worker
    a.cancel(r.client_order_id, T0 + timedelta(hours=1), "stale")   # adopts FILLED without copying the fill
    r2 = buy(a, "k2", 400.0, T0 + timedelta(hours=1))
    assert r2.status == "RISK_REJECTED" and "position" in r2.reason   # pre-fix: approved (80 % > 50 %)


def test_r6_triggered_stop_without_volume_stays_triggered(sf):
    va, a = worker(sf)
    from aiq.execution.models import OrderRequest
    va.fund("BTC", 10.0)
    va.place_order(OrderRequest(client_order_id="stop-000001", symbol="BTCUSDT", side="sell", type=OrderType.STOP_MARKET,
                                quantity=10.0, stop_price=95.0), T0)
    assert va.process_bar(bar(0, o=100.0, low=80.0, qv=0.05)) == []   # triggered, no volume to fill
    f = va.process_bar(bar(1, o=100.0, low=99.0))                      # recovers above the stop
    assert f and f[0].qty == pytest.approx(10.0)                       # pre-fix: the trigger was forgotten


def test_r7_acceptance_time_includes_retry_backoff(sf):
    va, a = worker(sf)
    va.faults.fail_before_accept = 2
    r = buy(a, "slow", 1.0, T0)
    assert r.status == "NEW" and r.accepted_at.replace(tzinfo=UTC) == T0 + timedelta(seconds=1.5)   # 0.5 + 1 s


def test_r8_pre_hardening_schema_fails_closed(tmp_path):
    from sqlalchemy import create_engine, text

    from aiq.execution.paper_engine import ensure_paper_schema
    url = f"sqlite:///{tmp_path / 'old.db'}"
    eng = create_engine(url)
    with eng.begin() as con:
        con.execute(text("CREATE TABLE exec_orders (client_order_id VARCHAR(36) PRIMARY KEY)"))
    with pytest.raises(RuntimeError, match="predates"):
        ensure_paper_schema(make_session_factory(url))


def test_r9_automated_engage_never_downgrades_a_stronger_mode(sf):
    owner = PersistentKillSwitch(sf, scope="paper:k")
    bot = PersistentKillSwitch(sf, scope="paper:k")                 # stale in-memory NORMAL
    owner.engage(Mode.FLATTEN, "owner", "test")
    bot.engage(Mode.HALT_NEW_ORDERS, "execution_service", "reconciliation mismatch")
    assert owner.refresh() is Mode.FLATTEN and bot.mode is Mode.FLATTEN


def _held_stack(tmp_path):
    df = hourly().copy()
    p = stack(tmp_path, df, faults=FaultPlan())
    sid = make_paper_strategy(p["reg"])
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    i = 100
    while not p["tracker"].book()["positions"] and i < 380:
        p["engine"].step(bar_close(df, i))
        i += 1
    p["engine"].step(bar_close(df, i))
    return p, df, sid, i + 1


def test_r1_flatten_runs_after_the_bars_closed_by_now_are_matched(tmp_path):
    p, df, sid, k = _held_stack(tmp_path)
    stop = p["service"].open_order_for(sid, "BTCUSDT", "STOP_MARKET")[0].stop_price
    df.iloc[k, df.columns.get_loc("low")] = stop * 0.5              # crash inside the bar matched by this step
    p["feed"].frames[("BTCUSDT", "1h")] = df
    p["kill"].engage(Mode.FLATTEN, "owner", "test")
    p["engine"].step(bar_close(df, k))
    sells = [f for f in p["tracker"].fills(sid) if f.side == "sell"]
    assert sells and p["tracker"].book()["positions"] == {}         # the live stop protected that bar


def test_r2_rejected_flatten_exit_is_retried_with_a_new_decision(tmp_path):
    p, df, sid, k = _held_stack(tmp_path)
    p["kill"].engage(Mode.FLATTEN, "owner", "test")
    p["venue"].faults.reject_sells = 1
    rep = p["engine"].step(bar_close(df, k))
    assert [st for _, st, _ in rep["emergency"]["flatten"][sid]["orders"]] == ["REJECTED"]
    assert p["service"].open_order_for(sid, "BTCUSDT", "STOP_MARKET")   # re-protected in the same step
    rep = p["engine"].step(bar_close(df, k + 1))
    assert [st for _, st, _ in rep["emergency"]["flatten"][sid]["orders"]] == ["NEW"]   # pre-fix: deduplicated forever
    p["engine"].step(bar_close(df, k + 2))
    p["engine"].step(bar_close(df, k + 3))
    assert p["tracker"].book()["positions"] == {}
