"""Transparent baseline strategies and benchmarks. None of them is assumed to be profitable."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .base import Strategy
from .indicators import atr, realized_vol, rsi, sma, stateful_long


class MovingAverageTrend(Strategy):
    name = "ma_trend"
    family = "trend_following"
    rationale = "Time-series trend persistence in crypto (behavioural under-reaction, momentum flows)."
    source = "Moskowitz, Ooi & Pedersen (2012) TSMOM; classic dual moving-average crossover"
    known_weaknesses = ["whipsaw in ranging markets", "late entries/exits", "parameter-sensitive"]
    default_params = {"fast": 20, "slow": 100}
    param_grid = {"fast": [10, 20, 30, 50], "slow": [100, 150, 200]}

    def validate_params(self):
        if self.params["fast"] >= self.params["slow"]:
            raise ValueError("fast must be < slow")

    def _exposure(self, df):
        c = df["close"]
        f, s = sma(c, self.params["fast"]), sma(c, self.params["slow"])
        return (f > s).astype(float).where(s.notna(), 0.0)


class DonchianBreakout(Strategy):
    name = "donchian_breakout"
    family = "breakout"
    rationale = "Breakouts of prior ranges signal regime shifts / trend initiation (turtle-style)."
    source = "Donchian channel breakout; Faith (2007) Way of the Turtle"
    known_weaknesses = ["false breakouts", "large giveback before exit"]
    default_params = {"entry": 55, "exit": 20}
    param_grid = {"entry": [20, 40, 55, 80], "exit": [10, 20, 30]}

    def _exposure(self, df):
        upper = df["high"].rolling(self.params["entry"], min_periods=self.params["entry"]).max().shift(1)
        lower = df["low"].rolling(self.params["exit"], min_periods=self.params["exit"]).min().shift(1)
        return stateful_long(df["close"] > upper, df["close"] < lower)


class TimeSeriesMomentum(Strategy):
    name = "ts_momentum"
    family = "momentum"
    rationale = "Past return sign predicts near-term return sign (time-series momentum)."
    source = "Moskowitz, Ooi & Pedersen (2012); Liu & Tsyvinski (2021) crypto momentum"
    known_weaknesses = ["momentum crashes at reversals", "lookback choice is arbitrary"]
    default_params = {"lookback": 60, "vol_target": 0.0, "vol_window": 30}
    param_grid = {"lookback": [20, 40, 60, 90, 120], "vol_target": [0.0]}

    def _exposure(self, df):
        c = df["close"]
        sig = (c / c.shift(self.params["lookback"]) - 1 > 0).astype(float)
        sig = sig.where(c.shift(self.params["lookback"]).notna(), 0.0)
        if self.params["vol_target"] > 0:
            vol = realized_vol(c, self.params["vol_window"])
            sig = sig * (self.params["vol_target"] / vol).clip(upper=1.0).fillna(0.0)
        return sig


class RSIMeanReversion(Strategy):
    name = "rsi_mean_reversion"
    family = "mean_reversion"
    rationale = "Short-term oversold conditions revert (liquidity provision premium)."
    source = "Wilder (1978) RSI; Connors-style short-horizon mean reversion"
    known_weaknesses = ["catching falling knives in crashes", "crypto trends can dominate reversion"]
    default_params = {"period": 14, "entry": 30, "exit": 55}
    param_grid = {"period": [7, 14, 21], "entry": [20, 25, 30], "exit": [50, 60]}

    def _exposure(self, df):
        r = rsi(df["close"], self.params["period"])
        return stateful_long(r < self.params["entry"], r > self.params["exit"])


class BollingerMeanReversion(Strategy):
    name = "bollinger_mean_reversion"
    family = "mean_reversion"
    rationale = "Closes far below a rolling mean tend to revert towards it."
    source = "Bollinger (2001) Bollinger on Bollinger Bands"
    known_weaknesses = ["band breaks persist in trends", "no stop loss in baseline form"]
    default_params = {"window": 20, "k": 2.0}
    param_grid = {"window": [10, 20, 40], "k": [1.5, 2.0, 2.5]}

    def _exposure(self, df):
        c = df["close"]
        m = sma(c, self.params["window"])
        sd = c.rolling(self.params["window"], min_periods=self.params["window"]).std()
        return stateful_long(c < m - self.params["k"] * sd, c > m)


class VolatilityBreakout(Strategy):
    name = "volatility_breakout"
    family = "breakout"
    rationale = "Moves exceeding k*ATR above trend indicate volatility expansion in trend direction."
    source = "Keltner-channel style ATR breakout"
    known_weaknesses = ["entries after extended moves", "ATR lag"]
    default_params = {"window": 20, "k": 1.5}
    param_grid = {"window": [10, 20, 40], "k": [1.0, 1.5, 2.0, 2.5]}

    def _exposure(self, df):
        c = df["close"]
        m = sma(c, self.params["window"])
        a = atr(df, self.params["window"])
        return stateful_long(c > m + self.params["k"] * a, c < m)


class RegimeFiltered(Strategy):
    """Applies a trend filter (close above long SMA) and a volatility filter to a base strategy."""
    name = "regime_filtered"
    family = "regime_filter"
    rationale = "Restrict a base signal to favourable regimes (uptrend, non-extreme volatility)."
    source = "Faber (2007) trend filter; volatility-regime conditioning"
    known_weaknesses = ["filters add parameters (overfitting risk)", "regime lag"]
    default_params = {"base": "rsi_mean_reversion", "trend_window": 200, "vol_window": 30,
                      "vol_lookback": 365, "vol_max_pct": 0.8}
    param_grid = {"base": ["rsi_mean_reversion", "bollinger_mean_reversion", "volatility_breakout"],
                  "trend_window": [100, 200], "vol_max_pct": [0.8, 1.0]}

    @property
    def warmup(self) -> int:
        return self.params["trend_window"] + self.params["vol_window"] + self.params["vol_lookback"]

    def _exposure(self, df):
        base = STRATEGIES[self.params["base"]]().target_exposure(df)
        c = df["close"]
        trend_ok = c > sma(c, self.params["trend_window"])
        vol = realized_vol(c, self.params["vol_window"])
        # causal rolling percentile rank of current vol within the trailing window
        pct = vol.rolling(self.params["vol_lookback"], min_periods=self.params["vol_window"]).rank(pct=True)
        vol_ok = pct <= self.params["vol_max_pct"] if self.params["vol_max_pct"] < 1.0 else vol.notna()
        return base * (trend_ok & vol_ok).astype(float)


# ---------------- Benchmarks ----------------
class CashBenchmark(Strategy):
    name = "bench_cash"
    family = "benchmark"
    rationale = "No-trade benchmark; the default outcome when no edge is established."
    source = "n/a"
    known_weaknesses = []
    default_params = {}
    param_grid = {}

    def _exposure(self, df):
        return pd.Series(0.0, index=df.index)


class BuyAndHold(Strategy):
    name = "bench_buy_and_hold"
    family = "benchmark"
    rationale = "Passive long exposure."
    source = "n/a"
    known_weaknesses = ["full drawdown exposure"]
    default_params = {}
    param_grid = {}

    def _exposure(self, df):
        return pd.Series(1.0, index=df.index)


class SimpleSMA(Strategy):
    name = "bench_simple_sma"
    family = "benchmark"
    rationale = "Long when close above its 200-bar SMA (simple trend benchmark)."
    source = "Faber (2007)"
    known_weaknesses = ["whipsaw"]
    default_params = {"window": 200}
    param_grid = {}

    def _exposure(self, df):
        m = sma(df["close"], self.params["window"])
        return (df["close"] > m).astype(float).where(m.notna(), 0.0)


class ConstantExposure(Strategy):
    """Exposure-matched benchmark: constant fraction equal to a strategy's average exposure."""
    name = "bench_constant_exposure"
    family = "benchmark"
    rationale = "Separates timing skill from average market exposure."
    source = "n/a"
    known_weaknesses = []
    default_params = {"exposure": 0.5}
    param_grid = {}

    def _exposure(self, df):
        return pd.Series(float(np.clip(self.params["exposure"], 0, 1)), index=df.index)


STRATEGIES: dict[str, type[Strategy]] = {c.name: c for c in [
    MovingAverageTrend, DonchianBreakout, TimeSeriesMomentum, RSIMeanReversion, BollingerMeanReversion,
    VolatilityBreakout, RegimeFiltered]}
BENCHMARKS: dict[str, type[Strategy]] = {c.name: c for c in [
    CashBenchmark, BuyAndHold, SimpleSMA, ConstantExposure]}
