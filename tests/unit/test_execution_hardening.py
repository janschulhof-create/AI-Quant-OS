"""Regression tests for the Phase 4 execution audit (docs/evidence/PHASE4_EXECUTION_AUDIT.md), service/venue level.
SYNTHETIC prices only (software tests, not trading evidence).

P0-1 recovery never retransmits blindly; a new generation needs a fresh authorisation and risk check.
P0-2 strict causal fills; every lifecycle timestamp is recorded.
P0-3 venue-attached protective stops (partial fills, catch-up bars, same-bar gaps, crash before sync, amend).
P1-4 reservations of outstanding orders: cash, exposure and aggregate planned risk.
P1-5 risk-reducing vs risk-increasing orders under the kill switch.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from aiq.execution.models import Bar, OrderRequest, OrderType, client_order_id
from aiq.execution.paper_venue import FaultPlan, child_stop_id
from aiq.execution.service import ExecOrderRow
from aiq.risk.engine import MarketState, Mode, OrderIntent
from tests.paper_support import stack

T0 = datetime(2026, 1, 1, 10, tzinfo=UTC)
PX = {"BTCUSDT": 100.0, "ETHUSDT": 100.0}


def bar(i, o=100.0, h=101.0, low=99.0, c=100.5, qv=1e9, sym="BTCUSDT"):
    ts = T0 + timedelta(hours=i)
    return Bar(symbol=sym, timeframe="1h", ts=ts, close_time=ts + timedelta(hours=1), open=o, high=h, low=low,
               close=c, quote_volume=qv)


@pytest.fixture
def p(tmp_path):
    p = stack(tmp_path, faults=FaultPlan())
    p["venue"].mark_price("BTCUSDT", T0, 100.0)
    p["venue"].mark_price("ETHUSDT", T0, 100.0)
    return p


def intent(side="buy", qty=1.0, sid="s1", sym="BTCUSDT"):
    return OrderIntent(client_order_id="assigned-by-service", strategy_id=sid, strategy_version=1,
                       environment="paper", symbol=sym, side=side, quantity=qty, timeframe="1h")


def ms(now=T0, sym="BTCUSDT"):
    return MarketState(last_bar_close_time={sym: now - timedelta(minutes=5)})


def sub(p, key, side="buy", qty=1.0, stop=97.0, now=T0, sid="s1", sym="BTCUSDT", **kw):
    return p["service"].submit(intent(side, qty, sid, sym), PX, ms(now, sym), now, decision_key=key,
                               attached_stop_price=stop if side == "buy" else None, **kw)


def crashed_row(p, key, created, gen=0, side="buy", qty=1.0):
    """An order that was recorded (risk-approved) but the process died before the venue call."""
    coid = client_order_id(p["service"].account, key, gen)
    with p["sf"].begin() as s:
        s.add(ExecOrderRow(client_order_id=coid, account="paper-default", environment="paper", decision_key=key,
                           generation=gen, strategy_id="s1", strategy_version=1, purpose="rebalance",
                           reducing=side == "sell", symbol="BTCUSDT", side=side, type="MARKET", requested_qty=qty,
                           quantity=qty, attached_stop_price=97.0 if side == "buy" else None,
                           status="PENDING_SUBMIT", decision_ts=created, created_at=created, updated_at=created))
    return coid


# ---- P0-1 recovery -----------------------------------------------------------------------------------------------
def test_p0_1_crashed_unsent_orders_are_never_retransmitted(p):
    svc = p["service"]
    young = crashed_row(p, "crash-young", T0 - timedelta(seconds=60))
    old = crashed_row(p, "crash-old", T0 - timedelta(seconds=3600))
    r = svc.sync(T0)
    assert r["ok"]
    assert svc.order(young).status == "PENDING_SUBMIT"      # maybe still in flight elsewhere: left alone, not sent
    assert svc.order(old).status == "NOT_SENT"
    assert p["venue"].open_orders() == []                     # the old behaviour sent both on sync
    svc.sync(T0 + timedelta(minutes=5))
    assert svc.order(young).status == "NOT_SENT" and p["venue"].open_orders() == []
    assert any(e["kind"] == "unsent_order_recovered" for e in svc.events())


def test_p0_1_new_generation_gets_fresh_kill_switch_and_risk_check(p):
    svc = p["service"]
    crashed_row(p, "dec-1", T0 - timedelta(hours=1))
    svc.sync(T0)
    p["kill"].engage(Mode.HALT_NEW_ORDERS, "risk_guardian", "test")
    row = sub(p, "dec-1")
    assert row.generation == 1 and row.status == "RISK_REJECTED" and "kill switch" in row.reason
    assert p["venue"].open_orders() == []
    # a rejected generation is final for that decision: the engine needs a NEW decision (next bar) to try again
    assert sub(p, "dec-1").client_order_id == row.client_order_id


def test_p0_1_new_generation_sees_current_portfolio_and_authorisation(p):
    svc = p["service"]
    crashed_row(p, "dec-2", T0 - timedelta(hours=1), qty=400.0)
    svc.sync(T0)
    # meanwhile another strategy used most of the cash and position headroom
    assert sub(p, "other", qty=400.0, stop=99.9, sid="s2").status == "NEW"
    row = sub(p, "dec-2", qty=400.0, stop=99.9)
    assert row.generation == 1 and row.status == "RISK_REJECTED" and "position" in row.reason
    # strategy authorisation is re-evaluated as well
    row = sub(p, "dec-3", qty=0.5, authorize=lambda: "registry state is SUSPENDED, not PAPER_TRADING")
    assert row.status == "AUTH_REJECTED" and p["venue"].open_orders()[0].client_order_id != row.client_order_id


def test_p0_1_kill_switch_engaged_between_approval_and_transmission_blocks_sending(p, monkeypatch):
    from aiq.risk.persistence import PersistentKillSwitch
    other = PersistentKillSwitch(p["sf"], scope="paper:paper-default")   # e.g. the owner's CLI process
    svc = p["service"]
    orig = svc.log_event

    def log_event(now, kind, *a, **kw):   # runs after the approval committed, before the venue call
        orig(now, kind, *a, **kw)
        if kind == "risk_approved":
            other.engage(Mode.HALT_NEW_ORDERS, "owner", "engaged while the order was being approved")
    monkeypatch.setattr(svc, "log_event", log_event)
    row = sub(p, "race-1")
    assert row.status == "NOT_SENT" and "kill switch" in row.reason and p["venue"].open_orders() == []


def test_p0_1_cancelled_pending_order_cannot_be_sent_later(p):
    svc = p["service"]
    coid = crashed_row(p, "cxl-1", T0)
    assert svc.cancel(coid, T0, "test").status == "NOT_SENT"
    assert svc._transmit(coid, T0).status == "NOT_SENT"        # a late transmit attempt is a no-op
    assert p["venue"].open_orders() == []


def test_p0_1_unique_constraints_are_database_level(p):
    from sqlalchemy.exc import IntegrityError
    crashed_row(p, "uq-1", T0)
    with pytest.raises(IntegrityError):
        with p["sf"].begin() as s:   # same decision + generation, different client id
            s.add(ExecOrderRow(client_order_id="aiq-other-id-000000000000000000000", account="paper-default",
                               environment="paper", decision_key="uq-1", generation=0, strategy_id="s1",
                               strategy_version=1, purpose="rebalance", symbol="BTCUSDT", side="buy", type="MARKET",
                               requested_qty=1, quantity=1, status="PENDING_SUBMIT", decision_ts=T0, created_at=T0,
                               updated_at=T0))


# ---- P0-2 causality ----------------------------------------------------------------------------------------------
def test_p0_2_order_accepted_one_second_after_open_waits_for_next_bar(p):
    v = p["venue"]
    v.place_order(OrderRequest(client_order_id="aiq-causal-1", symbol="BTCUSDT", side="buy", type=OrderType.MARKET,
                               quantity=1.0), T0 + timedelta(seconds=1))
    assert v.process_bar(bar(0, o=90.0)) == []                 # the old 300 s grace filled this at 90
    f = v.process_bar(bar(1, o=105.0))
    assert len(f) == 1 and f[0].ts >= T0 + timedelta(seconds=1) and f[0].price > 105.0


def test_p0_2_all_lifecycle_timestamps_are_recorded_and_ordered(p):
    svc = p["service"]
    now = T0 + timedelta(minutes=1)
    row = sub(p, "ts-1", now=now, market_event_ts=T0, data_available_at=T0 + timedelta(seconds=30))
    p["venue"].process_bar(bar(0))                              # opened before acceptance: no fill
    p["venue"].process_bar(bar(1))
    svc.sync(T0 + timedelta(hours=2))
    o = svc.order(row.client_order_id)
    f = p["tracker"].fills()[0]
    ts = [o.market_event_ts, o.data_available_at, o.decision_ts, o.submitted_at, o.accepted_at, f.ts]
    ts = [t if t.tzinfo else t.replace(tzinfo=UTC) for t in ts]
    assert all(t is not None for t in ts)
    assert ts == sorted(ts) and ts[-1] == T0 + timedelta(hours=1)


# ---- P0-3 protective stops ---------------------------------------------------------------------------------------
def test_p0_3_attached_stop_grows_with_partial_fills_over_catchup_bars(p):
    svc, v = p["service"], p["venue"]
    row = sub(p, "pf-1", qty=3.0)
    for i in range(3):                                         # three catch-up bars processed in one go
        v.process_bar(bar(i, qv=15000))
    svc.sync(T0 + timedelta(hours=3))
    child = svc.order(child_stop_id(row.client_order_id))
    assert child is not None and child.type == "STOP_MARKET" and child.stop_price == 97.0
    assert child.quantity == pytest.approx(3.0) and child.purpose == "protective_stop"
    assert svc.reconcile(T0 + timedelta(hours=3))["ok"]


def test_p0_3_gap_through_stop_on_a_catchup_bar_fills_below_stop(p):
    svc, v = p["service"], p["venue"]
    sub(p, "gap-1", qty=1.0)
    v.process_bar(bar(0))                                      # entry fills at the open, stop attached
    v.process_bar(bar(1, o=93.0, h=94.0, low=90.0, c=91.0))    # gap below 97 on the next (catch-up) bar
    svc.sync(T0 + timedelta(hours=2))
    assert p["tracker"].book()["positions"] == {}
    stop_fill = [f for f in p["tracker"].fills() if f.side == "sell"][0]
    assert stop_fill.price == pytest.approx(93.0 * (1 - 5 / 1e4))


def test_p0_3_stop_is_checked_against_the_entry_bar_itself(p):
    svc, v = p["service"], p["venue"]
    sub(p, "same-bar", qty=1.0)
    v.process_bar(bar(0, o=100.0, h=100.5, low=96.0, c=96.5))  # entry at the open, low breaches the stop
    svc.sync(T0 + timedelta(hours=1))
    assert [f.side for f in p["tracker"].fills()] == ["buy", "sell"]
    assert p["tracker"].book()["positions"] == {}


def test_p0_3_position_is_protected_even_if_the_process_dies_before_sync(p, tmp_path):
    sub(p, "crash-fill", qty=1.0)
    p["venue"].process_bar(bar(0))                             # fill happens; "crash" before any sync
    p2 = stack(tmp_path, faults=FaultPlan())                   # restart on the same database
    rep = p2["service"].sync(T0 + timedelta(hours=1))
    assert rep["children_adopted"] == 1
    stops = [o for o in p2["service"].orders({"NEW"}) if o.type == "STOP_MARKET"]
    assert len(stops) == 1 and stops[0].quantity == pytest.approx(1.0)
    assert p2["service"].reconcile(T0 + timedelta(hours=1))["ok"]


def test_p0_3_failed_amend_leaves_stop_in_place(p):
    svc, v = p["service"], p["venue"]
    row = sub(p, "amend-1", qty=2.0)
    v.process_bar(bar(0))
    svc.sync(T0 + timedelta(hours=1))
    child = child_stop_id(row.client_order_id)
    v.faults.fail_cancel = 1
    assert svc.amend(child, 1.0, T0 + timedelta(hours=1), "test") is False
    assert v.get_order(child).quantity == pytest.approx(2.0)   # still fully protected
    assert svc.amend(child, 1.0, T0 + timedelta(hours=1), "test") is True
    assert v.get_order(child).quantity == pytest.approx(1.0) and v.balances()["BTC"] == (
        pytest.approx(1.0), pytest.approx(1.0))


# ---- P1-4 reservations -------------------------------------------------------------------------------------------
def test_p1_4_pending_buys_reserve_cash_and_exposure(p):
    a = sub(p, "res-a", qty=400.0, stop=99.9, sid="s1")
    assert a.status == "NEW"
    b = sub(p, "res-b", qty=400.0, stop=99.9, sid="s2")      # 400 pending + 400 = 80% > 50% position limit
    assert b.status == "RISK_REJECTED" and "position" in b.reason
    c = sub(p, "res-c", qty=400.0, stop=99.9, sid="s3", sym="ETHUSDT")   # correlated BTC+ETH 80% > 75%
    assert c.status == "RISK_REJECTED" and "correlated" in c.reason
    assert a.risk["reserved_cash"] == 0.0 and b.risk["reserved_cash"] > 40000


def test_p1_4_aggregate_planned_risk_is_capped_at_the_daily_loss_limit(p):
    statuses = [sub(p, f"agg-{i}", qty=72.0, stop=97.0, sid=f"s{i}").status for i in range(5)]
    assert statuses[:4] == ["NEW"] * 4                         # each 0.24% <= 0.25% per trade
    rej = p["service"].order(client_order_id(p["service"].account, "agg-4", 0))
    assert rej.status == "RISK_REJECTED" and "aggregate planned risk" in rej.reason


# ---- P1-5 reducing vs increasing ---------------------------------------------------------------------------------
def test_p1_5_risk_reducing_orders_work_under_halt_and_stale_data_but_not_cancel_and_halt(p):
    svc, v = p["service"], p["venue"]
    row = sub(p, "pos-1", qty=2.0)
    v.process_bar(bar(0))
    svc.sync(T0 + timedelta(hours=1))
    svc.amend(child_stop_id(row.client_order_id), 1.0, T0 + timedelta(hours=1))
    p["kill"].engage(Mode.HALT_NEW_ORDERS, "risk_guardian", "test")
    late = T0 + timedelta(days=2)                              # market data long stale
    assert sub(p, "buy-halt", now=late).status == "RISK_REJECTED"
    sell = svc.submit(intent("sell", 0.5), PX, MarketState(last_bar_close_time={}), late, decision_key="exit-1")
    assert sell.status == "NEW" and sell.reducing
    too_much = svc.submit(intent("sell", 5.0), PX, MarketState(last_bar_close_time={}), late, decision_key="exit-2")
    assert too_much.status == "RISK_REJECTED" and "short" in too_much.reason
    p["kill"].engage(Mode.CANCEL_AND_HALT, "risk_guardian", "test")
    blocked = svc.submit(intent("sell", 0.1), PX, MarketState(last_bar_close_time={}), late, decision_key="exit-3")
    assert blocked.status == "RISK_REJECTED"



def test_replay_finding_amend_rejects_quantities_off_the_lot_grid(p):
    from aiq.execution.models import OrderRejected
    svc, v = p["service"], p["venue"]
    row = sub(p, "lot-1", qty=0.13735)
    v.process_bar(bar(0))
    svc.sync(T0 + timedelta(hours=1))
    child = child_stop_id(row.client_order_id)
    with pytest.raises(OrderRejected, match="LOT_SIZE"):
        v.amend_quantity(child, 0.1185249, T0 + timedelta(hours=1))
    assert v.get_order(child).quantity == pytest.approx(0.13735)
