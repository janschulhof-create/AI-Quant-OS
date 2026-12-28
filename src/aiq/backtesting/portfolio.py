"""Deterministic long-only multi-asset spot backtester on a daily panel (study protocol v2).

Timing: target weights decided at the close of day t are traded at the OPEN of day t+1. Sells go first; buys are scaled
down together when cash is short. Every order is capped by a share of the PREVIOUS day's quote volume
(the fill day's volume is unknown at its open). An instrument that stops
trading while held is sold at its last close minus `forced_exit_haircut` and costs: strategies cannot see it coming.
No leverage, no shorts. Weights refer to instruments, never to pairs across a relisting."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..market_data.panel import Panel
from .costs import CostModel


@dataclass
class PortfolioResult:
    equity: pd.Series
    exposure: pd.Series
    episodes: pd.DataFrame     # one row per flat -> held -> flat period of one instrument, net of costs;
                               # contribution = pnl / portfolio equity at entry (comparable over years of compounding)
    turnover: float            # traded notional / mean equity / year
    costs: float
    forced_exits: int

    @property
    def returns(self) -> pd.Series:
        return self.equity.pct_change().iloc[1:]


def run_portfolio(panel: Panel, weights: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp, costs: CostModel,
                  initial_cash: float, max_participation: float, rebalance_tolerance: float,
                  forced_exit_haircut: float, periods_per_year: int = 365) -> PortfolioResult:
    """weights: rows = decision days (close), columns = panel instruments, values >= 0, row sum <= 1. Decisions from
    before `start` are ignored: every run starts in cash. `rebalance_tolerance`: a holding is left alone while it is within
    this RELATIVE distance of its target; entries and exits always trade."""
    w = weights.to_numpy(dtype=float)
    if list(weights.columns) != list(panel.close.columns):
        raise ValueError("weights must have the panel's instruments as columns")
    if np.isnan(w).any() or (w < 0).any() or (w.sum(axis=1) > 1 + 1e-9).any():
        raise ValueError("weights must be >= 0, not NaN and sum to at most 1 (long-only, no leverage)")
    days = panel.close.index[(panel.close.index >= start) & (panel.close.index <= end)]
    decide = {d: w[i] for i, d in enumerate(weights.index)}
    o, c, qv = (f.loc[days].to_numpy(dtype=float) for f in (panel.open, panel.close, panel.quote_volume))
    alive = panel.close.notna().to_numpy()
    pos = np.arange(len(panel.close))[:, None]
    last_all = np.where(alive, pos, -1).max(axis=0)          # last bar of each instrument in the panel
    offset = panel.close.index.get_loc(days[0])
    panel_end = len(panel.close) - 1

    n = c.shape[1]
    qty, mark, basis = np.zeros(n), np.zeros(n), np.zeros(n)  # basis: net cash put into the current episode
    opened: list = [None] * n
    entry_equity = np.ones(n)
    cash, paid, traded, forced = float(initial_cash), 0.0, 0.0, 0
    imp, fee = costs.price_impact, costs.fee_rate
    eq, expo, episodes = np.empty(len(days)), np.empty(len(days)), []

    def close_episode(k: int, day) -> None:
        episodes.append((panel.close.columns[k], opened[k], day, -basis[k], -basis[k] / entry_equity[k], False))
        qty[k], basis[k], opened[k] = 0.0, 0.0, None

    for i, day in enumerate(days):
        for k in np.flatnonzero(qty > 0):                    # the pair stopped trading: forced exit
            if last_all[k] < offset + i and last_all[k] < panel_end:
                gross = qty[k] * mark[k]
                got = gross * (1 - forced_exit_haircut) * (1 - imp) * (1 - fee)
                cash += got
                basis[k] -= got
                paid += gross - got
                traded += gross
                forced += 1
                close_episode(k, day)
        target = decide.get(days[i - 1]) if i else None
        if target is not None:
            has = ~np.isnan(o[i])
            px = np.where(has, o[i], mark)                   # no bar today: valued at the last close, not traded
            equity = cash + float(qty @ px)
            delta = target * equity - qty * px
            exits = (target == 0) & (qty > 0)
            act = has & (exits | (np.abs(delta) > rebalance_tolerance * target * equity))
            cap = max_participation * np.nan_to_num(qv[i - 1])
            delta = np.where(act, np.clip(delta, -cap, cap), 0.0)
            for k in np.flatnonzero(delta < 0):
                sell = min(qty[k], -delta[k] / px[k])
                got = sell * px[k] * (1 - imp) * (1 - fee)
                cash += got
                basis[k] -= got
                qty[k] -= sell
                paid += sell * px[k] - got
                traded += sell * px[k]
                if qty[k] * px[k] < 1e-6:
                    close_episode(k, day)
            buys = np.flatnonzero(delta > 0)
            gross_up = (1 + imp) * (1 + fee)
            need = float(delta[buys].sum()) * gross_up
            scale = min(1.0, cash / need) if need > 0 else 0.0
            for k in buys:
                spend = delta[k] * scale
                if spend <= 0:
                    continue
                if opened[k] is None:
                    opened[k], entry_equity[k] = day, equity
                cash -= spend * gross_up
                basis[k] += spend * gross_up
                qty[k] += spend / px[k]
                paid += spend * (gross_up - 1)
                traded += spend
            cash = max(cash, 0.0)                            # float dust only: buys are scaled to the cash available
        mark = np.where(np.isnan(c[i]), mark, c[i])
        invested = float(qty @ mark)
        eq[i] = cash + invested
        expo[i] = invested / eq[i] if eq[i] > 0 else 0.0
    for k in np.flatnonzero(qty > 0):                        # still held: marked to market, so nothing is left out
        episodes.append((panel.close.columns[k], opened[k], days[-1], qty[k] * mark[k] - basis[k],
                         (qty[k] * mark[k] - basis[k]) / entry_equity[k], True))
    equity_s = pd.Series(eq, index=days)
    years = len(days) / periods_per_year
    return PortfolioResult(equity_s, pd.Series(expo, index=days),
                           pd.DataFrame(episodes, columns=["instrument", "entry", "exit", "pnl", "contribution", "open"]),
                           traded / float(equity_s.mean()) / years, paid, forced)
