"""Study protocol v2: a small, preregistered family of portfolio hypotheses (docs/STUDY_PROTOCOL_V2.md).

`register` freezes config + code + data in the tamper-evident ledger BEFORE any result exists; `run` refuses anything
that is not exactly what was registered and evaluates each study once. Every hypothesis ever registered under v2 stays
in the trial count. A PASS is research evidence only: this module changes no lifecycle state and places no orders.
The sealed holdout is not in the panel. v1 thresholds (config/validation.yaml) are read, never replaced.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import scipy
from pydantic import BaseModel, ConfigDict, Field, model_validator
from scipy import stats
from sqlalchemy import select

from ..backtesting.costs import CostModel
from ..backtesting.futures import run_futures
from ..backtesting.metrics import deflated_sharpe, max_drawdown, sharpe
from ..backtesting.portfolio import PortfolioResult, run_portfolio
from ..config import load_yaml
from ..market_data.panel import Panel
from ..registry.db import ExperimentRow, Registry, canonical

PPY = 365
REGISTERED, STARTED, RESULT = "study_registration", "study_started", "study_result"
SPLIT = "study_v2"


class StudyError(RuntimeError):
    pass


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Universe(_Strict):
    top_n: int = Field(ge=1)
    min_names: int = Field(ge=1)
    volume_window_days: int = Field(ge=5)
    min_median_quote_volume: float = Field(gt=0)
    min_age_days: int = Field(ge=1)


class Execution(_Strict):
    rebalance_weekday: int | None = Field(ge=0, le=6)      # None: the first trading day of each month
    fee_bps: float = Field(ge=0)
    half_spread_bps: float = Field(ge=0)
    slippage_bps: float = Field(ge=0)
    max_participation: float = Field(gt=0, le=1)
    rebalance_tolerance: float = Field(ge=0, lt=1)
    forced_exit_haircut: float = Field(ge=0, le=1)
    initial_cash: float = Field(gt=0)
    max_gross: float | None = Field(default=None, gt=0)    # long-short studies only: limit of the summed absolute weights
    max_market: float | None = Field(default=None, gt=0)   # long-short studies only: limit of one absolute weight


class Hypothesis(_Strict):
    id: str = Field(pattern=r"^[a-z0-9_]{3,40}$")
    rule: str
    source: str
    params: dict[str, int | float]      # int = days


class StudyConfig(_Strict):
    protocol_version: int
    study_id: str = Field(pattern=r"^v2-\d{3}$")
    prior_studies: dict[str, str] = Field(default_factory=dict)     # every earlier study id -> its registration digest
    data: dict
    evaluation: dict[str, str]
    universe: Universe
    execution: Execution
    cost_stress_multipliers: list[float]
    statistics: dict
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=10)

    @property
    def ppy(self) -> int:
        return int(self.statistics.get("periods_per_year", PPY))

    @property
    def long_short(self) -> bool:
        """Simulated with the long-short engine (backtesting/futures.py)."""
        return self.data.get("source") in LONG_SHORT_RULES

    @property
    def benchmark(self) -> str:
        return str(self.data.get("benchmark_name", "btc"))

    @model_validator(mode="after")
    def _known(self) -> StudyConfig:
        ids = [h.id for h in self.hypotheses]
        if len(set(ids)) != len(ids) or set(ids) - set(RULES):
            raise ValueError(f"hypothesis ids must be unique and implemented: {ids}")
        missing = {NEEDS[i] for i in ids if i in NEEDS} - set(self.data.get("extras", []))
        if missing:
            raise ValueError(f"data.extras lacks {sorted(missing)}")
        earlier = {f"v2-{n:03d}" for n in range(1, int(self.study_id[3:]))}
        if set(self.prior_studies) != earlier:
            raise ValueError(f"{self.study_id} must name the registration of every earlier study: {sorted(earlier)}")
        limits = {self.execution.max_gross is not None, self.execution.max_market is not None}
        rule = LONG_SHORT_RULES.get(str(self.data.get("source")))
        if limits != {self.long_short} or (ids != [rule] if rule else set(ids) & set(LONG_SHORT_RULES.values())):
            raise ValueError("long-short data, the two limits and the rule for these data belong together")
        if not self.long_short and min(self.universe.top_n, self.universe.min_names) < 5:
            raise ValueError("a long-only study needs at least 5 instruments")
        if self.evaluation["end"][:7] > self.data["last_month"] or self.data["last_month"] >= "2025-01":
            raise ValueError("a study never reaches into the sealed holdout (2025-01-01 ->)")
        return self


# ---------------------------------------------------------------------------------------------- signals (causal)
class Signals:
    """Causal inputs on the panel. Row t uses bars up to the close of t only."""

    def __init__(self, panel: Panel, cfg: StudyConfig):
        u = cfg.universe
        self.close = panel.close
        self.quote_volume, self.extra = panel.quote_volume, panel.extra
        self.min_names, self.max_gross, self.max_market = u.min_names, cfg.execution.max_gross, cfg.execution.max_market
        self.has_bar = panel.close.notna()
        self.filled = panel.close.ffill(limit=int(cfg.data["max_gap_days"]))
        self.ret = self.filled.pct_change(fill_method=None)
        age = self.has_bar.cumsum()
        volume = panel.quote_volume.rolling(u.volume_window_days, min_periods=u.volume_window_days // 2).median()
        ok = self.has_bar & (age >= u.min_age_days) & (volume >= u.min_median_quote_volume)
        self.members = ok & (volume.where(ok).rank(axis=1, ascending=False, method="first") <= u.top_n)
        thin = self.members.sum(axis=1) < u.min_names
        self.members = self.members & ~thin.to_numpy()[:, None]
        days = panel.close.index
        weekday = cfg.execution.rebalance_weekday
        month = days.year * 12 + days.month
        self.ppy = cfg.ppy
        self.decisions = days[1:][month[1:] != month[:-1]] if weekday is None else days[days.day_of_week == weekday]
        # Universe index: equal-weight return of YESTERDAY's members, before costs (benchmark and market filter).
        self.index_ret = self.ret.where(self.members.shift(1, fill_value=False)).mean(axis=1).fillna(0.0)

    def momentum(self, n: int) -> pd.DataFrame:
        return self.filled / self.filled.shift(n) - 1

    def vol(self, n: int) -> pd.DataFrame:
        return self.ret.rolling(n, min_periods=n).std() * math.sqrt(self.ppy)

    def flow(self, n: int) -> pd.DataFrame:
        """Net aggressive buying over n days as a share of volume: -1 (all sells) .. +1 (all buys)."""
        buy, total = self.extra["taker_buy_quote"], self.quote_volume
        ok = (buy >= 0) & (buy <= total) & (total > 0)       # an impossible day is left out, not guessed
        need = math.ceil(0.8 * n)
        b, v = (x.where(ok).rolling(n, min_periods=need).sum() for x in (buy, total))
        return 2 * b / v - 1

    def carry(self, n: int) -> pd.DataFrame:
        """Mean daily funding over n days, per year. Positive: leveraged longs pay shorts."""
        return self.extra["funding"].rolling(n, min_periods=math.ceil(0.8 * n)).mean() * self.ppy

    def at(self, frame: pd.DataFrame) -> pd.DataFrame:
        return frame.loc[self.decisions]


def _top(score: pd.DataFrame, members: pd.DataFrame, fraction: float) -> pd.DataFrame:
    """Equal weights over the best ceil(fraction x members) names; names without a score are never picked."""
    s = score.where(members)
    k = np.ceil(members.sum(axis=1) * fraction)
    pick = s.rank(axis=1, ascending=False, method="first").le(k, axis=0) & s.notna()
    return pick.div(k.where(k > 0), axis=0).fillna(0.0)


def _scale_to_vol(sig: Signals, w: pd.DataFrame, window: int, target: float) -> pd.DataFrame:
    """Scale each row down (never up) so that the trailing volatility of these weights is at most `target`."""
    out = w.copy()
    r = sig.ret.to_numpy()
    for i, day in enumerate(w.index):
        t = sig.ret.index.get_loc(day)
        row = w.iloc[i].to_numpy()
        held = row > 0
        if not held.any() or t + 1 < window:
            out.iloc[i] = 0.0
            continue
        v = np.nan_to_num(r[t + 1 - window:t + 1, held]) @ row[held]
        vol = float(v.std(ddof=1)) * math.sqrt(sig.ppy)
        out.iloc[i] = row * (min(1.0, target / vol) if vol > 0 else 0.0)
    return out


def _momentum(sig: Signals, p: dict) -> pd.DataFrame:
    return _top(sig.at(sig.momentum(int(p["lookback"]))), sig.at(sig.members), p["fraction"])


def _momentum_within_groups(sig: Signals, p: dict) -> pd.DataFrame:
    """The momentum rule inside each group of instruments (first word of the name), equal money per group. Report only."""
    score, members = sig.at(sig.momentum(int(p["lookback"]))), sig.at(sig.members)
    group = pd.Index([c.split()[0] for c in members.columns])
    parts = [_top(score, members & (group == g), p["fraction"]) for g in group.unique()]
    return sum(parts) / len(parts)


def _momentum_filtered(sig: Signals, p: dict) -> pd.DataFrame:
    idx = (1 + sig.index_ret).cumprod()
    n = int(p["market_window"])
    on = (idx > idx.rolling(n, min_periods=n).mean()).loc[sig.decisions]
    return _momentum(sig, p).mul(on.astype(float), axis=0)


def _trend(sig: Signals, p: dict) -> pd.DataFrame:
    vol = sig.at(sig.vol(int(p["vol_window"])))
    up = sig.at(sig.members) & (sig.at(sig.momentum(int(p["lookback"]))) > 0) & (vol > 0)
    inv = (1 / vol).where(up)
    return _scale_to_vol(sig, inv.div(inv.sum(axis=1), axis=0).fillna(0.0), int(p["vol_window"]), p["target_vol"])


def _near_high(sig: Signals, p: dict) -> pd.DataFrame:
    n = int(p["lookback"])
    return _top(sig.at(sig.filled / sig.filled.rolling(n, min_periods=n).max()), sig.at(sig.members), p["fraction"])


def _low_vol(sig: Signals, p: dict) -> pd.DataFrame:
    return _top(-sig.at(sig.vol(int(p["lookback"]))), sig.at(sig.members), p["fraction"])


def _equal_weight(sig: Signals) -> pd.DataFrame:
    m = sig.at(sig.members).astype(float)
    return m.div(m.sum(axis=1).where(lambda x: x > 0), axis=0).fillna(0.0)


def _vol_managed(sig: Signals, p: dict) -> pd.DataFrame:
    return _scale_to_vol(sig, _equal_weight(sig), int(p["lookback"]), p["target_vol"])


def _order_flow(sig: Signals, p: dict) -> pd.DataFrame:
    return _top(sig.at(sig.flow(int(p["lookback"]))), sig.at(sig.members), p["fraction"])


def _with_funding(sig: Signals, score: pd.DataFrame) -> pd.DataFrame:
    """Members that have a score; none at all while fewer than `min_names` do."""
    m = sig.members & score.notna()
    return m & (m.sum(axis=1) >= sig.min_names).to_numpy()[:, None]


def _low_funding(sig: Signals, p: dict) -> pd.DataFrame:
    c = sig.carry(int(p["lookback"]))
    return _top(-sig.at(c), sig.at(_with_funding(sig, c)), p["fraction"])


def _uncrowded(sig: Signals, p: dict) -> pd.DataFrame:
    c = sig.carry(int(p["lookback"]))
    typical = c.where(_with_funding(sig, c)).median(axis=1)       # NaN (too few coins) compares False: cash
    return _equal_weight(sig).mul((typical < p["max_carry"]).loc[sig.decisions].astype(float), axis=0)


LONG_WINDOW, LONG_MIN, VOL_FLOOR, MIN_MOVING = 783, 261, 0.5, 0.5     # guards against frozen and pegged prices (_risk_parity)


def _risk_parity(sig: Signals, signal: pd.DataFrame, p: dict) -> pd.DataFrame:
    """Signed weights: every group of markets (first word of the name) gets the same risk, every market in it an equal part, times
    its signal; then all are scaled so that the trailing volatility of these weights equals `target_vol`, within `max_gross` and
    `max_market`. A quiet price is not a safe one: a market whose price stood still on more than half of the days is left out,
    and its volatility counts as at least half of that of the last three years."""
    n = int(p["vol_window"])
    slow = sig.ret.rolling(LONG_WINDOW, min_periods=LONG_MIN).std() * math.sqrt(sig.ppy)
    vol = sig.at(np.maximum(sig.vol(n), VOL_FLOOR * slow))
    moving = (sig.ret.fillna(0.0) != 0).rolling(n, min_periods=n).mean() >= MIN_MOVING
    use = sig.at(sig.members & moving) & (vol > 0)
    group = pd.Index([c.split()[0] for c in use.columns])
    base = pd.DataFrame(0.0, index=use.index, columns=use.columns)
    for g in group.unique():
        inside = use & (group == g)
        base += (1 / vol).where(inside).div(inside.sum(axis=1).where(lambda x: x > 0), axis=0).fillna(0.0)
    w = (base * signal.where(use)).fillna(0.0).to_numpy(copy=True)
    r, n = np.nan_to_num(sig.ret.to_numpy()), int(p["portfolio_window"])
    for i, day in enumerate(use.index):
        t = sig.ret.index.get_loc(day)
        sd = float((r[t + 1 - n:t + 1] @ w[i]).std(ddof=1)) * math.sqrt(sig.ppy) if t + 1 >= n else 0.0
        gross = float(np.abs(w[i]).sum())
        w[i] *= min(p["target_vol"] / sd, sig.max_gross / gross) if sd > 0 else 0.0
    w = np.clip(w, -sig.max_market, sig.max_market)
    return pd.DataFrame(w, index=use.index, columns=use.columns)


def _trend_signal(sig: Signals, p: dict) -> pd.DataFrame:
    """Mean sign of three past returns: -1, -1/3, 1/3 or 1."""
    return sum(np.sign(sig.momentum(int(p[k]))) for k in ("trend_short", "trend_medium", "trend_long")) / 3


def _carry_signal(sig: Signals, p: dict) -> pd.DataFrame:
    """Sign of the mean carry of the last year (a full year, so seasons cancel); 0 while under a tenth of its days are known."""
    n = int(p["carry_window"])
    return np.sign(sig.extra["carry"].clip(-1, 1).rolling(n, min_periods=math.ceil(0.1 * n)).mean()).fillna(0.0)


def _trend_carry(sig: Signals, p: dict) -> pd.DataFrame:
    return _risk_parity(sig, sig.at((_trend_signal(sig, p) + _carry_signal(sig, p)) / 2), p)


def _currency_value(sig: Signals, p: dict) -> pd.DataFrame:
    """Long currencies whose real exchange rate fell over about five years, short those where it rose: ranks from -1 to 1 among
    the members with a value. The start of the comparison is the mean of one year around the day `value_window` days ago."""
    real, year = sig.extra["real_rate"], sig.ppy
    before = real.rolling(year, min_periods=year).mean().shift(int(p["value_window"]) - year // 2)
    cheap = before - real
    ok = _with_funding(sig, cheap)
    rank = cheap.where(ok).rank(axis=1)
    n = ok.sum(axis=1)
    return _risk_parity(sig, sig.at((2 * (rank.sub(1)).div((n - 1).where(n > 1), axis=0) - 1).fillna(0.0)), p)


def _parts(sig: Signals, p: dict, rule: str) -> dict[str, pd.DataFrame]:
    """Report only: trend alone, carry alone, and the full rule in one group of markets at a time (at its share of the risk).
    For the accounting factors: each kind of factor alone and each region alone."""
    if rule == "accounting_factors":
        full = _all_long(sig, p)
        words = [(c, w) for c in full.columns for w in c.split()]
        return {f"only {w}": full.mul(pd.Series([float((c, w) in words) for c in full.columns], full.columns), axis=1)
                for w in dict.fromkeys(w for _, w in words)}
    trend, carry = _trend_signal(sig, p), _carry_signal(sig, p)
    full = _trend_carry(sig, p)
    group = pd.Index([c.split()[0] for c in full.columns])
    out = {"trend": _risk_parity(sig, sig.at(trend), p), "carry": _risk_parity(sig, sig.at(carry), p)}
    return out | {f"only {g}": full.mul((group == g).astype(float), axis=1) for g in group.unique()}


def _all_long(sig: Signals, p: dict) -> pd.DataFrame:
    """The same construction, always long every market: the benchmark of `trend_carry`, and the rule `accounting_factors`, whose
    markets are long-short stock portfolios (long cheap, profitable or cautiously investing firms, short the opposite)."""
    m = sig.at(sig.members)
    return _risk_parity(sig, pd.DataFrame(1.0, index=m.index, columns=m.columns), p)


LONG_SHORT_RULES = {"futures": "trend_carry", "french_factors": "accounting_factors",
                    "currencies": "currency_value"}      # data source -> its only rule
RULES = {"trend_carry": _trend_carry, "currency_value": _currency_value, "accounting_factors": _all_long,
         "order_flow": _order_flow, "low_funding": _low_funding, "uncrowded_market": _uncrowded,
         "xs_momentum": _momentum, "xs_momentum_market_filter": _momentum_filtered, "trend_vol_target": _trend,
         "near_high": _near_high, "low_volatility": _low_vol, "vol_managed_market": _vol_managed}

NEEDS = {"order_flow": "taker_buy_quote", "low_funding": "funding", "uncrowded_market": "funding",
         "trend_carry": "carry", "currency_value": "real_rate"}


def target_weights(panel: Panel, cfg: StudyConfig, hyp: Hypothesis, params: dict | None = None,
                   sig: Signals | None = None) -> pd.DataFrame:
    return RULES[hyp.id](sig or Signals(panel, cfg), params or hyp.params)


def check_causal(panel: Panel, cfg: StudyConfig, hyp: Hypothesis, full: pd.DataFrame, cuts: int = 6) -> dict:
    """Weights decided at t must not change when every later bar is removed."""
    days = full.index[full.index >= pd.Timestamp(cfg.evaluation["start"], tz="UTC")]
    bad = []
    for day in days[np.linspace(0, len(days) - 1, cuts).astype(int)]:
        got = target_weights(panel.until(day), cfg, hyp).loc[day]
        if not np.allclose(got.to_numpy(), full.loc[day].to_numpy(), atol=1e-12):
            bad.append(str(day.date()))
    return {"passed": not bad, "cuts": cuts, "violations": bad}


# ---------------------------------------------------------------------------------------------- statistics
def hac_alpha(y: np.ndarray, factors: np.ndarray, lags: int, ppy: int = PPY) -> dict:
    """OLS intercept of y on `factors` with a Newey-West standard error; one-sided p-value for alpha > 0."""
    x = np.column_stack([np.ones(len(y)), factors])
    inv = np.linalg.inv(x.T @ x)
    b = inv @ x.T @ y
    z = x * (y - x @ b)[:, None]
    s = z.T @ z
    for lag in range(1, lags + 1):
        g = z[lag:].T @ z[:-lag]
        s += (1 - lag / (lags + 1)) * (g + g.T)
    se = math.sqrt(float((inv @ s @ inv)[0, 0]))
    t = float(b[0]) / se if se > 0 else 0.0
    return {"alpha_ann": float(b[0]) * ppy, "t": t, "p": float(stats.norm.sf(t)), "betas": [float(v) for v in b[1:]]}


def lagged(factors: np.ndarray, lags: int) -> np.ndarray:
    """Factors of today and of the last `lags` days (Dimson). Thinly traded holdings react partly a day or more late; with
    same-day factors only, the missing beta would look like alpha. The first `lags` rows are lost."""
    n = len(factors)
    return np.column_stack([factors[lags - k:n - k] for k in range(lags + 1)])


def monthly_sharpe(r: pd.Series) -> float:
    """Annual Sharpe of calendar-month returns. Late reactions make daily returns look too smooth; months hardly notice."""
    m = (1 + r).groupby([r.index.year, r.index.month]).prod() - 1
    return sharpe(m.to_numpy(), 12)


def holm(p: dict[str, float], alpha: float) -> dict[str, bool]:
    """Holm step-down: which hypotheses are rejected at family-wise level alpha."""
    out, alive = {}, True
    for i, (k, v) in enumerate(sorted(p.items(), key=lambda kv: kv[1])):
        alive = alive and v <= alpha / (len(p) - i)
        out[k] = alive
    return out


def study_alpha(family_alpha: float, ordinal: int) -> float:
    """Sums to at most family_alpha over any number of studies (ordinal starts at 1)."""
    return family_alpha * 6 / (math.pi ** 2 * ordinal ** 2)


def _metrics(res: PortfolioResult, ppy: int = PPY) -> dict:
    r = res.returns.to_numpy()
    e = res.episodes["contribution"].to_numpy(dtype=float)
    wins, losses = float(e[e > 0].sum()), float(-e[e < 0].sum())
    sd = r.std(ddof=1)
    return {"sharpe": sharpe(r, ppy), "sharpe_per_period": float(r.mean() / sd) if sd > 0 else 0.0, "bars": len(r),
            "net_return": float(res.equity.iloc[-1] / res.equity.iloc[0] - 1), "ann_vol": float(sd * math.sqrt(ppy)),
            "max_drawdown": max_drawdown(res.equity), "exposure": float(res.exposure.mean()),
            "skew": float(stats.skew(r)) if sd > 0 else 0.0,
            "kurtosis": float(stats.kurtosis(r, fisher=False)) if sd > 0 else 3.0,
            "profit_factor": wins / losses if losses > 0 else (float("inf") if wins > 0 else 0.0),
            "top5_trade_pnl_share": float(np.sort(e)[-5:].clip(min=0).sum() / wins) if wins > 0 else float("nan"),
            "n_trades": len(e), "turnover_ann": res.turnover, "costs": res.costs, "forced_exits": res.forced_exits}


def evaluate(panel: Panel, cfg: StudyConfig, gates: dict, ordinal: int = 1, n_hypotheses_ever: int | None = None,
             v1_trials: int = 0) -> dict:
    """Pure function of (panel, config, gates, trial counts): no ledger access, deterministic."""
    start, end = (pd.Timestamp(cfg.evaluation[k], tz="UTC") for k in ("start", "end"))
    half = pd.Timestamp(cfg.evaluation["split_half"], tz="UTC")
    ex, st, h = cfg.execution, cfg.statistics, gates["hard"]
    costs = CostModel(fee_bps=ex.fee_bps, half_spread_bps=ex.half_spread_bps, slippage_bps=ex.slippage_bps)
    sig = Signals(panel, cfg)
    ppy, bench = cfg.ppy, cfg.benchmark

    def run(w: pd.DataFrame, k: float = 1.0) -> PortfolioResult:
        if cfg.long_short:
            return run_futures(panel, w, start, end, k, ex.initial_cash, ex.max_gross, ex.rebalance_tolerance, ppy,
                               bool(cfg.data.get("episodes_end_at_roll", False)))
        return run_portfolio(panel, w, start, end, costs.scaled(k), ex.initial_cash, ex.max_participation,
                             ex.rebalance_tolerance, ex.forced_exit_haircut, ppy)

    lags = int(st.get("factor_lags", 0))

    def alpha_of(r: pd.Series, factors: np.ndarray) -> dict:
        if lags == 0:
            return hac_alpha(r.to_numpy(), factors, int(st["hac_lags"]), ppy)
        return hac_alpha(r.to_numpy()[lags:], lagged(factors, lags), int(st["hac_lags"]), ppy)

    market = sig.index_ret
    if cfg.data.get("source") in ("futures", "currencies"):  # always long, same risk rules, before costs
        market = run(_all_long(sig, cfg.hypotheses[0].params), 0.0).returns
    elif "world" in panel.benchmark:         # the rule holds no market, so it is compared with the stock markets themselves
        market = panel.benchmark["world"].pct_change(fill_method=None).fillna(0.0)
    btc = panel.benchmark["close"].pct_change(fill_method=None).fillna(0.0)
    rows: dict[str, dict] = {}
    for hyp in cfg.hypotheses:
        w = target_weights(panel, cfg, hyp, sig=sig)
        res = run(w)
        r, m = res.returns, _metrics(res, ppy)
        if not np.isfinite(r.to_numpy()).all():
            raise StudyError(f"{hyp.id}: non-finite returns; refusing to judge")
        mk, bt = market.loc[r.index], btc.loc[r.index]
        k = min(1.0, m["ann_vol"] / (float(mk.std(ddof=1)) * math.sqrt(ppy)))
        near: dict[str, list[float]] = {}
        for name, base in hyp.params.items():
            for f in st["robustness_factors"]:
                p = {**hyp.params, name: round(base * f) if isinstance(base, int) else base * f}
                near.setdefault(name, []).append(sharpe(run(target_weights(panel, cfg, hyp, p, sig)).returns.to_numpy(), ppy))
        rows[hyp.id] = {
            "metrics": m, "lookahead": check_causal(panel, cfg, hyp, w),
            "alpha": alpha_of(r, np.column_stack([bt, mk])),
            "cost_stress": {str(c): _metrics(run(w, c), ppy)["net_return"] for c in cfg.cost_stress_multipliers},
            "halves": [sharpe(x.to_numpy(), ppy) for x in (r[r.index < half], r[r.index >= half])],
            "neighbour_sharpes": near,
            # the weakest parameter decides: near-copies from a harmless one cannot outvote a fragile one
            "neighbour_positive_share": min(float(np.mean([s > 0 for s in v])) for v in near.values()),
            "benchmarks": {"universe_sharpe": sharpe(mk.to_numpy(), ppy), f"{bench}_sharpe": sharpe(bt.to_numpy(), ppy),
                           "universe_vol_matched_return": float((1 + k * mk).prod() - 1)}}
        # Stricter measurement, switched on per study (absent in v2-001 and v2-002, whose output stays the same).
        if st.get("monthly_sharpe"):
            m["monthly_sharpe"] = monthly_sharpe(r)
            m["gate_sharpe"] = min(m["sharpe"], m["monthly_sharpe"])
        if st.get("alpha_by_half"):
            rows[hyp.id]["alpha_halves"] = [alpha_of(r[s], np.column_stack([bt[s], mk[s]]))
                                            for s in (r.index < half, r.index >= half)]
        # Reported next to the gates, never part of them.
        extra = {}
        if st.get("report_alpha_at_costs"):
            extra["alpha_at_costs"] = {str(c): alpha_of(run(w, c).returns, np.column_stack([bt, mk]))
                                       for c in st["report_alpha_at_costs"]}
        if st.get("report_within_groups"):
            if hyp.id != "xs_momentum":
                raise StudyError("report_within_groups is implemented for xs_momentum only")
            inside = run(_momentum_within_groups(sig, hyp.params)).returns
            extra["within_groups"] = {"sharpe": sharpe(inside.to_numpy(), ppy),
                                      "alpha": alpha_of(inside, np.column_stack([bt, mk]))}
        if st.get("report_parts"):                 # which half of trend_carry earned it, and in which group of markets
            parts = {}
            for name, wp in _parts(sig, hyp.params, hyp.id).items():
                rp = run(wp).returns
                parts[name] = {"sharpe": sharpe(rp.to_numpy(), ppy), "alpha": alpha_of(rp, np.column_stack([bt, mk])),
                               "halves": [sharpe(x.to_numpy(), ppy) for x in (rp[rp.index < half], rp[rp.index >= half])]}
            extra["parts"] = parts
        if extra:
            rows[hyp.id]["reported_only"] = extra
    alpha = study_alpha(float(st["family_alpha"]), ordinal)
    significant = holm({i: v["alpha"]["p"] for i, v in rows.items()}, alpha)
    n_ever = n_hypotheses_ever or len(rows)
    # The gated Sharpe per period: the daily one, or the lower monthly one where the study asks for it.
    per_period = {i: v["metrics"]["gate_sharpe"] / math.sqrt(ppy) if "gate_sharpe" in v["metrics"]
                  else v["metrics"]["sharpe_per_period"] for i, v in rows.items()}
    sr = np.array(list(per_period.values()))
    for hid, v in rows.items():
        m = v["metrics"]
        # Dispersion of trial Sharpes: never below its sampling variance under "no edge", so a small family of similar
        # hypotheses cannot make the deflation vanish.
        var = max(float(sr.var(ddof=1)) if len(sr) > 1 else 0.0, 1 / m["bars"])
        args = (per_period[hid], m["bars"], m["skew"], m["kurtosis"])
        v["deflated_sharpe"] = deflated_sharpe(*args, max(n_ever, 2), var)
        hard = {"lookahead_free": v["lookahead"]["passed"],
                "sharpe": m.get("gate_sharpe", m["sharpe"]) >= h["min_oos_sharpe"],
                "profit_factor": m["profit_factor"] >= h["min_oos_profit_factor"],
                "net_return": m["net_return"] > h["min_oos_net_return"],
                "net_return_2x_costs": v["cost_stress"]["2.0"] > h["min_net_return_at_2x_costs"],
                "deflated_sharpe": v["deflated_sharpe"] >= h["min_deflated_sharpe"],
                "param_stability": v["neighbour_positive_share"] >= h["min_param_stability"],
                "trade_concentration": m["top5_trade_pnl_share"] <= h["max_top5_trade_profit_share"],
                "both_halves": min(v["halves"]) > h["min_walk_forward_sharpe"],
                "alpha_after_market": significant[hid]}
        if "alpha_halves" in v:
            hard["alpha_second_half"] = v["alpha_halves"][1]["alpha_ann"] > 0
        soft = {"min_oos_trades": m["n_trades"] >= gates["soft"]["min_oos_trades"],
                "beats_universe_sharpe": m["sharpe"] > v["benchmarks"]["universe_sharpe"],
                f"beats_{bench}_sharpe": m["sharpe"] > v["benchmarks"][f"{bench}_sharpe"],
                "beats_vol_matched_return": m["net_return"] > v["benchmarks"]["universe_vol_matched_return"]}
        v["hard_gates"], v["soft_gates"] = hard, soft
        v["failed_hard"] = [g for g, ok in hard.items() if not ok]
        v["failed_soft"] = [g for g, ok in soft.items() if not ok]
        v["verdict"] = "REJECTED" if v["failed_hard"] else "NEEDS_REVIEW" if v["failed_soft"] else "PASSED"
    return {"study_id": cfg.study_id, "ordinal": ordinal, "study_alpha": alpha, "n_hypotheses_ever": n_ever,
            "prior_v1_trials_disclosed": v1_trials, "gates_version": gates.get("version"), "hypotheses": rows,
            "output": "RESEARCH_CANDIDATES" if any(v["verdict"] == "PASSED" for v in rows.values()) else "NO TRADE"}


# ---------------------------------------------------------------------------------------------- registration, one run
def code_digest() -> str:
    from .. import backtesting, market_data
    here = Path(__file__)
    files = [here, *(Path(backtesting.__file__).parent / f for f in ("portfolio.py", "futures.py", "metrics.py", "costs.py")),
             *(Path(market_data.__file__).parent / f for f in ("panel.py", "binance_vision.py", "french.py", "futures.py",
                                                               "currencies.py"))]
    h = hashlib.sha256()
    for f in files:
        h.update(f.name.encode() + b"\0" + f.read_text(encoding="utf-8").encode() + b"\0")
    return h.hexdigest()


FIRST_STUDY = "v2-001"


def panel_name(study_id: str) -> str:
    """Name of a study's configuration file and panel directory; the first study keeps its original one."""
    if not re.fullmatch(r"v2-\d{3}", study_id):
        raise StudyError(f"invalid study id {study_id!r}")
    return "study_v2" if study_id == FIRST_STUDY else f"study_{study_id.replace('-', '_')}"


