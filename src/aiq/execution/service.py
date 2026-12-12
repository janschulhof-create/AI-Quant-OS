"""Execution Service: the only component that talks to a venue.

Guarantees
- Every order passes the deterministic RiskEngine first; a rejected intent is recorded and never sent.
- Idempotency: client order ids are deterministic per decision; a known id is never sent twice, and a duplicate
  answer from the venue is adopted instead of creating a second order.
- Write-ahead: the order row (PENDING_SUBMIT) is committed before the venue call, so a crash can't lose an order.
- Bounded retries with backoff for network errors and throttling; after an ambiguous network error the venue is
  queried by client id before any retry (the request may have been accepted and only the response lost).
- Precision: quantity floored to the step size, prices rounded to the tick, min-qty / min-notional pre-checks.
- Fills are copied idempotently (by fill id); partial fills update the order until it is filled or cancelled.
- Reconciliation compares local orders, fills and positions with the venue's own records; any mismatch is an
  incident and engages the kill switch (HALT_NEW_ORDERS) until the owner releases it.
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Float, Integer, String, Text, event, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..portfolio.tracker import ExecFillRow, PortfolioTracker
from ..registry.db import Base, _clean, utcnow
from ..risk.engine import MarketState, Mode, OrderIntent, PortfolioState, RiskEngine
from .models import (
    TERMINAL,
    DuplicateClientOrderId,
    ExchangeAdapter,
    OrderNotFound,
    OrderRejected,
    OrderRequest,
    OrderType,
    RateLimited,
    VenueError,
    VenueNetworkError,
    VenueOrder,
    VenueStatus,
)
from .ratelimit import TokenBucket

log = logging.getLogger("aiq.execution")

OPEN_LOCAL = {"PENDING_SUBMIT", "SUBMIT_UNKNOWN", "NEW", "PARTIALLY_FILLED"}


class ExecOrderRow(Base):
    __tablename__ = "exec_orders"
    client_order_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account: Mapped[str] = mapped_column(String(64), index=True)
    environment: Mapped[str] = mapped_column(String(16))
    strategy_id: Mapped[str] = mapped_column(String(64), index=True)
    strategy_version: Mapped[int] = mapped_column(Integer)
    purpose: Mapped[str] = mapped_column(String(32))          # rebalance | protective_stop | flatten | ...
    symbol: Mapped[str] = mapped_column(String(20))
    side: Mapped[str] = mapped_column(String(4))
    type: Mapped[str] = mapped_column(String(16))
    requested_qty: Mapped[float] = mapped_column(Float)
    quantity: Mapped[float] = mapped_column(Float)           # after precision rounding
    limit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    decision_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    filled_qty: Mapped[float] = mapped_column(Float, default=0.0)
    avg_price: Mapped[float] = mapped_column(Float, default=0.0)
    venue_order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    risk: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")
    decision_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExecEventRow(Base):
    """Append-only execution audit log: submissions, retries, incidents, reconciliation results."""
    __tablename__ = "exec_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account: Mapped[str] = mapped_column(String(64), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(40))
    severity: Mapped[str] = mapped_column(String(10))       # info | warning | incident
    client_order_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class ExecCursorRow(Base):
    __tablename__ = "exec_cursor"
    account: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_fill_seq: Mapped[int] = mapped_column(Integer, default=0)
    consecutive_venue_failures: Mapped[int] = mapped_column(Integer, default=0)


@event.listens_for(ExecEventRow, "before_update")
@event.listens_for(ExecEventRow, "before_delete")
def _append_only(*_):
    raise PermissionError("execution event log is append-only")


def jsonable(obj) -> dict:
    return json.loads(json.dumps(_clean(obj), default=str))


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class ExecutionService:
    def __init__(self, sf: sessionmaker[Session], venue: ExchangeAdapter, risk: RiskEngine, tracker: PortfolioTracker,
                 *, account: str, environment: str = "paper", max_submit_retries: int = 4,
                 backoff_seconds: list[float] | None = None, client_orders_per_second: float = 5.0,
                 max_consecutive_venue_failures: int = 3, pending_submit_max_age_seconds: float = 900,
                 qty_tolerance: float = 1e-8, cash_tolerance: float = 0.01,
                 sleeper: Callable[[float], None] = time.sleep, limiter: TokenBucket | None = None):
        if environment != "paper":
            raise PermissionError("only the paper environment is implemented; live execution is disabled")
        if not getattr(venue, "simulated", False):
            raise PermissionError("the paper execution service only accepts a simulated venue")
        self.sf, self.venue, self.risk, self.tracker = sf, venue, risk, tracker
        self.account, self.environment = account, environment
        self.max_retries = max_submit_retries
        self.backoff = backoff_seconds or [0.5, 1, 2, 4]
        self.sleeper = sleeper
        self.limiter = limiter or TokenBucket(client_orders_per_second, sleeper=sleeper)
        self.max_failures = max_consecutive_venue_failures
        self.pending_max_age = pending_submit_max_age_seconds
        self.qty_tol, self.cash_tol = qty_tolerance, cash_tolerance
        self.rules = venue.rules()

    # ---- audit -----------------------------------------------------------------------------------------------
    def log_event(self, now: datetime, kind: str, severity: str = "info", coid: str | None = None,
                  **detail) -> None:
        with self.sf.begin() as s:
            s.add(ExecEventRow(account=self.account, ts=now, kind=kind, severity=severity, client_order_id=coid,
                               detail=jsonable(detail)))
        if severity != "info":
            log.warning("%s %s %s %s", kind, severity, coid or "", detail)

    def events(self, kinds: list[str] | None = None) -> list[dict]:
        with self.sf() as s:
            q = select(ExecEventRow).where(ExecEventRow.account == self.account)
            if kinds:
                q = q.where(ExecEventRow.kind.in_(kinds))
            return [{"ts": str(r.ts), "kind": r.kind, "severity": r.severity, "coid": r.client_order_id,
                     **r.detail} for r in s.scalars(q.order_by(ExecEventRow.id))]

    def _cursor(self, s: Session) -> ExecCursorRow:
        c = s.get(ExecCursorRow, self.account)
        if c is None:
            c = ExecCursorRow(account=self.account, last_fill_seq=0, consecutive_venue_failures=0)
            s.add(c)
        return c

    def _venue_ok(self) -> None:
        with self.sf.begin() as s:
            self._cursor(s).consecutive_venue_failures = 0

    def _venue_failed(self, now: datetime, what: str) -> None:
        with self.sf.begin() as s:
            c = self._cursor(s)
            c.consecutive_venue_failures += 1
            n = c.consecutive_venue_failures
        if n >= self.max_failures and self.risk.kill.mode is Mode.NORMAL:
            self.risk.kill.engage(Mode.HALT_NEW_ORDERS, "execution_service",
                                  f"{n} consecutive venue failures ({what})")
            self.log_event(now, "kill_switch_engaged", "incident", reason="venue failures", failures=n)

    # ---- orders ----------------------------------------------------------------------------------------------
    def order(self, coid: str) -> ExecOrderRow | None:
        with self.sf() as s:
            return s.get(ExecOrderRow, coid)

    def orders(self, statuses: set[str] | None = None, strategy_id: str | None = None) -> list[ExecOrderRow]:
        with self.sf() as s:
            q = select(ExecOrderRow).where(ExecOrderRow.account == self.account)
            if statuses:
                q = q.where(ExecOrderRow.status.in_(list(statuses)))
            if strategy_id:
                q = q.where(ExecOrderRow.strategy_id == strategy_id)
            return list(s.scalars(q.order_by(ExecOrderRow.created_at)))

    def submit(self, intent: OrderIntent, portfolio: PortfolioState, market: MarketState, now: datetime, *,
               order_type: OrderType = OrderType.MARKET, purpose: str = "rebalance",
               decision_price: float | None = None) -> ExecOrderRow:
        existing = self.order(intent.client_order_id)
        if existing is not None:   # idempotent: same decision -> same order, never a second one
            self.log_event(now, "duplicate_submit_ignored", coid=intent.client_order_id, status=existing.status)
            return existing
        rules = self.rules.get(intent.symbol)
        qty = rules.floor_qty(intent.quantity) if rules else 0.0
        stop = rules.round_price(intent.stop_price) if rules and intent.stop_price else intent.stop_price
        limit = rules.round_price(intent.limit_price) if rules and intent.limit_price else intent.limit_price
        ref = limit or (stop if order_type is OrderType.STOP_MARKET else None) or portfolio.prices.get(intent.symbol)
        row = ExecOrderRow(client_order_id=intent.client_order_id, account=self.account, environment=self.environment,
                           strategy_id=intent.strategy_id, strategy_version=intent.strategy_version, purpose=purpose,
                           symbol=intent.symbol, side=intent.side, type=order_type.value,
                           requested_qty=intent.quantity, quantity=qty, limit_price=limit, stop_price=stop,
                           decision_price=decision_price, status="PENDING_SUBMIT", decision_ts=now,
                           created_at=now, updated_at=now)
        pre = []
        if rules is None:
            pre.append(f"unknown symbol {intent.symbol} (fail closed)")
        elif qty < rules.min_qty:
            pre.append(f"quantity {intent.quantity} rounds to {qty} < min qty {rules.min_qty}")
        elif ref is None or qty * ref < rules.min_notional:
            pre.append(f"notional below exchange minimum {rules.min_notional}")
        if pre:
            row.status, row.reason = "PRECHECK_REJECTED", "; ".join(pre)
            return self._insert(row, now, "precheck_rejected", "info", reasons=pre)
        checked = intent.model_copy(update={"quantity": qty, "stop_price": stop, "limit_price": limit})
        decision = self.risk.evaluate(checked, portfolio, market, now)
        row.risk = decision.model_dump(mode="json")
        if not decision.approved:
            row.status, row.reason = "RISK_REJECTED", "; ".join(decision.reasons)
            return self._insert(row, now, "risk_rejected", "info", reasons=decision.reasons)
        self._insert(row, now, "risk_approved", "info", limits_version=decision.limits_version)  # write-ahead
        return self._send(row.client_order_id, now)

    def _insert(self, row: ExecOrderRow, now: datetime, kind: str, severity: str, **detail) -> ExecOrderRow:
        with self.sf.begin() as s:
            s.add(row)
        self.log_event(now, kind, severity, row.client_order_id, **detail)
        return row

    def _update(self, coid: str, **fields) -> ExecOrderRow:
        with self.sf.begin() as s:
            row = s.get(ExecOrderRow, coid)
            for k, v in fields.items():
                setattr(row, k, v)
            return row

    def _adopt(self, coid: str, vo: VenueOrder, now: datetime) -> ExecOrderRow:
        return self._update(coid, status=vo.status.value, venue_order_id=vo.venue_order_id, filled_qty=vo.filled_qty,
                            avg_price=vo.avg_price, updated_at=now)

    def _send(self, coid: str, now: datetime) -> ExecOrderRow:
        row = self.order(coid)
        req = OrderRequest(client_order_id=coid, symbol=row.symbol, side=row.side, type=OrderType(row.type),
                           quantity=row.quantity, limit_price=row.limit_price,
                           stop_price=row.stop_price if row.type == OrderType.STOP_MARKET.value else None)
        last_err = ""
        for attempt in range(1, self.max_retries + 1):
            self.limiter.acquire()
            self._update(coid, attempts=attempt)
            try:
                vo = self.venue.place_order(req, now)
                self._venue_ok()
                self.log_event(now, "submitted", coid=coid, attempt=attempt, venue_order_id=vo.venue_order_id)
                return self._adopt(coid, vo, now)
            except DuplicateClientOrderId as dup:   # an earlier attempt did reach the venue
                self.log_event(now, "duplicate_adopted", "warning", coid, attempt=attempt)
                return self._adopt(coid, dup.existing, now)
            except OrderRejected as exc:
                self._venue_ok()
                self.log_event(now, "venue_rejected", "warning", coid, reason=str(exc))
                return self._update(coid, status="REJECTED", reason=str(exc), updated_at=now)
            except RateLimited as exc:
                last_err = str(exc)
                self.log_event(now, "rate_limited", "warning", coid, attempt=attempt, retry_after=exc.retry_after)
                self.sleeper(exc.retry_after)
            except VenueNetworkError as exc:
                last_err = str(exc)
                self.log_event(now, "network_error", "warning", coid, attempt=attempt, error=str(exc))
                try:   # did it arrive? look it up by client id before retrying
                    vo = self.venue.get_order(coid)
                    self._venue_ok()
                    self.log_event(now, "found_after_network_error", "warning", coid, attempt=attempt)
                    return self._adopt(coid, vo, now)
                except OrderNotFound:
                    pass
                except VenueError:
                    pass
                self.sleeper(self.backoff[min(attempt - 1, len(self.backoff) - 1)])
        self._venue_failed(now, last_err)
        self.log_event(now, "submit_unknown", "incident", coid, error=last_err, attempts=self.max_retries)
        return self._update(coid, status="SUBMIT_UNKNOWN", reason=f"no confirmation after {self.max_retries} "
                            f"attempts: {last_err}", updated_at=now)

    def cancel(self, coid: str, now: datetime, reason: str = "") -> ExecOrderRow:
        row = self.order(coid)
        if row is None or row.status not in OPEN_LOCAL:
            return row
        try:
            vo = self.venue.cancel_order(coid, now)
            self._venue_ok()
        except OrderNotFound:
            self.log_event(now, "cancel_not_found", "warning", coid, reason=reason)
            return self._update(coid, status="CANCELED", reason=f"not at venue; {reason}", updated_at=now)
        except VenueError as exc:
            self._venue_failed(now, str(exc))
            self.log_event(now, "cancel_failed", "warning", coid, error=str(exc), reason=reason)
            return row   # stays open; retried by the next sync / step
        self.log_event(now, "canceled", coid=coid, reason=reason, filled_qty=vo.filled_qty)
        return self._adopt(coid, vo, now)

    def cancel_all(self, now: datetime, reason: str, symbol: str | None = None,
                   types: set[str] | None = None, strategy_id: str | None = None) -> int:
        n = 0
        for o in self.orders({"NEW", "PARTIALLY_FILLED", "SUBMIT_UNKNOWN"}, strategy_id):
            if (symbol is None or o.symbol == symbol) and (types is None or o.type in types):
                if self.cancel(o.client_order_id, now, reason).status == "CANCELED":
                    n += 1
        return n

    # ---- sync & reconciliation -------------------------------------------------------------------------------
    def sync(self, now: datetime) -> dict:
        """Copy new venue fills (idempotent) and refresh every open local order from the venue."""
        try:
            with self.sf() as s:
                c = s.get(ExecCursorRow, self.account)
                seq = c.last_fill_seq if c else 0
            fills = self.venue.fills_since(seq)
        except VenueError as exc:
            self._venue_failed(now, str(exc))
            self.log_event(now, "sync_failed", "warning", error=str(exc))
            return {"ok": False, "error": str(exc)}
        added = 0
        with self.sf.begin() as s:
            for f in fills:
                if s.get(ExecFillRow, f.fill_id) is not None:
                    continue
                o = s.get(ExecOrderRow, f.client_order_id)
                if o is None:   # a venue fill for an order we never recorded: incident, keep it for reconciliation
                    s.add(ExecEventRow(account=self.account, ts=now, kind="unknown_fill", severity="incident",
                                       client_order_id=f.client_order_id, detail=jsonable(f.model_dump())))
                s.add(ExecFillRow(fill_id=f.fill_id, account=self.account, venue_seq=f.seq,
                                  client_order_id=f.client_order_id, strategy_id=o.strategy_id if o else "UNKNOWN",
                                  symbol=f.symbol, side=f.side, qty=f.qty, price=f.price, fee=f.fee,
                                  decision_price=o.decision_price if o else None, ts=f.ts))
                added += 1
            if fills:
                self._cursor(s).last_fill_seq = max(f.seq for f in fills)
        updated = 0
        for o in self.orders(OPEN_LOCAL):
            if o.status == "PENDING_SUBMIT":   # crashed between write-ahead and send
                updated += 1
                try:
                    self._adopt(o.client_order_id, self.venue.get_order(o.client_order_id), now)
                    self.log_event(now, "pending_submit_found_at_venue", "warning", o.client_order_id)
                except OrderNotFound:
                    age = (now - _aware(o.created_at)).total_seconds()
                    if age > self.pending_max_age:   # the decision is stale: never send it late
                        self._update(o.client_order_id, status="EXPIRED", reason="not sent before crash; stale",
                                     updated_at=now)
                        self.log_event(now, "pending_submit_expired", "warning", o.client_order_id, age_s=age)
                    else:
                        self.log_event(now, "resume_pending_submit", "warning", o.client_order_id)
                        self._send(o.client_order_id, now)
                except VenueError as exc:
                    self._venue_failed(now, str(exc))
                    return {"ok": False, "error": str(exc), "fills_added": added}
                continue
            try:
                vo = self.venue.get_order(o.client_order_id)
            except OrderNotFound:
                if o.status == "SUBMIT_UNKNOWN":   # never reached the venue: resolved as not placed
                    self._update(o.client_order_id, status="REJECTED", reason="confirmed absent at venue",
                                 updated_at=now)
                    self.log_event(now, "unknown_resolved_absent", "warning", o.client_order_id)
                    updated += 1
                continue
            except VenueError as exc:
                self._venue_failed(now, str(exc))
                return {"ok": False, "error": str(exc), "fills_added": added}
            if vo.status.value != o.status or abs(vo.filled_qty - o.filled_qty) > 1e-12:
                self._adopt(o.client_order_id, vo, now)
                updated += 1
        self._venue_ok()
        return {"ok": True, "fills_added": added, "orders_updated": updated}

    def reconcile(self, now: datetime, quote_asset: str = "USDT") -> dict:
        """Independent comparison of local state with the venue. Mismatch -> incident + HALT_NEW_ORDERS."""
        try:
            bals = self.venue.balances()
            venue_open = {o.client_order_id: o for o in self.venue.open_orders()}
        except VenueError as exc:
            self._venue_failed(now, str(exc))
            self.log_event(now, "reconcile_failed", "warning", error=str(exc))
            return {"ok": False, "error": str(exc)}
        book = self.tracker.book()
        diffs: list[dict] = []
        cash = bals.get(quote_asset, (0.0, 0.0))
        if abs(sum(cash) - book["cash"]) > self.cash_tol:
            diffs.append({"asset": quote_asset, "venue": sum(cash), "local": book["cash"]})
        for sym, r in self.rules.items():
            v = sum(bals.get(r.base_asset, (0.0, 0.0)))
            loc = book["positions"].get(sym, 0.0)
            if abs(v - loc) > self.qty_tol:
                diffs.append({"asset": r.base_asset, "venue": v, "local": loc})
        local_open = {o.client_order_id: o for o in self.orders({"NEW", "PARTIALLY_FILLED"})}
        for coid in set(venue_open) - set(local_open):
            diffs.append({"order": coid, "venue": venue_open[coid].status.value,
                          "local": (self.order(coid).status if self.order(coid) else "MISSING")})
        for coid in set(local_open) - set(venue_open):
            diffs.append({"order": coid, "venue": "not open", "local": local_open[coid].status})
        for coid, vo in venue_open.items():
            lo = local_open.get(coid)
            if lo is not None and abs(lo.filled_qty - vo.filled_qty) > self.qty_tol:
                diffs.append({"order": coid, "venue_filled": vo.filled_qty, "local_filled": lo.filled_qty})
        ok = not diffs
        self.log_event(now, "reconciliation", "info" if ok else "incident", ok=ok, diffs=diffs,
                       positions=book["positions"], cash=book["cash"])
        if not ok and self.risk.kill.mode is Mode.NORMAL:
            self.risk.kill.engage(Mode.HALT_NEW_ORDERS, "execution_service", f"reconciliation mismatch: {diffs[:3]}")
        return {"ok": ok, "diffs": diffs, "positions": book["positions"], "cash": book["cash"]}

    def open_order_for(self, strategy_id: str, symbol: str, order_type: str | None = None) -> list[ExecOrderRow]:
        return [o for o in self.orders({"NEW", "PARTIALLY_FILLED", "SUBMIT_UNKNOWN", "PENDING_SUBMIT"}, strategy_id)
                if o.symbol == symbol and (order_type is None or o.type == order_type)]


__all__ = ["ExecutionService", "ExecOrderRow", "ExecEventRow", "TERMINAL", "VenueStatus"]
