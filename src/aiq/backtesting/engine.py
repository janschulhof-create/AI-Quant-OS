"""Deterministic, bar-based, long-only spot backtester.

Timing model: target exposure decided at bar t close; orders fill at the OPEN of bar t+delay.
Fill price = open * (1 +/- (half_spread + slippage)); fee charged in quote currency on fill notional.
No leverage (buys limited by cash), no shorts (sells limited by holdings). Quantities are rounded down to
the lot step; orders below min notional are skipped; size is capped by a volume participation limit.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .costs import CostModel, ExecutionConstraints


@dataclass
class Fill:
    ts: pd.Timestamp
    side: str
    qty: float
    price: float
    ref_price: float
    fee: float
    impact_cost: float


@dataclass
class BacktestResult:
    equity: pd.Series
    exposure: pd.Series
    fills: list[Fill]
    initial_cash: float
    total_fees: float
    total_impact: float
    skipped_orders: int
    trades: pd.DataFrame = field(default_factory=pd.DataFrame)

    @property
    def returns(self) -> pd.Series:
        return self.equity.pct_change().fillna(0.0)


def run_backtest(df: pd.DataFrame, target: pd.Series, costs: CostModel | None = None,
                 constraints: ExecutionConstraints | None = None, initial_cash: float = 100_000.0,
                 start: pd.Timestamp | None = None, end: pd.Timestamp | None = None) -> BacktestResult:
    costs = costs or CostModel()
    cons = constraints or ExecutionConstraints()
    if not target.index.equals(df.index):
        raise ValueError("target must be aligned to df index")
    if target.isna().any() or (target < 0).any() or (target > 1).any():
        raise ValueError("target exposure must be within [0, 1] with no NaN (long-only, no leverage)")
    # Evaluate only inside [start, end]; signals are computed on full history beforehand (warm-up allowed).
    mask = np.ones(len(df), bool)
    if start is not None:
        mask &= df.index >= start
    if end is not None:
        mask &= df.index <= end
    idx = df.index[mask]
    o = df["open"].to_numpy()[mask]
    c = df["close"].to_numpy()[mask]
    qv = df["quote_volume"].to_numpy()[mask]
    tgt = target.to_numpy()[mask]
    n = len(idx)
    d = cons.execution_delay_bars
    cash, qty = float(initial_cash), 0.0
    eq = np.empty(n)
    expo = np.empty(n)
    fills: list[Fill] = []
    fees = impact = 0.0
    skipped = 0
    imp, fr = costs.price_impact, costs.fee_rate
    for i in range(n):
        j = i - d  # decision bar whose close signal executes at this bar's open
        if j >= 0:
            px = o[i]
            equity_open = cash + qty * px
            cur_w = qty * px / equity_open if equity_open > 0 else 0.0
            want = tgt[j]
            if abs(want - cur_w) > cons.rebalance_threshold or (want == 0.0 and qty > 0):
                delta_notional = (want - cur_w) * equity_open
                cap = cons.max_participation * qv[i]
                if abs(delta_notional) > cap:
                    delta_notional = math.copysign(cap, delta_notional)
                if delta_notional > 0:
                    fpx = px * (1 + imp)
                    buy_qty = min(delta_notional, cash / (1 + fr)) / fpx
                    buy_qty = math.floor(buy_qty / cons.qty_step) * cons.qty_step
                    notional = buy_qty * fpx
                    if buy_qty > 0 and notional >= cons.min_notional:
                        fee = notional * fr
                        cash -= notional + fee
                        qty += buy_qty
                        fees += fee
                        impact += buy_qty * (fpx - px)
                        fills.append(Fill(idx[i], "buy", buy_qty, fpx, px, fee, buy_qty * (fpx - px)))
                    else:
                        skipped += 1
                elif delta_notional < 0:
                    fpx = px * (1 - imp)
                    sell_qty = qty if want == 0.0 else min(qty, -delta_notional / px)
                    if want != 0.0:
                        sell_qty = math.floor(sell_qty / cons.qty_step) * cons.qty_step
                    notional = sell_qty * fpx
                    if sell_qty > 0 and (notional >= cons.min_notional or want == 0.0):
                        fee = notional * fr
                        cash += notional - fee
                        qty -= sell_qty
                        if qty < 1e-12:
                            qty = 0.0
                        fees += fee
                        impact += sell_qty * (px - fpx)
                        fills.append(Fill(idx[i], "sell", sell_qty, fpx, px, fee, sell_qty * (px - fpx)))
                    else:
                        skipped += 1
        eq[i] = cash + qty * c[i]
        expo[i] = qty * c[i] / eq[i] if eq[i] > 0 else 0.0
    res = BacktestResult(pd.Series(eq, index=idx), pd.Series(expo, index=idx), fills, initial_cash,
                         fees, impact, skipped)
    res.trades = round_trips(fills)
    return res


def round_trips(fills: list[Fill]) -> pd.DataFrame:
    """Aggregate fills into flat->long->flat round trips with net P&L (fees and impact included)."""
    rows, qty, cost, entry_ts = [], 0.0, 0.0, None
    for f in fills:
        if f.side == "buy":
            if qty == 0:
                entry_ts, cost = f.ts, 0.0
            qty += f.qty
            cost += f.qty * f.price + f.fee
        else:
            avg = cost / qty if qty > 0 else 0.0
            proceeds = f.qty * f.price - f.fee
            pnl = proceeds - avg * f.qty
            cost -= avg * f.qty
            qty -= f.qty
            if rows and rows[-1]["open"]:
                rows[-1]["pnl"] += pnl
            else:
                rows.append({"entry": entry_ts, "exit": None, "pnl": pnl, "open": True})
            if qty <= 1e-12:
                rows[-1]["exit"], rows[-1]["open"] = f.ts, False
                qty, cost = 0.0, 0.0
    return pd.DataFrame(rows, columns=["entry", "exit", "pnl", "open"])
