"""SIMULATED exchange ("paper venue"). No real orders, no credentials, no network.

The venue keeps its own persistent book (orders, fills, balances) in tables separate from the execution service's
records, so reconciliation compares two independent ledgers exactly as it would against a real exchange.

Matching is driven by CLOSED real market bars (`process_bar`):
- an order is eligible for a bar only if it was accepted at or before the bar's open time (no fills on the past);
  a MARKET order accepted within `market_fill_grace_seconds` after a bar's open (the decision is taken just after
  the previous close) may fill at that open, matching the backtester's next-open assumption; later orders wait for
  the next bar's open (e.g. decisions made hours late because the data feed is delayed);
- MARKET: fills at open * (1 +/- (half_spread + slippage));
- LIMIT: buy fills if low <= limit at min(open, limit); sell fills if high >= limit at max(open, limit);
- STOP_MARKET (sell): triggers if low <= stop, fills at min(open, stop) * (1 - impact) (gaps fill below the stop);
- quantity per bar is capped at `max_participation` of the bar's quote volume -> PARTIAL fills that continue on
  later bars until filled or cancelled;
- fees are charged in the quote asset at `fee_bps`.
Every result of this module is SIMULATED and must be labelled as such wherever it is reported.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import DateTime, Float, Integer, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base
from .models import (
    TERMINAL,
    Bar,
    DuplicateClientOrderId,
    OrderNotFound,
    OrderRejected,
    OrderRequest,
    OrderType,
    RateLimited,
    SymbolRules,
    VenueFill,
    VenueNetworkError,
    VenueOrder,
    VenueStatus,
)
from .ratelimit import TokenBucket


class VenueOrderRow(Base):
    __tablename__ = "paper_venue_orders"
    venue_order_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account: Mapped[str] = mapped_column(String(64), index=True)
    client_order_id: Mapped[str] = mapped_column(String(36))
    symbol: Mapped[str] = mapped_column(String(20))
    side: Mapped[str] = mapped_column(String(4))
    type: Mapped[str] = mapped_column(String(16))
    quantity: Mapped[float] = mapped_column(Float)
    limit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(20))
    filled_qty: Mapped[float] = mapped_column(Float, default=0.0)
    cum_quote: Mapped[float] = mapped_column(Float, default=0.0)
    locked_asset: Mapped[str] = mapped_column(String(10))
    locked_amount: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VenueFillRow(Base):
    __tablename__ = "paper_venue_fills"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account: Mapped[str] = mapped_column(String(64), index=True)
    fill_id: Mapped[str] = mapped_column(String(64), unique=True)
    venue_order_id: Mapped[int] = mapped_column(Integer)
    client_order_id: Mapped[str] = mapped_column(String(36))
    symbol: Mapped[str] = mapped_column(String(20))
    side: Mapped[str] = mapped_column(String(4))
    qty: Mapped[float] = mapped_column(Float)
    price: Mapped[float] = mapped_column(Float)
    fee: Mapped[float] = mapped_column(Float)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VenueBalanceRow(Base):
    __tablename__ = "paper_venue_balances"
    account: Mapped[str] = mapped_column(String(64), primary_key=True)
    asset: Mapped[str] = mapped_column(String(10), primary_key=True)
    free: Mapped[float] = mapped_column(Float, default=0.0)
    locked: Mapped[float] = mapped_column(Float, default=0.0)


class VenueCursorRow(Base):
    __tablename__ = "paper_venue_cursor"
    account: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(20), primary_key=True)
    last_bar_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))   # matched up to (bar close time)
    last_close: Mapped[float] = mapped_column(Float)


@dataclass
class FaultPlan:
    """Fault injection for acceptance tests (connectivity loss, lost responses, throttling). Off by default."""
    fail_before_accept: int = 0      # next N place_order calls raise a network error without reaching the venue
    fail_after_accept: int = 0       # next N place_order calls are accepted but the response is lost
    rate_limit: int = 0              # next N place_order calls are throttled
    fail_cancel: int = 0             # next N cancel_order calls raise a network error (not applied)
    unavailable: bool = False        # every call fails (venue down)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class PaperVenue:
    simulated = True

    def __init__(self, sf: sessionmaker[Session], rules: dict[str, SymbolRules], *, account: str = "paper-default",
                 fee_bps: float = 10.0, half_spread_bps: float = 2.0, slippage_bps: float = 3.0,
                 max_participation: float = 0.01, buy_lock_buffer: float = 0.01, orders_per_second: float = 10.0,
                 market_fill_grace_seconds: float = 300.0,
                 clock=None, faults: FaultPlan | None = None):
        self.sf, self._rules, self.account = sf, rules, account
        self.fee_rate = fee_bps / 1e4
        self.impact = (half_spread_bps + slippage_bps) / 1e4
        self.max_participation, self.buy_lock_buffer = max_participation, buy_lock_buffer
        self.grace = market_fill_grace_seconds
        self.faults = faults or FaultPlan()
        self.limiter = TokenBucket(orders_per_second, clock=clock) if clock else TokenBucket(orders_per_second)

    # ---- account setup ---------------------------------------------------------------------------------------
    def fund(self, asset: str, amount: float) -> None:
        """Initial paper funding (only when the account has no balance yet; idempotent)."""
        with self.sf.begin() as s:
            if s.get(VenueBalanceRow, (self.account, asset)) is None:
                s.add(VenueBalanceRow(account=self.account, asset=asset, free=amount, locked=0.0))

    def rules(self) -> dict[str, SymbolRules]:
        return dict(self._rules)

    # ---- helpers ---------------------------------------------------------------------------------------------
    def _check_up(self) -> None:
        if self.faults.unavailable:
            raise VenueNetworkError("venue unreachable (simulated outage)")

    def _bal(self, s: Session, asset: str) -> VenueBalanceRow:
        row = s.get(VenueBalanceRow, (self.account, asset))
        if row is None:
            row = VenueBalanceRow(account=self.account, asset=asset, free=0.0, locked=0.0)
            s.add(row)
        return row

    def _order_row(self, s: Session, client_order_id: str) -> VenueOrderRow | None:
        return s.scalar(select(VenueOrderRow).where(VenueOrderRow.account == self.account,
                                                    VenueOrderRow.client_order_id == client_order_id))

    @staticmethod
    def _model(r: VenueOrderRow) -> VenueOrder:
        return VenueOrder(venue_order_id=r.venue_order_id, client_order_id=r.client_order_id, symbol=r.symbol,
                          side=r.side, type=OrderType(r.type), quantity=r.quantity, limit_price=r.limit_price,
                          stop_price=r.stop_price, status=VenueStatus(r.status), filled_qty=r.filled_qty,
                          cum_quote=r.cum_quote, created_at=_aware(r.created_at), updated_at=_aware(r.updated_at))

    def last_price(self, symbol: str) -> float | None:
        with self.sf() as s:
            c = s.get(VenueCursorRow, (self.account, symbol))
            return c.last_close if c else None

    def mark_price(self, symbol: str, close_time: datetime, close: float) -> None:
        """Reference price before the first matched bar (e.g. right after enrolment); nothing before `close_time`
        will ever be matched."""
        with self.sf.begin() as s:
            c = s.get(VenueCursorRow, (self.account, symbol))
            if c is None:
                s.add(VenueCursorRow(account=self.account, symbol=symbol, last_bar_ts=close_time, last_close=close))

    # ---- API -------------------------------------------------------------------------------------------------
    def place_order(self, req: OrderRequest, now: datetime) -> VenueOrder:
        self._check_up()
        f = self.faults
        if f.fail_before_accept > 0:
            f.fail_before_accept -= 1
            raise VenueNetworkError("connection reset before the request reached the venue (simulated)")
        if f.rate_limit > 0:
            f.rate_limit -= 1
            raise RateLimited(1.0)
        wait = self.limiter.try_acquire()
        if wait > 0:
            raise RateLimited(wait)
        rules = self._rules.get(req.symbol)
        with self.sf.begin() as s:
            existing = self._order_row(s, req.client_order_id)
            if existing is not None:
                raise DuplicateClientOrderId(self._model(existing))
            if rules is None:
                raise OrderRejected(f"unknown symbol {req.symbol}")
            if not rules.qty_ok(req.quantity):
                raise OrderRejected(f"LOT_SIZE: qty {req.quantity} not a multiple of {rules.step_size} "
                                    f"or below {rules.min_qty}")
            for p in (req.limit_price, req.stop_price):
                if p is not None and not rules.price_ok(p):
                    raise OrderRejected(f"PRICE_FILTER: {p} not a multiple of tick {rules.tick_size}")
            if req.type is OrderType.LIMIT and req.limit_price is None:
                raise OrderRejected("LIMIT order needs a limit price")
            if req.type is OrderType.STOP_MARKET and (req.stop_price is None or req.side != "sell"):
                raise OrderRejected("STOP_MARKET is supported as a protective sell with a stop price")
            cur = s.get(VenueCursorRow, (self.account, req.symbol))
            ref = req.limit_price or req.stop_price or (cur.last_close if cur else None)
            if ref is None:
                raise OrderRejected("no reference price yet for this symbol")
            if req.quantity * ref < rules.min_notional:
                raise OrderRejected(f"NOTIONAL: {req.quantity * ref:.2f} below {rules.min_notional}")
            if req.side == "buy":
                asset, amount = rules.quote_asset, req.quantity * ref * (1 + self.buy_lock_buffer + self.fee_rate)
            else:
                asset, amount = rules.base_asset, req.quantity
            bal = self._bal(s, asset)
            if bal.free + 1e-12 < amount:
                raise OrderRejected(f"insufficient balance: {asset} free {bal.free:.8f} < {amount:.8f}")
            bal.free -= amount
            bal.locked += amount
            row = VenueOrderRow(account=self.account, client_order_id=req.client_order_id, symbol=req.symbol,
                                side=req.side, type=req.type.value, quantity=req.quantity,
                                limit_price=req.limit_price, stop_price=req.stop_price,
                                status=VenueStatus.NEW.value, filled_qty=0.0, cum_quote=0.0, locked_asset=asset,
                                locked_amount=amount, created_at=now, updated_at=now)
            s.add(row)
            s.flush()
            out = self._model(row)
        if f.fail_after_accept > 0:
            f.fail_after_accept -= 1
            raise VenueNetworkError("response lost after the venue accepted the order (simulated)")
        return out

    def cancel_order(self, client_order_id: str, now: datetime) -> VenueOrder:
        self._check_up()
        if self.faults.fail_cancel > 0:
            self.faults.fail_cancel -= 1
            raise VenueNetworkError("cancel request timed out (simulated; not applied)")
        with self.sf.begin() as s:
            row = self._order_row(s, client_order_id)
            if row is None:
                raise OrderNotFound(client_order_id)
            if VenueStatus(row.status) not in TERMINAL:
                self._release(s, row)
                row.status, row.updated_at = VenueStatus.CANCELED.value, now
            return self._model(row)

    def get_order(self, client_order_id: str) -> VenueOrder:
        self._check_up()
        with self.sf() as s:
            row = self._order_row(s, client_order_id)
            if row is None:
                raise OrderNotFound(client_order_id)
            return self._model(row)

    def open_orders(self) -> list[VenueOrder]:
        self._check_up()
        with self.sf() as s:
            rows = s.scalars(select(VenueOrderRow).where(
                VenueOrderRow.account == self.account,
                VenueOrderRow.status.in_([VenueStatus.NEW.value, VenueStatus.PARTIALLY_FILLED.value])))
            return [self._model(r) for r in rows]

    def fills_since(self, seq: int) -> list[VenueFill]:
        self._check_up()
        with self.sf() as s:
            rows = s.scalars(select(VenueFillRow).where(VenueFillRow.account == self.account, VenueFillRow.seq > seq)
                             .order_by(VenueFillRow.seq))
            return [VenueFill(fill_id=r.fill_id, seq=r.seq, venue_order_id=r.venue_order_id,
                              client_order_id=r.client_order_id, symbol=r.symbol, side=r.side, qty=r.qty,
                              price=r.price, fee=r.fee, ts=_aware(r.ts)) for r in rows]

    def balances(self) -> dict[str, tuple[float, float]]:
        self._check_up()
        with self.sf() as s:
            return {r.asset: (r.free, r.locked)
                    for r in s.scalars(select(VenueBalanceRow).where(VenueBalanceRow.account == self.account))}

    # ---- matching --------------------------------------------------------------------------------------------
    def _release(self, s: Session, row: VenueOrderRow) -> None:
        bal = self._bal(s, row.locked_asset)
        bal.locked -= row.locked_amount
        bal.free += row.locked_amount
        row.locked_amount = 0.0

    def process_bar(self, bar: Bar) -> list[VenueFill]:
        """Match open orders of `bar.symbol` against one CLOSED bar. Bars at or before the cursor are ignored, so a
        bar is never matched twice (also across timeframes and restarts)."""
        ts = _aware(bar.ts)
        rules = self._rules[bar.symbol]
        new: list[VenueFillRow] = []
        with self.sf.begin() as s:
            cur = s.get(VenueCursorRow, (self.account, bar.symbol))
            if cur is not None and ts < _aware(cur.last_bar_ts):
                return []   # this time span was already matched (same bar again, or a finer/coarser overlap)
            budget_qty = rules.floor_qty(self.max_participation * bar.quote_volume / bar.open) if bar.open > 0 else 0.0
            orders = s.scalars(select(VenueOrderRow).where(
                VenueOrderRow.account == self.account, VenueOrderRow.symbol == bar.symbol,
                VenueOrderRow.status.in_([VenueStatus.NEW.value, VenueStatus.PARTIALLY_FILLED.value]))
                .order_by(VenueOrderRow.venue_order_id)).all()
            for o in orders:
                lag = (_aware(o.created_at) - ts).total_seconds()
                if lag > 0 and not (o.type == OrderType.MARKET.value and lag <= self.grace and o.filled_qty == 0):
                    continue   # accepted after this bar opened: fills only on later bars (except within the grace)
                px = self._fill_price(o, bar)
                if px is None:
                    continue
                remaining = o.quantity - o.filled_qty
                qty = rules.floor_qty(min(remaining, budget_qty))
                if qty < rules.min_qty:
                    continue
                if o.side == "buy":
                    cost = qty * px * (1 + self.fee_rate)
                    q_bal = self._bal(s, rules.quote_asset)
                    if cost > o.locked_amount + 1e-9:   # price moved up: top up the lock from free balance
                        extra = min(cost - o.locked_amount, max(q_bal.free, 0.0))
                        q_bal.free -= extra
                        q_bal.locked += extra
                        o.locked_amount += extra
                        if cost > o.locked_amount + 1e-9:   # still unfunded: fill only what is funded
                            qty = rules.floor_qty(o.locked_amount / (px * (1 + self.fee_rate)))
                            if qty < rules.min_qty:
                                continue
                            cost = qty * px * (1 + self.fee_rate)
                    q_bal.locked -= cost
                    o.locked_amount -= cost
                    self._bal(s, rules.base_asset).free += qty
                else:
                    b_bal = self._bal(s, rules.base_asset)
                    b_bal.locked -= qty
                    o.locked_amount -= qty
                    self._bal(s, rules.quote_asset).free += qty * px * (1 - self.fee_rate)
                budget_qty -= qty
                fee = qty * px * self.fee_rate
                o.filled_qty += qty
                o.cum_quote += qty * px
                o.updated_at = ts
                k = 1 + len(s.scalars(select(VenueFillRow.seq).where(
                    VenueFillRow.venue_order_id == o.venue_order_id)).all())
                fr = VenueFillRow(account=self.account, fill_id=f"{self.account}-{o.venue_order_id}-{k}",
                                  venue_order_id=o.venue_order_id, client_order_id=o.client_order_id,
                                  symbol=o.symbol, side=o.side, qty=qty, price=px, fee=fee, ts=ts)
                s.add(fr)
                new.append(fr)
                if o.quantity - o.filled_qty < rules.min_qty:
                    o.status = VenueStatus.FILLED.value
                    self._release(s, o)   # return any unused lock (buy buffer)
                else:
                    o.status = VenueStatus.PARTIALLY_FILLED.value
                s.flush()
            if cur is None:
                s.add(VenueCursorRow(account=self.account, symbol=bar.symbol, last_bar_ts=_aware(bar.close_time),
                                     last_close=bar.close))
            else:
                cur.last_bar_ts, cur.last_close = _aware(bar.close_time), bar.close
        return [VenueFill(fill_id=r.fill_id, seq=r.seq, venue_order_id=r.venue_order_id,
                          client_order_id=r.client_order_id, symbol=r.symbol, side=r.side, qty=r.qty, price=r.price,
                          fee=r.fee, ts=ts) for r in new]

    def _fill_price(self, o: VenueOrderRow, bar: Bar) -> float | None:
        t = OrderType(o.type)
        if t is OrderType.MARKET:
            return bar.open * (1 + self.impact) if o.side == "buy" else bar.open * (1 - self.impact)
        if t is OrderType.LIMIT:
            if o.side == "buy":
                return min(bar.open, o.limit_price) if bar.low <= o.limit_price else None
            return max(bar.open, o.limit_price) if bar.high >= o.limit_price else None
        if t is OrderType.STOP_MARKET:
            if o.filled_qty > 0 or bar.low <= o.stop_price:   # triggered (a partially filled stop stays triggered)
                ref = min(bar.open, o.stop_price) if o.filled_qty == 0 else bar.open
                return ref * (1 - self.impact)
            return None
        return None
