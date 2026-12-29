"""Deterministic long-short futures backtester on a daily panel (study protocol v2, section 13).

Timing: target weights decided at the close of day t are traded at the NEXT close with a price in that market; until then the
old position is held. A weight is the contract value as a share of equity, negative for a short. Between trades the number of
contracts is constant. Returns are those of the held contract, so equity is in excess of the T-bill rate and idle cash earns
nothing. Costs: `cost` (share of the traded value) on every trade, and twice on every day the held contract is rolled into
the next one. An optional `holding` is paid daily on the position. Not modelled: whole contracts, margin calls and the
currency move on a foreign profit."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..market_data.panel import Panel
from .portfolio import PortfolioResult


def run_futures(panel: Panel, weights: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp, cost_multiplier: float,
                initial_cash: float, max_gross: float, rebalance_tolerance: float, periods_per_year: int,
                split_at_roll: bool = False) -> PortfolioResult:
    """weights: rows = decision days, columns = markets. Decisions from before `start` are ignored: every run starts flat.
    An episode is one period with the same direction in one market; with `split_at_roll` it also ends, and a new one starts, on
    every roll day. `roll` is the share of the position that is replaced that day (1 for a futures contract)."""
    w = weights.to_numpy(dtype=float)
    if list(weights.columns) != list(panel.close.columns):
        raise ValueError("weights must have the panel's markets as columns")
    if np.isnan(w).any() or (np.abs(w).sum(axis=1) > max_gross + 1e-9).any():
        raise ValueError(f"weights must not be NaN and their absolute sum at most {max_gross}")
    days = panel.close.index[(panel.close.index >= start) & (panel.close.index <= end)]
    decide = {d: w[i] for i, d in enumerate(weights.index)}
    moves = panel.close.pct_change(fill_method=None).loc[days].fillna(0.0).to_numpy()
    roll = np.nan_to_num(panel.extra["roll"].loc[days].to_numpy(dtype=float))
    traded = panel.extra["traded"].loc[days].to_numpy(dtype=float) > 0
    rate = panel.extra["cost"].loc[days].to_numpy(dtype=float) * cost_multiplier
    fee_rate = panel.extra["holding"].loc[days].fillna(0.0).to_numpy() * cost_multiplier if "holding" in panel.extra else None
    listed = panel.close.loc[days].notna().to_numpy()

    n = moves.shape[1]
    pos, target, waiting = np.zeros(n), np.zeros(n), np.zeros(n, dtype=bool)     # pos: contract value in dollars, signed
    pnl, entry_equity, opened = np.zeros(n), np.ones(n), [None] * n
    equity, paid, volume, ended = float(initial_cash), 0.0, 0.0, 0
    eq, expo, episodes = np.empty(len(days)), np.empty(len(days)), []

    def close_episode(k: int, day, still_open: bool = False) -> None:
        episodes.append((panel.close.columns[k], opened[k], day, pnl[k], pnl[k] / entry_equity[k], still_open))
        pnl[k], opened[k] = 0.0, None

    for i, day in enumerate(days):
        gain = pos * moves[i]
        pnl += gain
        equity += float(gain.sum())
        if fee_rate is not None:                             # paid on the position of the day before
            fee = fee_rate[i] * np.abs(pos)
            pnl -= fee
            equity -= float(fee.sum())
            paid += float(fee.sum())
        pos *= 1 + moves[i]
        rolled = (roll[i] > 0) & (pos != 0)
        if rolled.any():
            fee = 2 * roll[i] * np.nan_to_num(rate[i]) * np.abs(pos)
            pnl -= fee
            equity -= float(fee.sum())
            paid += float(fee.sum())
            volume += 2 * float((roll[i] * np.abs(pos)).sum())
            for k in np.flatnonzero(rolled) if split_at_roll else ():
                close_episode(k, day)
                opened[k], entry_equity[k] = day, equity
        if equity <= 0:
            raise ValueError(f"the portfolio lost everything on {day.date()}")
        gone = (pos != 0) & ~listed[i]                       # the market ended: closed at its last price
        for k in np.flatnonzero(gone):
            fee = abs(pos[k]) * rate[i - 1, k]
            pnl[k] -= fee
            equity -= fee
            paid += fee
            volume += abs(pos[k])
            pos[k] = 0.0
            ended += 1
            close_episode(k, day)
        if i and days[i - 1] in decide:
            target, waiting = decide[days[i - 1]], np.ones(n, dtype=bool)
        now = waiting & traded[i] & listed[i]
        if now.any():
            want = target * equity
            turn = (np.sign(want) != np.sign(pos)) & (want != pos)
            act = now & (turn | (np.abs(want - pos) > rebalance_tolerance * np.abs(want)))
            waiting &= ~now
            base = equity                                    # every order of a day is sized on the same equity
            for k in np.flatnonzero(act):
                size = abs(want[k] - pos[k])
                fee = size * rate[i, k]
                if np.sign(want[k]) != np.sign(pos[k]) and pos[k] != 0:
                    out = abs(pos[k]) * rate[i, k]           # the closing part belongs to the old episode
                    pnl[k] -= out
                    close_episode(k, day)
                    pnl[k] = -(fee - out)
                else:
                    pnl[k] -= fee
                if want[k] != 0 and opened[k] is None:
                    opened[k], entry_equity[k] = day, base
                equity -= fee
                paid += fee
                volume += size
                pos[k] = want[k]
        eq[i] = equity
        expo[i] = float(np.abs(pos).sum()) / equity
    for k in np.flatnonzero(pos != 0):
        close_episode(k, days[-1], True)
    equity_s = pd.Series(eq, index=days)
    return PortfolioResult(equity_s, pd.Series(expo, index=days),
                           pd.DataFrame(episodes, columns=["instrument", "entry", "exit", "pnl", "contribution", "open"]),
                           volume / float(equity_s.mean()) / (len(days) / periods_per_year), paid, ended)