def load_study(config_dir: Path, study_id: str) -> tuple[dict, StudyConfig]:
    path = config_dir / f"{panel_name(study_id)}.yaml"
    if not path.exists():
        raise StudyError(f"no configuration for {study_id}: {path.name}")
    raw = load_yaml(path)
    cfg = StudyConfig(**raw)
    if cfg.study_id != study_id:
        raise StudyError(f"{path.name} describes {cfg.study_id}, not {study_id}")
    return raw, cfg


class Study:
    def __init__(self, reg: Registry, config_dir: Path, study_id: str = FIRST_STUDY):
        self.reg = reg
        self.raw, self.cfg = load_study(config_dir, study_id)
        self.gates = load_yaml(config_dir / "validation.yaml")

    def manifest(self, panel: Panel) -> dict:
        if panel.build.get("data_config") != self.cfg.data:
            raise StudyError("the panel was built with other data rules; run `aiq study data` again")
        return {"config": self.raw, "gates": self.gates, "code_digest": code_digest(), "dataset_id": panel.dataset_id,
                "data_build": panel.build, "libraries": {m.__name__: m.__version__ for m in (np, pd, scipy)}}

    @staticmethod
    def digest(manifest: dict) -> str:
        return hashlib.sha256(canonical(manifest).encode()).hexdigest()

    def _rows(self, kind: str) -> list[ExperimentRow]:
        with self.reg.sf() as s:
            return list(s.scalars(select(ExperimentRow).where(ExperimentRow.kind == kind).order_by(ExperimentRow.seq)))

    def _of(self, kind: str) -> ExperimentRow | None:
        return next((r for r in self._rows(kind) if r.strategy_id == f"study:{self.cfg.study_id}"), None)

    def _record(self, kind: str, digest: str, dataset_id: str, payload: dict) -> None:
        self.reg.record_experiment(f"study:{self.cfg.study_id}", digest[:16], dataset_id, SPLIT, kind, payload)

    def _counts(self, before: int | None = None) -> dict:
        """Place of this study in the error budget. The ledger must hold every earlier study exactly as registered:
        on an empty or wrong database the gates would silently be easier."""
        firsts: dict[str, ExperimentRow] = {}
        for r in self._rows(REGISTERED):
            firsts.setdefault(r.strategy_id, r)
        for sid, digest in self.cfg.prior_studies.items():
            row = firsts.get(f"study:{sid}")
            if row is None or json.loads(row.payload)["digest"] != digest or (before is not None and row.seq > before):
                raise StudyError(f"this ledger does not hold the registration of {sid}; use the ledger of the earlier studies")
        ordinal = 1 + len(self.cfg.prior_studies)
        mine = f"study:{self.cfg.study_id}"
        ever = sum(len(json.loads(r.payload)["hypotheses"]) for k, r in firsts.items() if k != mine) + len(self.cfg.hypotheses)
        return {"ordinal": ordinal, "study_alpha": study_alpha(float(self.cfg.statistics["family_alpha"]), ordinal),
                "n_hypotheses_ever": ever}

    def register(self, panel: Panel) -> dict:
        man = self.manifest(panel)
        counts = self._counts()
        dig = self.digest(man)
        old = self._of(REGISTERED)
        if old is not None:
            if json.loads(old.payload)["digest"] == dig:
                return {"study_id": self.cfg.study_id, "digest": dig, "status": "already registered"}
            raise StudyError(f"{self.cfg.study_id} is registered with another configuration, code or dataset; "
                             "a change needs a new study_id")
        self._record(REGISTERED, dig, panel.dataset_id, {"digest": dig, "manifest": man,
                                                         "hypotheses": [h.id for h in self.cfg.hypotheses], **counts})
        if json.loads(self._of(REGISTERED).payload)["digest"] != dig:     # the first record of a study id counts
            raise StudyError(f"{self.cfg.study_id} was registered by another process with a different configuration")
        return {"study_id": self.cfg.study_id, "digest": dig, "status": "registered", **counts}

    def run(self, panel: Panel) -> dict:
        reg = self._of(REGISTERED)
        dig = self.digest(self.manifest(panel))
        if reg is None:
            raise StudyError("not registered: run `aiq study register` first")
        if json.loads(reg.payload)["digest"] != dig:
            raise StudyError("configuration, code or data differ from the registration; refusing to evaluate")
        done = self._of(RESULT)
        if done is not None:
            raise StudyError(f"{self.cfg.study_id} was already evaluated at {done.ts}; one evaluation per study")
        if not self.reg.verify_ledger()[0]:
            raise StudyError("experiment ledger does not verify")
        counts = self._counts(before=reg.seq)
        if self._of(STARTED) is None:           # an interrupted run may repeat: same digest, same numbers
            self._record(STARTED, dig, panel.dataset_id, {"digest": dig})
        v1 = self.reg.count_trials("grid_dev") + self.reg.count_trials("oos_validation")
        out = evaluate(panel, self.cfg, self.gates, counts["ordinal"], counts["n_hypotheses_ever"], v1)
        out |= {"digest": dig, "dataset_id": panel.dataset_id, "evaluated_at": datetime.now(UTC).isoformat(),
                "holdout_accessed": False}
        self._record(RESULT, dig, panel.dataset_id, out)
        return json.loads(self._of(RESULT).payload)       # the first result of a study is THE result

    def status(self) -> dict:
        reg, res = self._of(REGISTERED), self._of(RESULT)
        return {"study_id": self.cfg.study_id, "registered_at": reg.ts if reg else None,
                "started": self._of(STARTED) is not None, "evaluated_at": res.ts if res else None,
                "result": json.loads(res.payload) if res else None}
