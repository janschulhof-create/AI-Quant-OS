"""Market holding account: world equities plus CZK cash at a fixed share, on paper (config/holding.yaml, docs/MARKET_HOLDING.md).

A CALCULATION, not trading: no orders, no venue, no strategy, no LLM. It lives outside the strategy registry, the paper trading
account and the risk engine, and nothing in research or validation may read it. One append-only row per new fund price holds
the complete state. A trade decided at one price is carried out at the NEXT one, because a published price is already past.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import Date, DateTime, Float, Integer, String, UniqueConstraint, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..config import Environment, Settings, load_yaml
from ..market_data.fund_prices import FundDataError, PublicFundPrices
from ..registry.db import Base, utcnow

LABEL = "MARKET HOLDING (paper calculation, not a validated strategy)"


class HoldingRow(Base):
    __tablename__ = "holding_valuations"
    __table_args__ = (UniqueConstraint("account", "price_day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    account: Mapped[str] = mapped_column(String(64))
    price_day: Mapped[date] = mapped_column(Date)
    price: Mapped[float] = mapped_column(Float)                  # fund price in its currency
    fx: Mapped[float] = mapped_column(Float)                     # CZK per unit of that currency
    units: Mapped[float] = mapped_column(Float)
    cash_czk: Mapped[float] = mapped_column(Float)
    value_czk: Mapped[float] = mapped_column(Float)
    equity_target: Mapped[float] = mapped_column(Float)
    interest_czk: Mapped[float] = mapped_column(Float)
    trade_czk: Mapped[float] = mapped_column(Float)              # bought (+) or sold (-) at this price
    cost_czk: Mapped[float] = mapped_column(Float)
    pending: Mapped[str | None] = mapped_column(String(32), nullable=True)    # trade due at the next price, and why
    config_version: Mapped[int] = mapped_column(Integer)


@event.listens_for(HoldingRow, "before_update")
@event.listens_for(HoldingRow, "before_delete")
def _append_only(*_):
    raise PermissionError("holding_valuations is append-only")


@dataclass(frozen=True)
class Target:
    decided: date
    effective: date
    equity_share: float


def load_holding_config(config_dir: Path) -> dict:
    cfg = load_yaml(Path(config_dir) / "holding.yaml")
    targets = [Target(**t) for t in cfg["targets"]]
    for i, t in enumerate(targets):
        if not 0 <= t.equity_share <= 1:
            raise ValueError("holding.yaml: equity_share must be between 0 and 1 (no leverage, no short positions)")
        if i and t.effective <= targets[i - 1].effective:
            raise ValueError("holding.yaml: targets must be in the order of their effective day")
        if i and t.effective - t.decided < timedelta(days=int(cfg["min_notice_days"])):
            raise ValueError(f"holding.yaml: a new share needs {cfg['min_notice_days']} days between decision and effect")
    if not targets or cfg["initial_cash_czk"] <= 0 or not 0 <= cfg["cost_rate"] < 0.1:
        raise ValueError("holding.yaml: targets, initial_cash_czk or cost_rate is invalid")
    return {**cfg, "targets": targets}


def interest(cash: float, start: date, end: date, rates: list[tuple[date, float]], haircut_pp: float) -> float:
    """Simple interest for the days from `start` to `end` at the rate valid on each day."""
    if rates[0][0] > start:
        raise FundDataError("repo rates start too late")
    total = 0.0
    for i in range((end - start).days):
        day = start + timedelta(days=i)
        total += max([r for d, r in rates if d <= day][-1] - haircut_pp, 0.0)
    return cash * total / 100 / 365


def trade_to_target(equity: float, value: float, share: float, cost_rate: float) -> float:
    """Amount to buy (+) or sell (-) so that the share is met AFTER the cost is paid from cash."""
    gap = share * value - equity
    return gap / (1 + share * cost_rate if gap > 0 else 1 - share * cost_rate)


class HoldingAccount:
    def __init__(self, sf: sessionmaker[Session], config_dir: Path, source=None):
        self.sf, self.cfg = sf, load_holding_config(config_dir)
        self.source = source or PublicFundPrices(self.cfg["fund"])

    def _last(self, s: Session) -> HoldingRow | None:
        return s.scalar(select(HoldingRow).where(HoldingRow.account == self.cfg["account"])
                        .order_by(HoldingRow.price_day.desc()).limit(1))

    def _target(self, day: date) -> float:
        valid = [t for t in self.cfg["targets"] if t.effective <= day]
        if not valid:
            raise ValueError("holding.yaml: no target is effective yet")
        return valid[-1].equity_share

    def _due(self, last: HoldingRow, day: date, share: float, target: float) -> str | None:
        """Reason for a trade at the next price, or None."""
        if target != last.equity_target:
            return "new_target"
        if (day.year, day.month) == (last.price_day.year, last.price_day.month):
            return None
        drift = abs(share - target)
        if drift > self.cfg["drift_band"]:
            return "drift"
        return "yearly" if day.month == self.cfg["yearly_month"] and drift > self.cfg["yearly_min_drift"] else None

    def step(self, now: datetime | None = None) -> dict:
        """Value the account at the newest price; idempotent per price day."""
        cfg, today = self.cfg, (now or datetime.now(UTC)).date()
        q = self.source.latest()
        if not 0 <= (today - q.day).days <= cfg["max_price_age_days"]:
            raise FundDataError(f"newest fund price is of {q.day}, today is {today}")
        target = self._target(today)
        with self.sf() as s:
            last = self._last(s)
        if last is not None and q.day <= last.price_day:
            return {"action": "NO_NEW_PRICE", "price_day": str(last.price_day)}
        trade = cost = earned = 0.0
        pending: str | None
        if last is None:
            units, cash, pending = 0.0, float(cfg["initial_cash_czk"]), "initial"
        else:
            for name, new, old in (("fund price", q.price, last.price), ("exchange rate", q.fx, last.fx)):
                if abs(new / old - 1) > cfg["max_jump"]:
                    raise FundDataError(f"{name} changed from {old} to {new}: needs a check by a person")
            earned = interest(last.cash_czk, last.price_day, q.day, self.source.repo_rates(), cfg["cash_haircut_pp"])
            units, cash = last.units, last.cash_czk + earned
            equity = units * q.price * q.fx
            if last.pending:
                trade = trade_to_target(equity, equity + cash, target, cfg["cost_rate"])
                cost = abs(trade) * cfg["cost_rate"]
                units, cash = units + trade / (q.price * q.fx), cash - trade - cost
                pending = None
            else:
                pending = self._due(last, q.day, equity / (equity + cash), target)
        row = HoldingRow(account=cfg["account"], price_day=q.day, price=q.price, fx=q.fx, units=units, cash_czk=cash,
                         value_czk=units * q.price * q.fx + cash, equity_target=target, interest_czk=earned,
                         trade_czk=trade, cost_czk=cost, pending=pending, config_version=cfg["version"])
        try:
            with self.sf.begin() as s:
                s.add(row)
        except IntegrityError:           # another process valued the same day first
            return {"action": "NO_NEW_PRICE", "price_day": str(q.day)}
        new_month = last is not None and (q.day.year, q.day.month) != (last.price_day.year, last.price_day.month)
        return {"action": "TRADE" if trade else "START" if last is None else "VALUED", "new_month": new_month,
                **self.status()}

    def status(self) -> dict:
        """Read model for the dashboard, the CLI and notifications."""
        with self.sf() as s:
            rows = list(s.scalars(select(HoldingRow).where(HoldingRow.account == self.cfg["account"])
                                  .order_by(HoldingRow.price_day)))
        out = {"label": LABEL, "simulated": True, "currency": "CZK", "fund": self.cfg["fund"],
               "initial_czk": float(self.cfg["initial_cash_czk"]), "started": bool(rows)}
        if not rows:
            return out
        r, peak, worst = rows[-1], 0.0, 0.0
        for x in rows:
            peak = max(peak, x.value_czk)
            worst = min(worst, x.value_czk / peak - 1)
        equity = r.value_czk - r.cash_czk
        return {**out, "since": str(rows[0].price_day), "price_day": str(r.price_day), "price": r.price, "fx": r.fx,
                "value_czk": r.value_czk, "equity_czk": equity, "cash_czk": r.cash_czk,
                "equity_share": equity / r.value_czk, "equity_target": r.equity_target, "pending": r.pending,
                "return": r.value_czk / self.cfg["initial_cash_czk"] - 1, "drawdown": r.value_czk / peak - 1,
                "max_drawdown": worst, "interest_czk": sum(x.interest_czk for x in rows),
                "cost_czk": sum(x.cost_czk for x in rows),
                "history": [[f"{x.price_day}T00:00:00Z", x.value_czk] for x in rows],
                "trades": [{"price_day": str(x.price_day), "trade_czk": x.trade_czk, "cost_czk": x.cost_czk}
                           for x in rows if x.trade_czk][::-1]}


def run_scheduled(settings: Settings, sf: sessionmaker[Session], source=None, now: datetime | None = None) -> dict:
    """Daily task: value the account, then queue a notification once a month and after every trade."""
    if settings.environment is Environment.LIVE or settings.live_trading_enabled:
        raise PermissionError("the market holding account exists on paper only")
    out = HoldingAccount(sf, settings.config_dir, source).step(now)
    if out["action"] == "TRADE" or out.get("new_month"):
        from ..notifications import Notifier
        with Notifier(sf, settings.config_dir, adapter=None) as n:       # queue only; delivery by notify_dispatch
            n.enqueue(f"holding:{out['price_day']}", "info", "holding", f"Market holding account {out['price_day']}",
                      f"Value {out['value_czk']:,.0f} CZK ({out['return']:+.2%} since {out['since']}), equities "
                      f"{out['equity_share']:.1%} (target {out['equity_target']:.0%}), drawdown {out['drawdown']:.1%}, "
                      f"trade due: {out['pending'] or 'none'}. Paper calculation, not a validated strategy.")
    return {k: v for k, v in out.items() if k not in ("history", "trades", "fund")}
