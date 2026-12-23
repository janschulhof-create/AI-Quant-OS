"""Helpers for paper trading tests. All market data here is SYNTHETIC (software tests only)."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pandas as pd

from aiq.config import Settings
from aiq.execution.paper_runtime import build_paper
from aiq.market_data.live_feed import FrameFeed
from aiq.registry.db import Registry, make_session_factory
from aiq.registry.lifecycle import Actor, State
from aiq.research.spec import StrategySpec
from tests.conftest import REPO, synthetic_ohlcv

SPEC = {"entry": "price_above_ma", "exit": "signal_off", "filter": "none", "sizing": "binary",
        "symbol": "BTCUSDT", "timeframe": "1h"}
PARAMS = {"e_n": 50}


class Clock:
    """Deterministic clock + sleeper: sleeping advances time instead of blocking."""

    def __init__(self) -> None:
        self.t = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


def hourly(n=400, seed=3, start="2026-01-01", vol=0.006, quote_volume=1e9) -> pd.DataFrame:
    df = synthetic_ohlcv(n=n, seed=seed, freq="1h", start=start, drift=0.0004, vol=vol)
    df["quote_volume"] = quote_volume
    return df


def make_paper_strategy(reg: Registry, sid: str = "gen:test-paper-1") -> str:
    reg.register_strategy(sid, "composed", f"synthetic test strategy {sid}", "test", "test", [])
    for st in (State.SPECIFIED, State.IMPLEMENTED, State.BACKTESTED):
        reg.transition(sid, st, Actor.RESEARCH, "test")
    reg.transition(sid, State.VALIDATED, Actor.CRITIC, "test")
    reg.transition(sid, State.PAPER_TRADING, Actor.CRITIC, "test")
    return sid


def stack(tmp_path: Path, df: pd.DataFrame | None = None, faults=None, db: str = "paper.db", feed=None,
          url: str | None = None):
    url = url or f"sqlite:///{tmp_path / db}"
    s = Settings(database_url=url, data_dir=tmp_path / "data", config_dir=REPO / "config")
    sf = make_session_factory(url)
    reg = Registry(sf)
    clock = Clock()
    feed = feed or FrameFeed({("BTCUSDT", "1h"): df if df is not None else hourly()})
    p = build_paper(s, sf, reg, feed=feed, faults=faults, sleeper=clock.sleep, venue_clock=clock)
    p.update(reg=reg, sf=sf, clock=clock, feed=feed, settings=s)
    return p


def bar_close(df: pd.DataFrame, i: int, eps_s: int = 60):
    return (df.index[i] + pd.Timedelta("1h") + timedelta(seconds=eps_s)).to_pydatetime()


def spec() -> StrategySpec:
    return StrategySpec(**SPEC)
