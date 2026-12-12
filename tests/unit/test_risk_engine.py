from datetime import UTC, datetime, timedelta

import pytest

from aiq.config import load_yaml
from aiq.risk.engine import KillSwitch, MarketState, Mode, OrderIntent, PortfolioState, RiskEngine, RiskLimits
from tests.conftest import REPO

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
LIMITS = RiskLimits(**load_yaml(REPO / "config" / "risk" / "limits.v1.yaml"))


def engine(**kw):
    return RiskEngine(LIMITS, **kw)


def port(**kw):
    base = dict(equity=100_000, cash=100_000, positions={}, prices={"BTCUSDT": 50_000, "ETHUSDT": 3_000},
                day_start_equity=100_000, peak_equity=100_000)
    return PortfolioState(**{**base, **kw})


def mkt(age_s=60):
    t = NOW - timedelta(seconds=age_s)
    return MarketState(last_bar_close_time={"BTCUSDT": t, "ETHUSDT": t})


def intent(cid="order-0001", **kw):
    base = dict(client_order_id=cid, strategy_id="s", strategy_version=1, environment="paper", symbol="BTCUSDT",
                side="buy", quantity=0.1, stop_price=49_000, timeframe="1h")
    return OrderIntent(**{**base, **kw})


def test_valid_order_approved_and_sizing_respects_limit():
    e = engine()
    q = e.max_quantity_for_risk(50_000, 49_000, 100_000)
    d = e.evaluate(intent(quantity=q * 0.999), port(), mkt(), NOW)
    assert d.approved, d.reasons
    assert not e.evaluate(intent(cid="order-0002", quantity=q * 1.1), port(), mkt(), NOW).approved


@pytest.mark.parametrize("case,kw,expect", [
    ("stale", {"m": mkt(age_s=10_000)}, "stale market data"),
    ("daily_loss", {"p": port(equity=98_900, cash=98_900)}, "daily loss"),
    ("drawdown", {"p": port(equity=89_000, cash=89_000, day_start_equity=89_000)}, "drawdown"),
    ("no_stop", {"o": intent(stop_price=None)}, "protective stop"),
    ("short", {"o": intent(side="sell")}, "short selling disabled"),
    ("leverage", {"o": intent(quantity=3, stop_price=49_990)}, "insufficient cash"),
    ("live", {"o": intent(environment="live")}, "live trading is not enabled"),
    ("tiny", {"o": intent(quantity=0.0001)}, "below minimum"),
])
def test_deterministic_rejections(case, kw, expect):
    d = engine().evaluate(kw.get("o", intent()), kw.get("p", port()), kw.get("m", mkt()), NOW)
    assert not d.approved and any(expect in r for r in d.reasons), d.reasons


def test_missing_data_fails_closed():
    d = engine().evaluate(intent(symbol="SOLUSDT"), port(), mkt(), NOW)
    assert not d.approved and any("fail closed" in r for r in d.reasons)


def test_duplicate_client_order_id_rejected():
    e = engine()
    q = e.max_quantity_for_risk(50_000, 49_000, 100_000) * 0.9
    assert e.evaluate(intent(quantity=q), port(), mkt(), NOW).approved
    d = e.evaluate(intent(quantity=q), port(), mkt(), NOW)
    assert not d.approved and "duplicate client_order_id" in d.reasons


def test_kill_switch_modes():
    ks = KillSwitch()
    e = engine(kill_switch=ks)
    ks.engage(Mode.HALT_NEW_ORDERS, "risk_guardian", "test")
    assert not e.evaluate(intent(), port(), mkt(), NOW).approved
    ks.engage(Mode.FLATTEN, "risk_guardian", "test")
    p = port(positions={"BTCUSDT": 0.5}, cash=75_000)
    assert e.evaluate(intent(cid="sell-0001", side="sell", quantity=0.5), p, mkt(), NOW).approved
    assert not e.evaluate(intent(cid="buy-00002"), p, mkt(), NOW).approved
    with pytest.raises(PermissionError):
        ks.release("risk_guardian", "agent tries to resume")
    ks.release("owner", "resume")
    assert ks.mode is Mode.NORMAL


def test_correlated_exposure():
    p = port(positions={"ETHUSDT": 24}, cash=28_000)  # 72k in ETH
    e = engine()
    d = e.evaluate(intent(quantity=0.1, stop_price=49_500), p, mkt(), NOW)
    assert not d.approved and any("correlated" in r for r in d.reasons)
