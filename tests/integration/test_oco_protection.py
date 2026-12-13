"""Integration review of PR #8: OCO exit protection, suspension policy, risk-reducing invariants, owner-only cancel-all.

SYNTHETIC prices and bars (software behaviour only, never trading evidence). Stops are simulated on bar lows: they do
NOT guarantee a maximum loss (gaps fill below the stop)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from aiq.config import load_yaml
from aiq.execution.models import Bar, OrderRejected, OrderRequest, OrderType, load_markets
from aiq.execution.paper_venue import FaultPlan, PaperVenue, child_stop_id
from aiq.registry.db import make_session_factory
from aiq.risk.engine import Mode, OrderIntent, PortfolioState, RiskEngine, RiskLimits
from aiq.security.owner_auth import OwnerAuthError
from tests.conftest import REPO
from tests.paper_support import PARAMS, SPEC, bar_close, hourly, make_paper_strategy, stack

T0 = datetime(2026, 1, 1, 10, tzinfo=UTC)
RULES, _ = load_markets(REPO / "config" / "markets" / "binance_spot.yaml")
LIMITS = RiskLimits(**load_yaml(REPO / "config" / "risk" / "limits.v1.yaml"))


def _bar(i, o=100.0, low=None, qv=1e9):
    ts = T0 + timedelta(hours=i)
    return Bar(symbol="BTCUSDT", timeframe="1h", ts=ts, close_time=ts + timedelta(hours=1), open=o,
               high=o + 1, low=o - 0.5 if low is None else low, close=o, quote_volume=qv)


@pytest.fixture
def pos(tmp_path):
    """Venue with 1.0 BTC held and protected by a venue-attached stop at 90."""
    v = PaperVenue(make_session_factory(f"sqlite:///{tmp_path / 'v.db'}"), RULES, account="oco",
                   faults=FaultPlan(), orders_per_second=1e6)
    v.fund("USDT", 1_000_000.0)
    v.mark_price("BTCUSDT", T0, 100.0)
    v.place_order(OrderRequest(client_order_id="buy-entry-0001", symbol="BTCUSDT", side="buy",
                               type=OrderType.MARKET, quantity=1.0, attached_stop_price=90.0), T0)
    v.process_bar(_bar(0))
    stop = child_stop_id("buy-entry-0001")
    assert v.get_order(stop).quantity == pytest.approx(1.0)
    return v, stop


def _exit(v, qty, cid="exit-oco-0001", t=T0 + timedelta(hours=1, minutes=1)):
    return v.place_order(OrderRequest(client_order_id=cid, symbol="BTCUSDT", side="sell", type=OrderType.MARKET,
                                      quantity=qty, oco_with=pos_stop(v)), t)


def pos_stop(v):
    return child_stop_id("buy-entry-0001")


def _btc(v):
    free, locked = v.balances().get("BTC", (0.0, 0.0))
    return free + locked


def test_oco_exit_needs_no_free_units_and_stop_protects_until_fill(pos):
    v, stop = pos
    assert v.balances()["BTC"][0] == pytest.approx(0.0)        # every unit is locked by the stop
    _exit(v, 1.0)                                                # accepted: shares the stop's units
    assert v.get_order(stop).quantity == pytest.approx(1.0)      # stop untouched while the exit is only working
    v.process_bar(_bar(2, o=101))
    assert v.get_order("exit-oco-0001").status.value == "FILLED"
    assert v.get_order(stop).status.value in ("CANCELED", "FILLED") and _btc(v) == pytest.approx(0.0)


def test_partial_exit_fill_reduces_stop_by_exactly_the_filled_quantity(pos):
    v, stop = pos
    _exit(v, 1.0)
    v.process_bar(_bar(2, o=100.0, qv=100.0 * 0.4 / 0.01))       # participation budget: 0.4 BTC this bar
    ex, st = v.get_order("exit-oco-0001"), v.get_order(stop)
    assert ex.filled_qty == pytest.approx(0.4) and st.quantity - st.filled_qty == pytest.approx(0.6)
    assert _btc(v) == pytest.approx(0.6)                         # the unsold 0.6 stays protected
    v.process_bar(_bar(3, o=100.0))
    assert _btc(v) == pytest.approx(0.0)


def test_simultaneous_exit_and_stop_trigger_never_oversell(pos):
    v, stop = pos
    _exit(v, 1.0)
    # exit fills 0.3 at the open (volume budget), the bar then crashes through the stop
    v.process_bar(_bar(2, o=95.0, low=80.0, qv=95.0 * 0.6 / 0.01))
    ex, st = v.get_order("exit-oco-0001"), v.get_order(stop)
    sold = ex.filled_qty + st.filled_qty
    assert sold <= 1.0 + 1e-12 and _btc(v) == pytest.approx(1.0 - sold)
    assert v.balances()["BTC"][0] >= -1e-12 and v.balances()["BTC"][1] >= -1e-12
    v.process_bar(_bar(3, o=80.0, low=79.0))
    assert _btc(v) == pytest.approx(0.0)
    assert v.get_order("exit-oco-0001").filled_qty + v.get_order(stop).filled_qty == pytest.approx(1.0)


def test_gap_below_stop_fills_once(pos):
    v, stop = pos
    _exit(v, 1.0)
    v.process_bar(_bar(2, o=70.0, low=60.0))                     # opens far below the stop
    assert _btc(v) == pytest.approx(0.0)
    assert v.get_order("exit-oco-0001").filled_qty + v.get_order(stop).filled_qty == pytest.approx(1.0)


def test_rejected_exit_leaves_the_stop_untouched(pos):
    v, stop = pos
    v.faults.reject_sells = 1
    with pytest.raises(OrderRejected):
        _exit(v, 1.0)
    assert v.get_order(stop).quantity == pytest.approx(1.0)
    with pytest.raises(OrderRejected):                            # cannot exceed the stop's open quantity
        _exit(v, 1.5, cid="exit-oco-0002")
    _exit(v, 0.7, cid="exit-oco-0003")
    with pytest.raises(OrderRejected):                            # two exits cannot claim the same units
        _exit(v, 0.7, cid="exit-oco-0004")


def test_oco_state_survives_a_restart(pos, tmp_path):
    v, stop = pos
    _exit(v, 1.0)
    v2 = PaperVenue(v.sf, RULES, account="oco", faults=FaultPlan(), orders_per_second=1e6)   # new process
    v2.process_bar(_bar(2, o=95.0, low=80.0, qv=95.0 * 0.6 / 0.01))
    v2.process_bar(_bar(3, o=80.0))
    assert _btc(v2) == pytest.approx(0.0)


def test_cancelling_the_stop_cancels_its_exits_and_amend_cannot_strand_them(pos):
    v, stop = pos
    _exit(v, 0.6)
    with pytest.raises(OrderRejected):
        v.amend_quantity(stop, 0.5, T0 + timedelta(hours=1))
    v.cancel_order(stop, T0 + timedelta(hours=1))
    assert v.get_order("exit-oco-0001").status.value == "CANCELED"


# ---- risk-reducing invariants ------------------------------------------------------------------------------------
def _intent(side="sell", qty=1.0):
    return OrderIntent(client_order_id=f"r-{side}-{qty}-{datetime.now().timestamp()}", strategy_id="s", strategy_version=1,
                       environment="paper", symbol="BTCUSDT", side=side, quantity=qty, timeframe="1h")


def _port(q):
    return PortfolioState(equity=100_000, cash=100_000 - q * 100, positions={"BTCUSDT": q} if q else {},
                          prices={"BTCUSDT": 100.0}, day_start_equity=100_000, peak_equity=100_000)


@pytest.mark.parametrize("side,qty,held,reserved,ok", [
    ("sell", 1.0, 1.0, 0.0, True), ("sell", 1.01, 1.0, 0.0, False), ("sell", 0.6, 1.0, 0.5, False),
    ("buy", 0.1, 1.0, 0.0, False), ("sell", 0.1, 0.0, 0.0, False)])
def test_reducing_orders_cannot_increase_reverse_or_exceed_the_position(side, qty, held, reserved, ok):
    r = RiskEngine(LIMITS)
    assert r.evaluate_reducing(_intent(side, qty), _port(held), reserved_sells=reserved).approved is ok


def test_cancel_and_halt_allows_only_protective_stops():
    r = RiskEngine(LIMITS)
    r.kill.engage(Mode.CANCEL_AND_HALT, "risk_guardian", "t")
    assert not r.evaluate_reducing(_intent(), _port(1.0)).approved
    assert r.evaluate_reducing(_intent(), _port(1.0), protective=True).approved
    r.kill.engage(Mode.HALT_NEW_ORDERS, "owner", "t")
    assert r.evaluate_reducing(_intent(), _port(1.0)).approved


# ---- engine level --------------------------------------------------------------------------------------------------
@pytest.fixture
def held(tmp_path):
    df = hourly()
    p = stack(tmp_path, df, faults=FaultPlan())
    sid = make_paper_strategy(p["reg"])
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    i = 100
    while not p["tracker"].book()["positions"] and i < 380:
        p["engine"].step(bar_close(df, i))
        i += 1
    p["engine"].step(bar_close(df, i))
    return p, df, sid, i + 1


def _covered(p, sid):
    return sum(o.quantity - o.filled_qty for o in p["service"].open_order_for(sid, "BTCUSDT", "STOP_MARKET"))


def _held(p, sid):
    return p["tracker"].book()["strategy_positions"].get(sid, {}).get("BTCUSDT", 0.0)


def test_flatten_keeps_full_protection_until_the_exit_is_confirmed(held):
    p, df, sid, i = held
    now = bar_close(df, i - 1, eps_s=600)
    p["kill"].engage(Mode.FLATTEN, "risk_guardian", "t")
    p["engine"].step(now)
    exits = [o for o in p["service"].open_order_for(sid, "BTCUSDT") if o.oco_with]
    assert exits and _covered(p, sid) == pytest.approx(_held(p, sid))     # no hand-over gap
    p["engine"].step(bar_close(df, i))
    p["engine"].step(bar_close(df, i + 1))
    assert p["tracker"].book()["positions"] == {}
    assert p["service"].reconcile(bar_close(df, i + 1))["ok"]


def test_cancel_and_halt_preserves_and_tops_up_protection(held):
    p, df, sid, i = held
    now = bar_close(df, i)
    for o in p["service"].open_order_for(sid, "BTCUSDT", "STOP_MARKET"):   # protection lost (e.g. operator)
        p["service"].cancel(o.client_order_id, now, "t")
    p["kill"].engage(Mode.CANCEL_AND_HALT, "risk_guardian", "t")
    rep = p["engine"].step(now)
    assert rep["protection"][sid]["status"] == "stop_topped_up"            # a protective stop is still allowed
    assert _covered(p, sid) == pytest.approx(_held(p, sid))
    assert all(o.side == "sell" for o in p["service"].orders({"NEW", "PARTIALLY_FILLED", "PENDING_SUBMIT"}))


def test_halt_new_orders_preserves_protective_orders(held):
    p, df, sid, i = held
    p["kill"].engage(Mode.HALT_NEW_ORDERS, "risk_guardian", "t")
    p["engine"].step(bar_close(df, i))
    assert _covered(p, sid) == pytest.approx(_held(p, sid))


def test_cancel_all_including_protective_needs_a_signed_owner_token(held, owner):
    p, df, sid, i = held
    now = bar_close(df, i)
    ver = owner.verifier(p["sf"])
    with pytest.raises(OwnerAuthError):
        p["engine"].cancel_all_including_protective("{}", ver, now, "try")
    with pytest.raises(OwnerAuthError):                                      # token for another account
        p["engine"].cancel_all_including_protective(
            owner.token("kill_switch.cancel_all_protective", {"account": "other"}), ver, now, "try")
    assert _covered(p, sid) > 0
    out = p["engine"].cancel_all_including_protective(
        owner.token("kill_switch.cancel_all_protective", {"account": p["engine"].account}), ver, now, "owner drill")
    assert "UNPROTECTED" in out["consequences"] and _covered(p, sid) == 0
    ev = [e for e in p["service"].events() if e["kind"] == "protective_orders_cancelled"]
    assert ev and ev[0]["severity"] == "incident"


def test_crash_between_exit_acceptance_and_fill_keeps_protection(held):
    """The process dies after the OCO exit was accepted: a new process sees exit + stop at the venue, the units stay
    protected, and the exit completes on the next bar."""
    p, df, sid, i = held
    now = bar_close(df, i - 1, eps_s=600)
    p["kill"].engage(Mode.FLATTEN, "risk_guardian", "t")
    p["engine"].step(now)
    from aiq.execution.paper_runtime import build_paper
    from aiq.registry.db import Registry
    sf2 = make_session_factory(str(p["sf"].kw["bind"].url))                  # same database, fresh objects
    q = build_paper(p["settings"], sf2, Registry(sf2), feed=p["feed"], faults=FaultPlan(),
                    sleeper=p["clock"].sleep, venue_clock=p["clock"])
    assert _covered(q, sid) == pytest.approx(_held(q, sid))
    q["engine"].step(bar_close(df, i))
    q["engine"].step(bar_close(df, i + 1))
    assert q["tracker"].book()["positions"] == {}
