"""Allocator caps, forward validation, durable kill switch, archive feed (offline). SYNTHETIC data only."""
from __future__ import annotations

import hashlib
import io
import zipfile

import httpx
import pandas as pd
import pytest

from aiq.backtesting.costs import CostModel
from aiq.config import load_yaml
from aiq.market_data.live_feed import ArchiveBarFeed, FeedUnavailable
from aiq.portfolio.allocator import inverse_vol_weights
from aiq.registry.db import make_session_factory
from aiq.research.spec import ComposedStrategy, StrategySpec
from aiq.risk.engine import Mode, RiskLimits
from aiq.risk.persistence import PersistentKillSwitch
from aiq.validation.forward import forward_validate
from tests.conftest import REPO, synthetic_ohlcv

LIMITS = RiskLimits(**load_yaml(REPO / "config" / "risk" / "limits.v1.yaml"))
FWD = load_yaml(REPO / "config" / "paper.yaml")["forward_validation"]


def test_inverse_vol_weights_respect_position_group_and_gross_caps():
    w = inverse_vol_weights({"a": 0.4, "b": 0.8, "c": float("nan")}, {"a": "BTCUSDT", "b": "ETHUSDT", "c": "BTCUSDT"},
                            LIMITS)
    assert w["c"] == 0.0
    assert w["a"] <= LIMITS.max_position_pct / 100 + 1e-12
    assert w["a"] + w["b"] <= LIMITS.max_correlated_exposure_pct / 100 + 1e-12
    assert w["a"] > w["b"]                                   # lower volatility -> more capital
    assert inverse_vol_weights({"x": float("nan")}, {"x": "BTCUSDT"}, LIMITS) == {"x": 0.0}


def test_forward_validation_only_uses_bars_after_forward_start():
    df = synthetic_ohlcv(n=800, freq="1D")
    strat = ComposedStrategy(StrategySpec(entry="price_above_ma", exit="signal_off", symbol="BTCUSDT", timeframe="1d"),
                             e_n=50)
    fs = df.index[700]
    r = forward_validate(strat, df, "1d", fs, FWD, CostModel())
    assert r["forward_bars"] == 100 and r["status"] in ("PASS", "FAIL", "INSUFFICIENT_DATA")
    assert r["metrics"]["n_fills"] >= 0
    short = forward_validate(strat, df, "1d", df.index[780], FWD, CostModel())
    assert short["status"] == "INSUFFICIENT_DATA"                   # < 90 forward days
    # changing pre-forward history (warm-up) beyond the indicator window cannot change forward evidence
    df2 = df.copy()
    df2.iloc[:500, :4] *= 1.5
    assert forward_validate(strat, df2, "1d", fs, FWD, CostModel())["metrics"] == r["metrics"]


def test_kill_switch_is_durable_and_owner_only(tmp_path, owner):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'k.db'}")
    k = PersistentKillSwitch(sf, "paper:test", verifier=owner.verifier(sf))
    k.engage(Mode.CANCEL_AND_HALT, "risk_guardian", "drill")
    assert PersistentKillSwitch(sf, "paper:test").mode is Mode.CANCEL_AND_HALT   # survives a restart
    with pytest.raises(PermissionError):
        k.release("research", "x")
    with pytest.raises(PermissionError):
        k.release("owner", "ok")                                  # claim only, no signed token
    tok = owner.token("kill_switch.release", {"scope": "paper:test"})
    k.release("owner", "ok", tok)
    assert PersistentKillSwitch(sf, "paper:test").mode is Mode.NORMAL
    k.engage(Mode.HALT_NEW_ORDERS, "risk_guardian", "again")
    with pytest.raises(PermissionError):                          # single use: a replayed token is refused
        k.release("owner", "replay", tok)
    assert PersistentKillSwitch(sf, "paper:test").mode is Mode.HALT_NEW_ORDERS
    assert [e["mode"] for e in k.events()] == ["CANCEL_AND_HALT", "NORMAL", "HALT_NEW_ORDERS"]


def _zip_csv(rows: list[list]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x.csv", "\n".join(",".join(map(str, r)) for r in rows))
    return buf.getvalue()


def test_archive_feed_verifies_checksums_and_fails_closed(tmp_path, monkeypatch):
    from aiq.market_data import live_feed
    df = synthetic_ohlcv(n=60, freq="1D", start="2026-10-01")
    monkeypatch.setattr(live_feed, "load_dataset", lambda *_: (df, "synthetic"))
    day = pd.Timestamp("2026-11-30", tz="UTC")
    ms = int(day.timestamp() * 1e6)
    blob = _zip_csv([[ms, 1, 2, 0.5, 1.5, 10, ms + 86399999999, 15, 7, 1, 1, 0]])
    good = hashlib.sha256(blob).hexdigest()
    sums = {"ok": good, "bad": "0" * 64}

    def handler(mode):
        def h(req: httpx.Request) -> httpx.Response:
            u = str(req.url)
            if "prefix=" in u:
                return httpx.Response(200, text="<Key>data/spot/daily/klines/BTCUSDT/1d/BTCUSDT-1d-2026-11-30.zip</Key>")
            if u.endswith(".CHECKSUM"):
                return httpx.Response(200, text=f"{sums[mode]}  BTCUSDT-1d-2026-11-30.zip")
            return httpx.Response(200, content=blob)
        return h
    feed = ArchiveBarFeed(tmp_path, client=httpx.Client(transport=httpx.MockTransport(handler("ok"))))
    bars = feed.closed_bars("BTCUSDT", "1d", pd.Timestamp("2026-12-02", tz="UTC").to_pydatetime(), 5)
    assert bars.index[-1] == day and bars["close"].iloc[-1] == 1.5
    bad = ArchiveBarFeed(tmp_path / "b", client=httpx.Client(transport=httpx.MockTransport(handler("bad"))))
    monkeypatch.setattr("aiq.market_data.binance_vision.time.sleep", lambda *_: None)
    with pytest.raises(FeedUnavailable, match="checksum"):
        bad.closed_bars("BTCUSDT", "1d", pd.Timestamp("2026-12-02", tz="UTC").to_pydatetime(), 5)
