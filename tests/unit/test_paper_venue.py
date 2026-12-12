"""Simulated venue + execution service: precision, idempotency, partial fills, retries, rate limits, reconciliation.
SYNTHETIC data only (software tests)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from aiq.execution.models import (
    Bar,
    DuplicateClientOrderId,
    OrderRejected,
    OrderRequest,
    OrderType,
    RateLimited,
    client_order_id,
)
from aiq.execution.paper_venue import FaultPlan
from aiq.risk.engine import MarketState, Mode, OrderIntent
from tests.paper_support import stack

T0 = datetime(2026, 1, 1, 10, tzinfo=UTC)


def bar(i, o=100.0, h=101.0, low=99.0, c=100.5, qv=1e9, sym="BTCUSDT"):
    ts = T0 + timedelta(hours=i)
    return Bar(symbol=sym, timeframe="1h", ts=ts, close_time=ts + timedelta(hours=1), open=o, high=h, low=low,
               close=c, quote_volume=qv)


@pytest.fixture
def p(tmp_path):
    p = stack(tmp_path, faults=FaultPlan())
    p["venue"].mark_price("BTCUSDT", T0, 100.0)
    return p


def req(coid="aiq-test-0001", side="buy", qty=1.0, type_=OrderType.MARKET, **kw):
    return OrderRequest(client_order_id=coid, symbol="BTCUSDT", side=side, type=type_, quantity=qty, **kw)


def test_symbol_rules_precision_and_min_notional(p):
    r = p["venue"].rules()["BTCUSDT"]
    assert r.floor_qty(0.123456789) == pytest.approx(0.12345)
    assert r.round_price(100.004) == pytest.approx(100.0)
    v = p["venue"]
    with pytest.raises(OrderRejected, match="LOT_SIZE"):
        v.place_order(req(qty=0.123456789), T0)
    with pytest.raises(OrderRejected, match="NOTIONAL"):
        v.place_order(req(qty=0.01), T0)          # 1 USDT < 5 USDT min notional
    with pytest.raises(OrderRejected, match="PRICE_FILTER"):
        v.place_order(req(type_=OrderType.LIMIT, limit_price=100.001), T0)
    with pytest.raises(OrderRejected, match="insufficient balance"):
        v.place_order(req(qty=5000.0), T0)        # 500k > 100k cash (no leverage)


def test_duplicate_client_order_id_is_refused_by_venue(p):
    v = p["venue"]
    o = v.place_order(req(), T0)
    with pytest.raises(DuplicateClientOrderId) as e:
        v.place_order(req(), T0)
    assert e.value.existing.venue_order_id == o.venue_order_id
    assert len(v.open_orders()) == 1


def test_market_order_fills_at_next_bar_open_only(p):
    v = p["venue"]
    v.place_order(req(), T0 + timedelta(minutes=30))   # accepted after bar 0 opened
    assert v.process_bar(bar(0)) == []                   # bar 0 opened before acceptance: no fill on the past
    fills = v.process_bar(bar(1, o=102.0))
    assert len(fills) == 1 and fills[0].price == pytest.approx(102.0 * (1 + 5 / 1e4))
    assert fills[0].fee == pytest.approx(fills[0].qty * fills[0].price * 10 / 1e4)
    assert v.process_bar(bar(1, o=102.0)) == []         # the same bar is never matched twice
    usdt, btc = v.balances()["USDT"], v.balances()["BTC"]
    assert btc == (pytest.approx(1.0), 0.0) and usdt[1] == pytest.approx(0.0)   # lock released after fill
    assert usdt[0] == pytest.approx(100000 - fills[0].price * (1 + 10 / 1e4))


def test_partial_fills_continue_over_bars_until_filled(p):
    v = p["venue"]
    v.place_order(req(qty=3.0), T0)
    # 1% participation of 15,000 USDT quote volume at ~100 = 1.5 BTC per bar
    f1 = v.process_bar(bar(0, qv=15000))
    o = v.get_order("aiq-test-0001")
    assert o.status.value == "PARTIALLY_FILLED" and o.filled_qty == pytest.approx(f1[0].qty) and f1[0].qty < 3
    v.process_bar(bar(1, qv=15000))
    v.process_bar(bar(2, qv=15000))
    o = v.get_order("aiq-test-0001")
    assert o.status.value == "FILLED" and o.filled_qty == pytest.approx(3.0)
    free, locked = v.balances()["USDT"]
    assert locked == pytest.approx(0.0)


def test_protective_stop_triggers_and_gaps_fill_below_stop(p):
    v = p["venue"]
    v.place_order(req(), T0)
    v.process_bar(bar(0))
    v.place_order(req("aiq-test-stop1", side="sell", type_=OrderType.STOP_MARKET, stop_price=95.0), T0 + timedelta(hours=1))
    assert v.process_bar(bar(1, low=96.0)) == []          # not touched
    f = v.process_bar(bar(2, o=93.0, h=94.0, low=90.0, c=91.0))   # gap below the stop
    assert f and f[0].price == pytest.approx(93.0 * (1 - 5 / 1e4)) and f[0].price < 95.0


def test_venue_rate_limit(p):
    v = p["venue"]
    for i in range(10):
        v.place_order(req(f"aiq-rate-{i:04d}", qty=0.1), T0)
    with pytest.raises(RateLimited):
        v.place_order(req("aiq-rate-9999", qty=0.1), T0)


# ---- execution service ----------------------------------------------------------------------------------------
def _intent(coid, side="buy", qty=1.0, stop=97.0):
    return OrderIntent(client_order_id=coid, strategy_id="s1", strategy_version=1, environment="paper",
                       symbol="BTCUSDT", side=side, quantity=qty, stop_price=stop if side == "buy" else None,
                       timeframe="1h")


def _ctx(p, now=T0):
    ps = p["tracker"].state({"BTCUSDT": 100.0}, now)
    return ps, MarketState(last_bar_close_time={"BTCUSDT": now - timedelta(minutes=5)})


def test_risk_rejected_intent_is_recorded_and_never_sent(p):
    ps, ms = _ctx(p)
    row = p["service"].submit(_intent("aiq-risk-0001", stop=None), ps, ms, T0)   # buy without stop
    assert row.status == "RISK_REJECTED" and "protective stop" in row.reason
    assert p["venue"].open_orders() == []


def test_submit_is_idempotent_and_rounds_precision(p):
    ps, ms = _ctx(p)
    a = p["service"].submit(_intent("aiq-idem-0001", qty=1.234567), ps, ms, T0)
    b = p["service"].submit(_intent("aiq-idem-0001", qty=1.234567), ps, ms, T0)
    assert a.status == "NEW" and b.status == "NEW" and a.quantity == pytest.approx(1.23456)
    assert len(p["venue"].open_orders()) == 1


def test_lost_response_is_found_by_client_id_not_resent(p):
    p["venue"].faults.fail_after_accept = 1
    ps, ms = _ctx(p)
    row = p["service"].submit(_intent("aiq-lost-0001"), ps, ms, T0)
    assert row.status == "NEW" and row.attempts == 1
    assert len(p["venue"].open_orders()) == 1
    assert any(e["kind"] == "found_after_network_error" for e in p["service"].events())


def test_network_errors_are_retried_with_bounded_backoff(p):
    p["venue"].faults.fail_before_accept = 2
    ps, ms = _ctx(p)
    row = p["service"].submit(_intent("aiq-retry-0001"), ps, ms, T0)
    assert row.status == "NEW" and row.attempts == 3 and len(p["venue"].open_orders()) == 1
    assert p["clock"].slept[:2] == [0.5, 1]


def test_rate_limited_submit_waits_and_succeeds(p):
    p["venue"].faults.rate_limit = 1
    ps, ms = _ctx(p)
    row = p["service"].submit(_intent("aiq-rl-0001"), ps, ms, T0)
    assert row.status == "NEW" and 1.0 in p["clock"].slept


def test_connectivity_loss_marks_unknown_engages_kill_switch_and_resolves(p):
    p["venue"].faults.unavailable = True
    ps, ms = _ctx(p)
    svc = p["service"]
    rows = [svc.submit(_intent(f"aiq-down-{i:04d}"), ps, ms, T0) for i in range(3)]
    assert all(r.status == "SUBMIT_UNKNOWN" and r.attempts == 4 for r in rows)
    assert p["kill"].mode is Mode.HALT_NEW_ORDERS                # 3 consecutive venue failures
    assert svc.submit(_intent("aiq-down-9999"), ps, ms, T0).status == "RISK_REJECTED"   # halted: nothing sent
    p["venue"].faults.unavailable = False
    svc.sync(T0)
    assert all(svc.order(r.client_order_id).status == "REJECTED" for r in rows)   # confirmed absent at venue
    with pytest.raises(PermissionError):
        p["kill"].release("execution_service", "auto")              # only the owner may release
    p["kill"].release("owner", "venue back")
    assert p["kill"].mode is Mode.NORMAL


def test_partial_fill_then_cancel_keeps_fills_and_releases_funds(p):
    ps, ms = _ctx(p)
    svc, v = p["service"], p["venue"]
    svc.submit(_intent("aiq-part-0001", qty=3.0, stop=99.0), ps, ms, T0)
    v.process_bar(bar(0, qv=15000))
    svc.sync(T0 + timedelta(hours=1))
    o = svc.order("aiq-part-0001")
    assert o.status == "PARTIALLY_FILLED" and 0 < o.filled_qty < 3
    o = svc.cancel("aiq-part-0001", T0 + timedelta(hours=1), "test")
    assert o.status == "CANCELED" and o.filled_qty == pytest.approx(1.5)
    assert v.balances()["USDT"][1] == pytest.approx(0.0)
    assert svc.reconcile(T0 + timedelta(hours=1))["ok"]


def test_fills_are_copied_once_and_reconcile(p):
    ps, ms = _ctx(p)
    svc, v = p["service"], p["venue"]
    svc.submit(_intent("aiq-fill-0001", qty=2.0, stop=99.0), ps, ms, T0)
    v.process_bar(bar(0))
    svc.sync(T0)
    svc.sync(T0)                                   # idempotent
    assert len(p["tracker"].fills()) == 1
    assert p["tracker"].book()["positions"] == {"BTCUSDT": pytest.approx(2.0)}
    assert svc.reconcile(T0)["ok"]


def test_reconciliation_mismatch_is_incident_and_halts(p):
    from aiq.execution.paper_venue import VenueBalanceRow
    with p["sf"].begin() as s:      # an out-of-band balance change on the venue
        s.get(VenueBalanceRow, ("paper-default", "USDT")).free -= 500.0
    r = p["service"].reconcile(T0)
    assert not r["ok"] and r["diffs"][0]["asset"] == "USDT"
    assert p["kill"].mode is Mode.HALT_NEW_ORDERS
    assert any(e["severity"] == "incident" for e in p["service"].events(["reconciliation"]))


def test_pending_submit_after_crash_is_sent_or_expired(p):
    from aiq.execution.service import ExecOrderRow
    svc = p["service"]
    for coid, age in (("aiq-crash-young", 60), ("aiq-crash-old0", 3600)):
        with p["sf"].begin() as s:
            s.add(ExecOrderRow(client_order_id=coid, account="paper-default", environment="paper", strategy_id="s1",
                               strategy_version=1, purpose="rebalance", symbol="BTCUSDT", side="buy", type="MARKET",
                               requested_qty=1.0, quantity=1.0, status="PENDING_SUBMIT",
                               decision_ts=T0 - timedelta(seconds=age), created_at=T0 - timedelta(seconds=age),
                               updated_at=T0))
    svc.sync(T0)
    assert svc.order("aiq-crash-young").status == "NEW"
    assert svc.order("aiq-crash-old0").status == "EXPIRED"
    assert len(p["venue"].open_orders()) == 1


def test_client_order_ids_are_deterministic_and_exchange_compatible():
    a = client_order_id("acct", "s1", "cfg", "BTCUSDT", "2026-01-01T00:00:00+00:00", "buy")
    assert a == client_order_id("acct", "s1", "cfg", "BTCUSDT", "2026-01-01T00:00:00+00:00", "buy")
    assert a != client_order_id("acct", "s1", "cfg", "BTCUSDT", "2026-01-01T01:00:00+00:00", "buy")
    assert len(a) <= 36


def test_live_environment_and_real_venues_are_refused(tmp_path):
    from aiq.config import Settings
    from aiq.execution.service import ExecutionService
    with pytest.raises(ValueError):
        Settings(environment="live")      # fails closed without owner authorisation
    p = stack(tmp_path)
    with pytest.raises(PermissionError):
        ExecutionService(p["sf"], p["venue"], p["risk"], p["tracker"], account="x", environment="live")

    class RealVenue:
        simulated = False

        def rules(self):
            return {}
    with pytest.raises(PermissionError):
        ExecutionService(p["sf"], RealVenue(), p["risk"], p["tracker"], account="x")
