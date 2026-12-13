"""Portfolio tracking for the paper account, event-sourced from the execution service's fill ledger.

Cash, positions, average cost, realised P&L and fees are recomputed from fills (never edited in place), so the
portfolio can always be rebuilt and reconciled against the venue's balances."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, Integer, String, event, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base
from ..risk.engine import PortfolioState


class ExecFillRow(Base):
    """Client-side fill ledger (copied idempotently from the venue by fill_id)."""
    __tablename__ = "exec_fills"
    fill_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    account: Mapped[str] = mapped_column(String(64), index=True)
    venue_seq: Mapped[int] = mapped_column(Integer)
    client_order_id: Mapped[str] = mapped_column(String(36), index=True)
    strategy_id: Mapped[str] = mapped_column(String(64), index=True)
    symbol: Mapped[str] = mapped_column(String(20))
    side: Mapped[str] = mapped_column(String(4))
    qty: Mapped[float] = mapped_column(Float)
    price: Mapped[float] = mapped_column(Float)
    fee: Mapped[float] = mapped_column(Float)
    decision_price: Mapped[float | None] = mapped_column(Float, nullable=True)   # close at decision time
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PortfolioSnapshotRow(Base):
    __tablename__ = "portfolio_snapshots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account: Mapped[str] = mapped_column(String(64), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    equity: Mapped[float] = mapped_column(Float)
    cash: Mapped[float] = mapped_column(Float)
    positions: Mapped[dict] = mapped_column(JSON)
    prices: Mapped[dict] = mapped_column(JSON)
    by_strategy: Mapped[dict] = mapped_column(JSON)


class CapitalFlowRow(Base):
    """External capital movements (deposits > 0, withdrawals < 0) of an account; append-only. The paper account has
    none today (fixed initial cash); the table exists so that reports compute time-weighted returns that never count
    a deposit as profit. Recording a flow on a real account is an owner action (not automated)."""
    __tablename__ = "capital_flows"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account: Mapped[str] = mapped_column(String(64), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    amount_usd: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(String(200), default="")


@event.listens_for(CapitalFlowRow, "before_update")
@event.listens_for(CapitalFlowRow, "before_delete")
def _flows_append_only(*_):
    raise PermissionError("capital flows are append-only")


class PortfolioTracker:
    def __init__(self, sf: sessionmaker[Session], account: str, initial_cash: float):
        self.sf, self.account, self.initial_cash = sf, account, initial_cash

    def fills(self, strategy_id: str | None = None, session: Session | None = None,
              max_seq: int | None = None) -> list[ExecFillRow]:
        """Fills in venue order. ``session`` reads inside the caller's (locked) transaction; ``max_seq`` limits the
        ledger to fills up to a venue sequence number (consistent reconciliation against a venue snapshot)."""
        q = select(ExecFillRow).where(ExecFillRow.account == self.account)
        if strategy_id:
            q = q.where(ExecFillRow.strategy_id == strategy_id)
        if max_seq is not None:
            q = q.where(ExecFillRow.venue_seq <= max_seq)
        q = q.order_by(ExecFillRow.venue_seq, ExecFillRow.ts)
        if session is not None:
            return list(session.scalars(q))
        with self.sf() as s:
            return list(s.scalars(q))

    def book(self, session: Session | None = None, max_seq: int | None = None) -> dict:
        cash = self.initial_cash
        pos: dict[str, float] = defaultdict(float)
        cost: dict[str, float] = defaultdict(float)          # remaining cost basis per symbol
        realized = fees = 0.0
        strat_pos: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        strat_cash: dict[str, float] = defaultdict(float)
        for f in self.fills(session=session, max_seq=max_seq):
            gross = f.qty * f.price
            fees += f.fee
            if f.side == "buy":
                cash -= gross + f.fee
                cost[f.symbol] += gross + f.fee
                pos[f.symbol] += f.qty
                strat_pos[f.strategy_id][f.symbol] += f.qty
                strat_cash[f.strategy_id] -= gross + f.fee
            else:
                avg = cost[f.symbol] / pos[f.symbol] if pos[f.symbol] > 0 else 0.0
                realized += gross - f.fee - avg * f.qty
                cost[f.symbol] -= avg * f.qty
                pos[f.symbol] -= f.qty
                cash += gross - f.fee
                strat_pos[f.strategy_id][f.symbol] -= f.qty
                strat_cash[f.strategy_id] += gross - f.fee
        positions = {k: v for k, v in pos.items() if abs(v) > 1e-12}
        avg_cost = {k: cost[k] / v for k, v in positions.items() if v > 0}
        return {"cash": cash, "positions": positions, "avg_cost": avg_cost, "realized_pnl": realized, "fees": fees,
                "strategy_positions": {k: {s: q for s, q in v.items() if abs(q) > 1e-12} for k, v in strat_pos.items()},
                "strategy_cash_flow": dict(strat_cash)}

    def equity(self, prices: dict[str, float], book: dict | None = None) -> float:
        b = book or self.book()
        return b["cash"] + sum(q * prices[s] for s, q in b["positions"].items())

    def state(self, prices: dict[str, float], now: datetime, session: Session | None = None) -> PortfolioState:
        """Risk-engine view. Fails closed (KeyError) if a held symbol has no price."""
        b = self.book(session=session)
        eq = self.equity(prices, b)
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if session is not None:
            return self._state(session, b, eq, day, prices)
        with self.sf() as s:
            return self._state(s, b, eq, day, prices)

    def _state(self, s: Session, b: dict, eq: float, day: datetime, prices: dict[str, float]) -> PortfolioState:
        first = s.scalar(select(PortfolioSnapshotRow).where(
            PortfolioSnapshotRow.account == self.account, PortfolioSnapshotRow.ts >= day)
            .order_by(PortfolioSnapshotRow.ts))
        prev = s.scalar(select(PortfolioSnapshotRow).where(
            PortfolioSnapshotRow.account == self.account, PortfolioSnapshotRow.ts < day)
            .order_by(PortfolioSnapshotRow.ts.desc()))
        peak = max([r.equity for r in s.scalars(select(PortfolioSnapshotRow).where(
            PortfolioSnapshotRow.account == self.account))] + [self.initial_cash, eq])
        day_start = prev.equity if prev is not None else (first.equity if first is not None else eq)
        return PortfolioState(equity=eq, cash=b["cash"], positions=b["positions"], prices=prices,
                              day_start_equity=day_start, peak_equity=peak)

    def snapshot(self, now: datetime, prices: dict[str, float]) -> dict:
        b = self.book()
        eq = self.equity(prices, b)
        by_strategy = {sid: {"cash_flow": b["strategy_cash_flow"].get(sid, 0.0),
                             "value": sum(q * prices[s] for s, q in p.items())}
                       for sid, p in b["strategy_positions"].items()}
        with self.sf.begin() as s:
            s.add(PortfolioSnapshotRow(account=self.account, ts=now, equity=eq, cash=b["cash"],
                                       positions=b["positions"], prices=prices, by_strategy=by_strategy))
        return {"ts": now.isoformat(), "equity": eq, "cash": b["cash"], "positions": b["positions"],
                "realized_pnl": b["realized_pnl"], "fees": b["fees"]}

    def equity_curve(self) -> list[tuple[datetime, float]]:
        with self.sf() as s:
            return [(r.ts, r.equity) for r in s.scalars(select(PortfolioSnapshotRow).where(
                PortfolioSnapshotRow.account == self.account).order_by(PortfolioSnapshotRow.ts))]
