"""SIMULATED exchange ("paper venue"). No real orders, no credentials, no network.

The venue keeps its own persistent book (orders, fills, balances) in tables separate from the execution service's
records, so reconciliation compares two independent ledgers exactly as it would against a real exchange.

Matching is driven by CLOSED real market bars (`process_bar`) and is strictly CAUSAL:
- an order can only fill on a bar that OPENED AT OR AFTER the order's acceptance time. There is no grace period: an
  order accepted one second after a bar opened waits for the next bar. A simulated fill is therefore never earlier
  than the order's acceptance (asserted in code and covered by tests);
- MARKET: fills at that bar's open * (1 +/- (half_spread + slippage));
- LIMIT: buy fills if low <= limit at min(open, limit); sell fills if high >= limit at max(open, limit);
- STOP_MARKET (sell): triggers if low <= stop, fills at min(open, stop) * (1 - impact) (gaps fill below the stop);
- quantity per bar is capped at `max_participation` of the bar's quote volume -> PARTIAL fills that continue on
  later bars until filled or cancelled; fees are charged in the quote asset at `fee_bps`;
- ATTACHED STOPS: a buy may carry `attached_stop_price`. On every entry fill the venue itself adds the filled
  quantity to a child protective STOP_MARKET (client id derived from the parent), accepted at the fill time and
  checked against the rest of that same bar (pessimistic). A position is protected from the moment it exists, also
  across catch-up bars and process crashes.
- OCO EXITS (integration review of PR #8): a sell exit may be linked to an open protective stop (`oco_with`). The
  exit takes no lock of its own: it shares the units locked by the stop. The stop keeps protecting the position
  until the exit is CONFIRMED FILLED: each exit fill (at the bar open, pass 1) reduces the stop by exactly the filled
  quantity; each stop fill (pass 2) reduces the linked exits so their open quantity never exceeds the stop's. Whichever
  fills first consumes the units; together they can never sell more than the protected quantity. A rejected,
  cancelled or unfilled exit leaves the stop untouched. Cancelling a stop cancels its linked exits.
This differs on purpose from the research backtester's idealised assumption (fill at the open right after the
signal bar); see docs/PAPER_TRADING_GUIDE.md. Every result of this module is SIMULATED.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import DateTime, Float, Integer, String, UniqueConstraint, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base
from .locks import lock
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

OPEN = [VenueStatus.NEW.value, VenueStatus.PARTIALLY_FILLED.value]


class VenueOrderRow(Base):
    __tablename__ = "paper_venue_orders"
    __table_args__ = (UniqueConstraint("account", "client_order_id", name="uq_venue_client_order_id"),)
    venue_order_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account: Mapped[str] = mapped_column(String(64), index=True)
    client_order_id: Mapped[str] = mapped_column(String(36))
    parent_client_order_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    symbol: Mapped[str] = mapped_column(String(20))
    side: Mapped[str] = mapped_column(String(4))
    type: Mapped[str] = mapped_column(String(16))
    quantity: Mapped[float] = mapped_column(Float)
    limit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    attached_stop_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(20))
    filled_qty: Mapped[float] = mapped_column(Float, default=0.0)
    cum_quote: Mapped[float] = mapped_column(Float, default=0.0)
    locked_asset: Mapped[str] = mapped_column(String(10))
    locked_amount: Mapped[float] = mapped_column(Float, default=0.0)
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)   # stops
    oco_with: Mapped[str | None] = mapped_column(String(36), nullable=True)    # exit linked to this stop
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))   # acceptance time
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VenueFillRow(Base):
    __tablename__ = "paper_venue_fills"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account: Mapped[str] = mapped_column(String(64), index=True)
    fill_id: Mapped[str] = mapped_column(String(96), unique=True)   # deterministic: order x bar -> never doubled
    venue_order_id: Mapped[int] = mapped_column(Integer)
    client_order_id: Mapped[str] = mapped_column(String(36))
    symbol: Mapped[str] = mapped_column(String(20))
    side: Mapped[str] = mapped_column(String(4))
    qty: Mapped[float] = mapped_column(Float)
    price: Mapped[float] = mapped_column(Float)
    fee: Mapped[float] = mapped_column(Float)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))        # simulated fill time (bar open)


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
    fail_cancel: int = 0             # next N cancel/amend calls raise a network error (not applied)
    reject_sells: int = 0            # next N sell orders are rejected by the venue
    unavailable: bool = False        # every call fails (venue down)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def child_stop_id(parent: str) -> str:
    return "aiqs-" + hashlib.sha256(parent.encode()).hexdigest()[:31]


class PaperVenue:
    simulated = True

    def __init__(self, sf: sessionmaker[Session], rules: dict[str, SymbolRules], *, account: str = "paper-default",
                 fee_bps: float = 10.0, half_spread_bps: float = 2.0, slippage_bps: float = 3.0,
                 max_participation: float = 0.01, buy_lock_buffer: float = 0.01, orders_per_second: float = 10.0,
                 clock=None, faults: FaultPlan | None = None):
        self.sf, self._rules, self.account = sf, rules, account
        self.fee_rate = fee_bps / 1e4
        self.impact = (half_spread_bps + slippage_bps) / 1e4
        self.max_participation, self.buy_lock_buffer = max_participation, buy_lock_buffer
        self.faults = faults or FaultPlan()
        self.limiter = TokenBucket(orders_per_second, clock=clock) if clock else TokenBucket(orders_per_second)
        self.lock_name = f"venue:{account}"

    # ---- account setup ---------------------------------------------------------------------------------------
    def fund(self, asset: str, amount: float) -> None:
        """Initial paper funding (only when the account has no balance yet; idempotent)."""
        with self.sf.begin() as s:
            lock(s, self.lock_name)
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
            s.flush()
        return row

    def _order_row(self, s: Session, client_order_id: str) -> VenueOrderRow | None:
        return s.scalar(select(VenueOrderRow).where(VenueOrderRow.account == self.account,
                                                    VenueOrderRow.client_order_id == client_order_id))

    @staticmethod
    def _model(r: VenueOrderRow) -> VenueOrder:
        return VenueOrder(venue_order_id=r.venue_order_id, client_order_id=r.client_order_id, symbol=r.symbol,
                          side=r.side, type=OrderType(r.type), quantity=r.quantity, limit_price=r.limit_price,
                          stop_price=r.stop_price, status=VenueStatus(r.status), filled_qty=r.filled_qty,
                          cum_quote=r.cum_quote, created_at=_aware(r.created_at), updated_at=_aware(r.updated_at),
                          parent_client_order_id=r.parent_client_order_id, oco_with=r.oco_with)

    @staticmethod
    def _fill(r: VenueFillRow) -> VenueFill:
        return VenueFill(fill_id=r.fill_id, seq=r.seq, venue_order_id=r.venue_order_id,
                         client_order_id=r.client_order_id, symbol=r.symbol, side=r.side, qty=r.qty,
                         price=r.price, fee=r.fee, ts=_aware(r.ts))

    def last_price(self, symbol: str) -> float | None:
        with self.sf() as s:
            c = s.get(VenueCursorRow, (self.account, symbol))
            return c.last_close if c else None

    def mark_price(self, symbol: str, close_time: datetime, close: float) -> None:
        """Reference price before the first matched bar (e.g. right after enrolment); nothing before `close_time`
        will ever be matched."""
        with self.sf.begin() as s:
            lock(s, self.lock_name)
            if s.get(VenueCursorRow, (self.account, symbol)) is None:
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
        if req.side == "sell" and f.reject_sells > 0:
            f.reject_sells -= 1
            raise OrderRejected("rejected by venue (simulated)")
        rules = self._rules.get(req.symbol)
        with self.sf.begin() as s:
            lock(s, self.lock_name)
            existing = self._order_row(s, req.client_order_id)
            if existing is not None:
                raise DuplicateClientOrderId(self._model(existing))
            if rules is None:
                raise OrderRejected(f"unknown symbol {req.symbol}")
            if not rules.qty_ok(req.quantity):
                raise OrderRejected(f"LOT_SIZE: qty {req.quantity} not a multiple of {rules.step_size} "
                                    f"or below {rules.min_qty}")
            for p in (req.limit_price, req.stop_price, req.attached_stop_price):
                if p is not None and not rules.price_ok(p):
                    raise OrderRejected(f"PRICE_FILTER: {p} not a multiple of tick {rules.tick_size}")
            if req.type is OrderType.LIMIT and req.limit_price is None:
                raise OrderRejected("LIMIT order needs a limit price")
            if req.type is OrderType.STOP_MARKET and (req.stop_price is None or req.side != "sell"):
                raise OrderRejected("STOP_MARKET is supported as a protective sell with a stop price")
            if req.attached_stop_price is not None and req.side != "buy":
                raise OrderRejected("attached stops are only supported on buy entries")
            cur = s.get(VenueCursorRow, (self.account, req.symbol))
            ref = req.limit_price or req.stop_price or (cur.last_close if cur else None)
            if ref is None:
                raise OrderRejected("no reference price yet for this symbol")
            if req.attached_stop_price is not None and req.attached_stop_price >= ref:
                raise OrderRejected("attached stop must be below the reference price")
            if req.quantity * ref < rules.min_notional:
                raise OrderRejected(f"NOTIONAL: {req.quantity * ref:.2f} below {rules.min_notional}")
            if req.oco_with is not None:
                stop = self._order_row(s, req.oco_with)
                if req.side != "sell" or req.type is OrderType.STOP_MARKET:
                    raise OrderRejected("OCO link is only supported for sell exits")
                if stop is None or stop.status not in OPEN or stop.type != OrderType.STOP_MARKET.value or \
                        stop.symbol != req.symbol:
                    raise OrderRejected("OCO link needs an open protective stop of the same symbol")
                linked = sum(o.quantity - o.filled_qty for o in self._oco_exits(s, stop.client_order_id))
                if req.quantity > stop.quantity - stop.filled_qty - linked + 1e-12:
                    raise OrderRejected("OCO exit exceeds the open quantity of its protective stop")
                asset, amount = rules.base_asset, 0.0      # shares the stop's lock: no units are locked twice
            elif req.side == "buy":
                asset, amount = rules.quote_asset, req.quantity * ref * (1 + self.buy_lock_buffer + self.fee_rate)
            else:
                asset, amount = rules.base_asset, req.quantity
            bal = self._bal(s, asset)
            if bal.free + 1e-9 < amount:   # tolerance: float noise of summed partial fills
                raise OrderRejected(f"insufficient balance: {asset} free {bal.free:.8f} < {amount:.8f}")
            bal.free -= amount
            bal.locked += amount
            row = VenueOrderRow(account=self.account, client_order_id=req.client_order_id, symbol=req.symbol,
                                side=req.side, type=req.type.value, quantity=req.quantity,
                                limit_price=req.limit_price, stop_price=req.stop_price,
                                attached_stop_price=req.attached_stop_price, oco_with=req.oco_with,
                                status=VenueStatus.NEW.value,
                                filled_qty=0.0, cum_quote=0.0, locked_asset=asset, locked_amount=amount,
                                created_at=now, updated_at=now)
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
            lock(s, self.lock_name)
            row = self._order_row(s, client_order_id)
            if row is None:
                raise OrderNotFound(client_order_id)
            if VenueStatus(row.status) not in TERMINAL:
                if row.type == OrderType.STOP_MARKET.value:   # its OCO exits lose their units: cancel them first
                    for x in self._oco_exits(s, row.client_order_id):
                        x.status, x.updated_at = VenueStatus.CANCELED.value, now
                self._release(s, row)
                row.status, row.updated_at = VenueStatus.CANCELED.value, now
            return self._model(row)

    def void_client_order_id(self, client_order_id: str, symbol: str, side: str, type_: OrderType,
                             now: datetime) -> VenueOrder:
        """Burn a client order id that was never accepted: a later (late, in-flight) placement with this id is refused
        as a duplicate. Returns the existing order if the id was already accepted (then nothing is voided).
        A capability of the SIMULATED venue; a real adapter needs an equivalent guarantee before re-deciding."""
        self._check_up()
        with self.sf.begin() as s:
            lock(s, self.lock_name)
            row = self._order_row(s, client_order_id)
            if row is None:
                row = VenueOrderRow(account=self.account, client_order_id=client_order_id, symbol=symbol, side=side,
                                    type=type_.value, quantity=0.0, status=VenueStatus.CANCELED.value,
                                    filled_qty=0.0, cum_quote=0.0, locked_asset="", locked_amount=0.0,
                                    created_at=now, updated_at=now)
                s.add(row)
                s.flush()
            return self._model(row)

    def amend_quantity(self, client_order_id: str, new_qty: float, now: datetime) -> VenueOrder:
        """Reduce an open SELL order's total quantity in place. The order keeps working (no unprotected gap);
        reducing to the already filled quantity closes it."""
        self._check_up()
        if self.faults.fail_cancel > 0:
            self.faults.fail_cancel -= 1
            raise VenueNetworkError("amend request timed out (simulated; not applied)")
        with self.sf.begin() as s:
            lock(s, self.lock_name)
            row = self._order_row(s, client_order_id)
            if row is None:
                raise OrderNotFound(client_order_id)
            if VenueStatus(row.status) in TERMINAL:
                raise OrderRejected("order is not open")
            if row.side != "sell" or new_qty > row.quantity + 1e-12 or new_qty < row.filled_qty - 1e-12:
                raise OrderRejected("amend may only reduce the open quantity of a sell order")
            rules = self._rules[row.symbol]
            if row.type == OrderType.STOP_MARKET.value:
                linked = sum(o.quantity - o.filled_qty for o in self._oco_exits(s, row.client_order_id))
                if new_qty - row.filled_qty < linked - 1e-12:
                    raise OrderRejected("amend would leave linked OCO exits without protected units")
            if new_qty > row.filled_qty + 1e-12 and abs(rules.floor_qty(new_qty) - new_qty) > 1e-12:
                raise OrderRejected(f"LOT_SIZE: amended qty {new_qty} not a multiple of {rules.step_size}")
            release = row.quantity - new_qty
            bal = self._bal(s, row.locked_asset)
            bal.locked -= release
            bal.free += release
            row.locked_amount -= release
            row.quantity, row.updated_at = new_qty, now
            if row.quantity - row.filled_qty <= 1e-12:
                row.status = VenueStatus.CANCELED.value if row.filled_qty == 0 else VenueStatus.FILLED.value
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
            return [self._model(r) for r in s.scalars(select(VenueOrderRow).where(
                VenueOrderRow.account == self.account, VenueOrderRow.status.in_(OPEN)))]

    def orders_since(self, venue_order_id: int) -> list[VenueOrder]:
        self._check_up()
        with self.sf() as s:
            return [self._model(r) for r in s.scalars(select(VenueOrderRow).where(
                VenueOrderRow.account == self.account, VenueOrderRow.venue_order_id > venue_order_id)
                .order_by(VenueOrderRow.venue_order_id))]

    def fills_since(self, seq: int) -> list[VenueFill]:
        self._check_up()
        with self.sf() as s:
            return [self._fill(r) for r in s.scalars(select(VenueFillRow).where(
                VenueFillRow.account == self.account, VenueFillRow.seq > seq).order_by(VenueFillRow.seq))]

    def balances(self) -> dict[str, tuple[float, float]]:
        self._check_up()
        with self.sf() as s:
            return {r.asset: (r.free, r.locked)
                    for r in s.scalars(select(VenueBalanceRow).where(VenueBalanceRow.account == self.account))}

    def snapshot(self) -> dict:
        """Consistent view for reconciliation, read under the venue lock (no matching can interleave)."""
        self._check_up()
        with self.sf.begin() as s:
            lock(s, self.lock_name)
            bals = {r.asset: (r.free, r.locked)
                    for r in s.scalars(select(VenueBalanceRow).where(VenueBalanceRow.account == self.account))}
            open_ = [self._model(r) for r in s.scalars(select(VenueOrderRow).where(
                VenueOrderRow.account == self.account, VenueOrderRow.status.in_(OPEN)))]
            seq = s.scalar(select(func.max(VenueFillRow.seq)).where(VenueFillRow.account == self.account)) or 0
            oid = s.scalar(select(func.max(VenueOrderRow.venue_order_id)).where(
                VenueOrderRow.account == self.account)) or 0
        return {"balances": bals, "open_orders": open_, "last_fill_seq": seq, "last_venue_order_id": oid}

    # ---- matching --------------------------------------------------------------------------------------------
    def _oco_exits(self, s: Session, stop_cid: str) -> list[VenueOrderRow]:
        return list(s.scalars(select(VenueOrderRow).where(
            VenueOrderRow.account == self.account, VenueOrderRow.oco_with == stop_cid,
            VenueOrderRow.status.in_(OPEN)).order_by(VenueOrderRow.venue_order_id)))

    def _close_if_done(self, s: Session, o: VenueOrderRow, rules: SymbolRules, ts: datetime) -> None:
        if o.quantity - o.filled_qty < rules.min_qty and o.status in OPEN:
            o.status = VenueStatus.FILLED.value if o.filled_qty > 0 else VenueStatus.CANCELED.value
            o.updated_at = ts
            if o.locked_amount:
                self._release(s, o)

    def _release(self, s: Session, row: VenueOrderRow) -> None:
        bal = self._bal(s, row.locked_asset)
        bal.locked -= row.locked_amount
        bal.free += row.locked_amount
        row.locked_amount = 0.0

    def _attach_stop(self, s: Session, parent: VenueOrderRow, qty: float, ts: datetime) -> None:
        rules = self._rules[parent.symbol]
        cid = child_stop_id(parent.client_order_id)
        child = self._order_row(s, cid)
        while child is not None and child.status not in OPEN:   # previous child closed: chain a fresh one
            cid = child_stop_id(cid)
            child = self._order_row(s, cid)
        bal = self._bal(s, rules.base_asset)
        bal.free -= qty
        bal.locked += qty
        if child is None:
            s.add(VenueOrderRow(account=self.account, client_order_id=cid,
                                parent_client_order_id=parent.client_order_id, symbol=parent.symbol, side="sell",
                                type=OrderType.STOP_MARKET.value, quantity=qty, stop_price=parent.attached_stop_price,
                                status=VenueStatus.NEW.value, filled_qty=0.0, cum_quote=0.0,
                                locked_asset=rules.base_asset, locked_amount=qty, created_at=ts, updated_at=ts))
        else:
            child.quantity += qty
            child.locked_amount += qty
            child.updated_at = ts
        s.flush()

    def process_bar(self, bar: Bar) -> list[VenueFill]:
        """Match open orders of `bar.symbol` against one CLOSED bar. Bars before the cursor are ignored, so a bar is
        never matched twice (also across timeframes, restarts and concurrent workers: the venue lock serialises
        matching and fill ids are unique per order and bar)."""
        ts = _aware(bar.ts)
        rules = self._rules[bar.symbol]
        new: list[VenueFillRow] = []
        with self.sf.begin() as s:
            lock(s, self.lock_name)
            cur = s.get(VenueCursorRow, (self.account, bar.symbol))
            if cur is not None and ts < _aware(cur.last_bar_ts):
                return []   # this time span was already matched (same bar again, or a finer/coarser overlap)
            budget = {"qty": rules.floor_qty(self.max_participation * bar.quote_volume / bar.open) if bar.open > 0
                      else 0.0}

            def open_of(types: list[str]) -> list[VenueOrderRow]:
                return list(s.scalars(select(VenueOrderRow).where(
                    VenueOrderRow.account == self.account, VenueOrderRow.symbol == bar.symbol,
                    VenueOrderRow.type.in_(types), VenueOrderRow.status.in_(OPEN))
                    .order_by(VenueOrderRow.venue_order_id)))
            # pass 1: entries/exits at the open; pass 2: protective stops (incl. stops attached in pass 1)
            for o in open_of([OrderType.MARKET.value, OrderType.LIMIT.value]):
                self._match(s, o, bar, ts, rules, budget, new)
            for o in open_of([OrderType.STOP_MARKET.value]):
                self._match(s, o, bar, ts, rules, budget, new)
            if cur is None:
                s.add(VenueCursorRow(account=self.account, symbol=bar.symbol, last_bar_ts=_aware(bar.close_time),
                                     last_close=bar.close))
            else:
                cur.last_bar_ts, cur.last_close = _aware(bar.close_time), bar.close
        return [self._fill(r) for r in new]

    def _match(self, s: Session, o: VenueOrderRow, bar: Bar, ts: datetime, rules: SymbolRules, budget: dict,
               new: list[VenueFillRow]) -> None:
        if _aware(o.created_at) > ts:
            return   # strict causality: accepted after this bar opened -> only later bars
        px = self._fill_price(o, bar)
        if px is None:
            return
        stop = self._order_row(s, o.oco_with) if o.oco_with else None
        avail = o.quantity - o.filled_qty
        if o.oco_with:
            if stop is None or stop.status not in OPEN:
                o.status, o.updated_at = VenueStatus.CANCELED.value, ts      # its units are gone
                return
            avail = min(avail, stop.quantity - stop.filled_qty)
        qty = rules.floor_qty(min(avail, budget["qty"]))
        if qty < rules.min_qty:
            return
        if o.side == "buy":
            q_bal = self._bal(s, rules.quote_asset)
            cost = qty * px * (1 + self.fee_rate)
            if cost > o.locked_amount + 1e-9:   # price moved up: top up the lock from free balance
                extra = min(cost - o.locked_amount, max(q_bal.free, 0.0))
                q_bal.free -= extra
                q_bal.locked += extra
                o.locked_amount += extra
                if cost > o.locked_amount + 1e-9:   # still unfunded: fill only what is funded
                    qty = rules.floor_qty(o.locked_amount / (px * (1 + self.fee_rate)))
                    if qty < rules.min_qty:
                        return
                    cost = qty * px * (1 + self.fee_rate)
            q_bal.locked -= cost
            o.locked_amount -= cost
            self._bal(s, rules.base_asset).free += qty
        else:
            b_bal = self._bal(s, rules.base_asset)
            b_bal.locked -= qty
            if stop is not None:          # OCO: the units come out of the stop's lock; the stop shrinks by exactly qty
                stop.locked_amount -= qty
                stop.quantity -= qty
                stop.updated_at = ts
            else:
                o.locked_amount -= qty
            self._bal(s, rules.quote_asset).free += qty * px * (1 - self.fee_rate)
        if ts < _aware(o.created_at):
            raise AssertionError("causality violated: fill before acceptance")
        budget["qty"] -= qty
        o.filled_qty += qty
        o.cum_quote += qty * px
        o.updated_at = ts
        fr = VenueFillRow(account=self.account, fill_id=f"{self.account}-{o.venue_order_id}-{int(ts.timestamp())}",
                          venue_order_id=o.venue_order_id, client_order_id=o.client_order_id, symbol=o.symbol,
                          side=o.side, qty=qty, price=px, fee=qty * px * self.fee_rate, ts=ts)
        s.add(fr)
        new.append(fr)
        if o.quantity - o.filled_qty < rules.min_qty:
            o.status = VenueStatus.FILLED.value
            self._release(s, o)   # return any unused lock (buy buffer)
        else:
            o.status = VenueStatus.PARTIALLY_FILLED.value
        s.flush()
        if stop is not None:
            self._close_if_done(s, stop, rules, ts)
        if o.type == OrderType.STOP_MARKET.value:       # units sold by the stop are no longer there for its exits
            room = max(o.quantity - o.filled_qty, 0.0) if o.status in OPEN else 0.0
            for x in self._oco_exits(s, o.client_order_id):
                open_x = x.quantity - x.filled_qty
                if open_x > room + 1e-12:
                    x.quantity = x.filled_qty + rules.floor_qty(room)
                    x.updated_at = ts
                    self._close_if_done(s, x, rules, ts)
                room -= max(x.quantity - x.filled_qty, 0.0)
        if o.side == "buy" and o.attached_stop_price is not None:
            self._attach_stop(s, o, qty, ts)

    def _fill_price(self, o: VenueOrderRow, bar: Bar) -> float | None:
        t = OrderType(o.type)
        if t is OrderType.MARKET:
            return bar.open * (1 + self.impact) if o.side == "buy" else bar.open * (1 - self.impact)
        if t is OrderType.LIMIT:
            if o.side == "buy":
                return min(bar.open, o.limit_price) if bar.low <= o.limit_price else None
            return max(bar.open, o.limit_price) if bar.high >= o.limit_price else None
        if t is OrderType.STOP_MARKET:
            if o.triggered_at is not None:      # triggered earlier, not (fully) filled yet: market at this open
                return bar.open * (1 - self.impact)
            if bar.low <= o.stop_price:
                o.triggered_at = bar.ts         # persists even if the volume budget allows no fill on this bar
                return min(bar.open, o.stop_price) * (1 - self.impact)
            return None
        return None
