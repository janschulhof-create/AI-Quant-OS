"""Strategy grammar: executable, data-only strategy specifications.

New hypotheses (from the deterministic generator or from LLM agents) are expressed as a StrategySpec built from a
closed set of causal components. A spec is compiled into a ComposedStrategy; no generated code is executed, so
there is no code-injection surface and every component is unit-tested for look-ahead bias.

Structure = entry signal + exit rule + regime filter + position sizing, applied to one symbol and timeframe.
The structure defines the hypothesis (fingerprint); numeric parameters are optimised on development data.
"""
from __future__ import annotations

import hashlib
import itertools
import json
from enum import StrEnum
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..strategies.base import Strategy
from ..strategies.indicators import atr, realized_vol, rsi, sma


class Entry(StrEnum):
    ma_cross = "ma_cross"                      # fast SMA > slow SMA
    price_above_ma = "price_above_ma"          # close > SMA(n)
    donchian_high = "donchian_high"            # close > prior n-bar high
    tsmom = "tsmom"                            # n-bar return > 0
    rsi_oversold = "rsi_oversold"              # RSI(n) < threshold (mean reversion)
    bollinger_low = "bollinger_low"            # close < SMA - k*sd (mean reversion)
    atr_breakout = "atr_breakout"              # close > SMA + k*ATR
    vol_squeeze_breakout = "vol_squeeze_breakout"  # low-volatility regime then close > prior n-bar high
    pullback_in_uptrend = "pullback_in_uptrend"    # close > SMA(long) and RSI(short) < threshold


class Exit(StrEnum):
    signal_off = "signal_off"        # leave when the entry condition stops holding
    ma_exit = "ma_exit"              # close < SMA(n)
    donchian_low = "donchian_low"    # close < prior n-bar low
    trailing_atr = "trailing_atr"    # close < highest close since entry - k*ATR
    time_stop = "time_stop"          # leave after n bars
    rsi_recovery = "rsi_recovery"    # RSI(14) > level


class Filter(StrEnum):
    none = "none"
    trend = "trend"                  # close > SMA(n)
    low_vol = "low_vol"              # realized-vol percentile below q
    trend_and_low_vol = "trend_and_low_vol"


class Sizing(StrEnum):
    binary = "binary"                # 100% when in position
    vol_target = "vol_target"        # min(1, target_vol / realised_vol)


# Parameter search spaces per component (small grids; the structure is the hypothesis).
ENTRY_SPACE: dict[Entry, dict[str, list]] = {
    Entry.ma_cross: {"e_fast": [10, 20, 50], "e_slow": [100, 200]},
    Entry.price_above_ma: {"e_n": [50, 100, 200]},
    Entry.donchian_high: {"e_n": [20, 55, 100]},
    Entry.tsmom: {"e_n": [30, 60, 120]},
    Entry.rsi_oversold: {"e_n": [7, 14], "e_th": [25, 30]},
    Entry.bollinger_low: {"e_n": [20, 40], "e_k": [2.0, 2.5]},
    Entry.atr_breakout: {"e_n": [20, 40], "e_k": [1.5, 2.5]},
    Entry.vol_squeeze_breakout: {"e_n": [20, 55], "e_q": [0.3, 0.5]},
    Entry.pullback_in_uptrend: {"e_long": [100, 200], "e_th": [30, 40]},
}
EXIT_SPACE: dict[Exit, dict[str, list]] = {
    Exit.signal_off: {},
    Exit.ma_exit: {"x_n": [20, 50]},
    Exit.donchian_low: {"x_n": [10, 20]},
    Exit.trailing_atr: {"x_k": [2.0, 3.0]},
    Exit.time_stop: {"x_n": [10, 30]},
    Exit.rsi_recovery: {"x_lvl": [55, 65]},
}
FILTER_SPACE: dict[Filter, dict[str, list]] = {
    Filter.none: {},
    Filter.trend: {"f_n": [100, 200]},
    Filter.low_vol: {"f_q": [0.7]},
    Filter.trend_and_low_vol: {"f_n": [200], "f_q": [0.8]},
}
SIZING_SPACE: dict[Sizing, dict[str, list]] = {Sizing.binary: {}, Sizing.vol_target: {"s_target": [0.4]}}
MEAN_REVERSION = {Entry.rsi_oversold, Entry.bollinger_low, Entry.pullback_in_uptrend}
VOL_WINDOW, VOL_LOOKBACK = 30, 365
GRID_CAP = 32


class StrategySpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    entry: Entry
    exit: Exit
    filter: Filter = Filter.none
    sizing: Sizing = Sizing.binary
    symbol: str = Field(pattern=r"^[A-Z0-9]{5,20}$")
    timeframe: str = Field(pattern=r"^(1h|4h|1d)$")

    @model_validator(mode="after")
    def _coherent(self):
        if self.exit is Exit.signal_off and self.entry in MEAN_REVERSION:
            raise ValueError("mean-reversion entries need an explicit exit (signal_off would exit immediately)")
        return self

    def structure(self) -> dict:
        return {"entry": self.entry.value, "exit": self.exit.value, "filter": self.filter.value,
                "sizing": self.sizing.value, "symbol": self.symbol, "timeframe": self.timeframe}

    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(self.structure(), sort_keys=True).encode()).hexdigest()

    def strategy_id(self) -> str:
        return "gen:" + self.fingerprint()[:16]

    def describe(self) -> str:
        return (f"entry={self.entry.value} exit={self.exit.value} filter={self.filter.value} "
                f"sizing={self.sizing.value} on {self.symbol} {self.timeframe}")

    def param_grid(self) -> dict[str, list]:
        g = {**ENTRY_SPACE[self.entry], **EXIT_SPACE[self.exit], **FILTER_SPACE[self.filter],
             **SIZING_SPACE[self.sizing]}
        # Cap the grid deterministically: shrink the longest lists from the end until the product fits.
        g = {k: list(v) for k, v in g.items()}
        while int(np.prod([len(v) for v in g.values()] or [1])) > GRID_CAP:
            k = max(g, key=lambda key: len(g[key]))
            g[k] = g[k][:-1]
        return g

    def default_params(self) -> dict:
        return {k: v[len(v) // 2] for k, v in self.param_grid().items()}


def _pct_rank(vol: pd.Series) -> pd.Series:
    return vol.rolling(VOL_LOOKBACK, min_periods=VOL_WINDOW).rank(pct=True)


class ComposedStrategy(Strategy):
    """Strategy compiled from a StrategySpec. All components are causal (decision at bar close)."""
    name = "composed"
    family = "composed"
    rationale = "Generated from the strategy grammar; see spec."
    source = "aiq.research.spec grammar"
    known_weaknesses: list[str] = []
    default_params: dict[str, Any] = {}
    param_grid: dict[str, list] = {}

    def __init__(self, spec: StrategySpec, **params: Any):
        self.spec = spec
        grid = spec.param_grid()
        unknown = set(params) - set(grid)
        if unknown:
            raise ValueError(f"unknown params {unknown}")
        self.params = {**spec.default_params(), **params}
        if spec.entry is Entry.ma_cross and self.params["e_fast"] >= self.params["e_slow"]:
            raise ValueError("e_fast must be < e_slow")

    @property
    def warmup(self) -> int:
        ints = [v for v in self.params.values() if isinstance(v, int)]
        extra = VOL_LOOKBACK if self.spec.filter in (Filter.low_vol, Filter.trend_and_low_vol) or \
            self.spec.entry is Entry.vol_squeeze_breakout else 0
        return max(ints + [VOL_WINDOW]) + extra

    def config_hash(self) -> str:
        blob = json.dumps({"spec": self.spec.structure(), "params": self.params, "code": self.code_hash()},
                          sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]

    @classmethod
    def code_hash(cls) -> str:
        import inspect
        import sys
        return hashlib.sha256(inspect.getsource(sys.modules[__name__]).encode()).hexdigest()[:16]

    # ---- components
    def _entry(self, df: pd.DataFrame) -> pd.Series:
        c, p, e = df["close"], self.params, self.spec.entry
        if e is Entry.ma_cross:
            return sma(c, p["e_fast"]) > sma(c, p["e_slow"])
        if e is Entry.price_above_ma:
            return c > sma(c, p["e_n"])
        if e is Entry.donchian_high:
            return c > df["high"].rolling(p["e_n"], min_periods=p["e_n"]).max().shift(1)
        if e is Entry.tsmom:
            return c / c.shift(p["e_n"]) - 1 > 0
        if e is Entry.rsi_oversold:
            return rsi(c, p["e_n"]) < p["e_th"]
        if e is Entry.bollinger_low:
            m = sma(c, p["e_n"])
            return c < m - p["e_k"] * c.rolling(p["e_n"], min_periods=p["e_n"]).std()
        if e is Entry.atr_breakout:
            return c > sma(c, p["e_n"]) + p["e_k"] * atr(df, p["e_n"])
        if e is Entry.vol_squeeze_breakout:
            squeeze = _pct_rank(realized_vol(c, VOL_WINDOW)).shift(1) <= p["e_q"]
            return squeeze & (c > df["high"].rolling(p["e_n"], min_periods=p["e_n"]).max().shift(1))
        if e is Entry.pullback_in_uptrend:
            return (c > sma(c, p["e_long"])) & (rsi(c, 3) < p["e_th"])
        raise ValueError(e)

    def _exit(self, df: pd.DataFrame, entry: pd.Series) -> pd.Series:
        c, p, x = df["close"], self.params, self.spec.exit
        if x is Exit.signal_off:
            return ~entry
        if x is Exit.ma_exit:
            return c < sma(c, p["x_n"])
        if x is Exit.donchian_low:
            return c < df["low"].rolling(p["x_n"], min_periods=p["x_n"]).min().shift(1)
        if x is Exit.rsi_recovery:
            return rsi(c, 14) > p["x_lvl"]
        return pd.Series(False, index=df.index)  # trailing_atr / time_stop handled in the state machine

    def _filter(self, df: pd.DataFrame) -> pd.Series:
        c, p, f = df["close"], self.params, self.spec.filter
        ok = pd.Series(True, index=df.index)
        if f in (Filter.trend, Filter.trend_and_low_vol):
            ok &= c > sma(c, p["f_n"])
        if f in (Filter.low_vol, Filter.trend_and_low_vol):
            ok &= _pct_rank(realized_vol(c, VOL_WINDOW)) <= p["f_q"]
        return ok

    def _exposure(self, df: pd.DataFrame) -> pd.Series:
        entry = self._entry(df).fillna(False)
        filt = self._filter(df).fillna(False)
        exit_ = self._exit(df, entry).fillna(False).to_numpy(bool)
        go = (entry & filt).to_numpy(bool)
        close = df["close"].to_numpy()
        a = atr(df, 20).to_numpy() if self.spec.exit is Exit.trailing_atr else None
        k = self.params.get("x_k", 0.0)
        tmax = self.params.get("x_n", 0) if self.spec.exit is Exit.time_stop else 0
        pos = np.zeros(len(df))
        cur, held, peak = 0.0, 0, 0.0
        for i in range(len(df)):
            if cur == 0.0:
                if go[i] and not exit_[i]:
                    cur, held, peak = 1.0, 0, close[i]
            else:
                held += 1
                peak = max(peak, close[i])
                stop = (a is not None and not np.isnan(a[i]) and close[i] < peak - k * a[i])
                if exit_[i] or stop or (tmax and held >= tmax):
                    cur = 0.0
            pos[i] = cur
        out = pd.Series(pos, index=df.index)
        if self.spec.sizing is Sizing.vol_target:
            from ..market_data.models import BARS_PER_YEAR
            vol = realized_vol(df["close"], VOL_WINDOW) * np.sqrt(BARS_PER_YEAR[self.spec.timeframe])
            out = out * (self.params["s_target"] / vol).clip(upper=1.0).fillna(0.0)
        return out


def all_structures(symbols: list[str], timeframes: list[str]):
    for e, x, f, s, sym, tf in itertools.product(Entry, Exit, Filter, Sizing, symbols, timeframes):
        try:
            yield StrategySpec(entry=e, exit=x, filter=f, sizing=s, symbol=sym, timeframe=tf)
        except ValueError:
            continue
