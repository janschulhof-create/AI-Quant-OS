"""Execution Service: the only component that talks to a venue.

Guarantees
- Risk first, atomically: under a per-account database lock the service recomputes the portfolio, adds every
  outstanding order as a reservation (cash, exposure, planned risk), runs the deterministic RiskEngine and records
  the order. Two workers can never both spend the same cash or exposure headroom.
- Risk-increasing (buys) and risk-reducing (sells of held quantity) orders are evaluated by different rules
  (`RiskEngine.evaluate` vs `evaluate_reducing`), so protective stops and exits stay possible when new risk is
  blocked.
- Order identity vs authorisation: a DECISION is identified by a deterministic `decision_key`; each transmission
  attempt of that decision is a numbered GENERATION with its own client order id and its own fresh risk
  authorisation. A decision that is already working or finished is never sent again (dedup); an order that was
  recorded but never reached the venue (crash) is marked NOT_SENT and is NEVER retransmitted blindly: only a new
  decision by the engine, with a fresh authorisation, can create the next generation.
- Transmission re-checks the durable kill switch immediately before the venue call.
- Bounded retries with backoff; after an ambiguous network error the venue is queried by client id first.
- Precision: quantity floored to the step size, prices rounded to the tick, min-qty / min-notional pre-checks.
- Fills and venue-created child orders (attached protective stops) are copied idempotently under the lock.
- Reconciliation compares a consistent venue snapshot with the local ledger; a mismatch is an incident and engages
  HALT_NEW_ORDERS until the owner releases it.
- Timestamps per order: market event, data availability, decision, submission, venue acceptance; fills carry the
  simulated fill time. Uniqueness is enforced by database constraints, not only by application checks.
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, UniqueConstraint, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..portfolio.tracker import ExecFillRow, PortfolioTracker
from ..registry.db import Base, _clean, utcnow
from ..risk.engine import MarketState, Mode, OrderIntent, PortfolioState, RiskEngine
from .locks import lock
from .models import (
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
    client_order_id,
)
from .ratelimit import TokenBucket

log = logging.getLogger("aiq.execution")

OPEN_LOCAL = {"PENDING_SUBMIT", "SUBMIT_UNKNOWN", "NEW", "PARTIALLY_FILLED"}
WORKING = OPEN_LOCAL
REDECIDABLE = {"NOT_SENT"}   # only these allow a fresh generation of the same decision


class ExecOrderRow(Base):
    __tablename__ = "exec_orders"
    __table_args__ = (UniqueConstraint("account", "decision_key", "generation", name="uq_exec_decision_generation"),)
    client_order_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account: Mapped[str] = mapped_column(String(64), index=True)
    environment: Mapped[str] = mapped_column(String(16))
    decision_key: Mapped[str] = mapped_column(String(80), index=True)
    generation: Mapped[int] = mapped_column(Integer, default=0)
    strategy_id: Mapped[str] = mapped_column(String(64), index=True)
    strategy_version: Mapped[int] = mapped_column(Integer)
    config_hash: Mapped[str] = mapped_column(String(64), default="")
    purpose: Mapped[str] = mapped_column(String(32))          # rebalance | protective_stop | flatten | ...
    reducing: Mapped[bool] = mapped_column(Boolean, default=False)
    symbol: Mapped[str] = mapped_column(String(20))
    side: Mapped[str] = mapped_column(String(4))
    type: Mapped[str] = mapped_column(String(16))
    requested_qty: Mapped[float] = mapped_column(Float)
    quantity: Mapped[float] = mapped_column(Float)           # after precision rounding
    limit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    attached_stop_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    parent_client_order_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    oco_with: Mapped[str | None] = mapped_column(String(36), nullable=True)   # exit linked to this protective stop
    decision_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    filled_qty: Mapped[float] = mapped_column(Float, default=0.0)
    avg_price: Mapped[float] = mapped_column(Float, default=0.0)
    venue_order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    risk: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")
    market_event_ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    data_available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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
    last_venue_order_id: Mapped[int] = mapped_column(Integer, default=0)
    consecutive_venue_failures: Mapped[int] = mapped_column(Integer, default=0)


@event.listens_for(ExecEventRow, "before_update")
@event.listens_for(ExecEventRow, "before_delete")
def _append_only(*_):
    raise PermissionError("execution event log is append-only")


def jsonable(obj) -> dict:
    return json.loads(json.dumps(_clean(obj), default=str))


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)


Authorizer = Callable[..., str | None]   # (session=None) -> rejection reason, or None when the strategy is authorised


def _call_authorizer(authorize: Authorizer, s: Session) -> str | None:
    """Run the authoriser on the caller's locked session when it accepts one (no second pooled connection)."""
    import inspect
    try:
        if "session" in inspect.signature(authorize).parameters:
            return authorize(session=s)
    except (TypeError, ValueError):
        pass
    return authorize()


class ExecutionService:
    def __init__(self, sf: sessionmaker[Session], venue: ExchangeAdapter, risk: RiskEngine, tracker: PortfolioTracker,
                 *, account: str, environment: str = "paper", max_submit_retries: int = 4,
                 backoff_seconds: list[float] | None = None, client_orders_per_second: float = 5.0,
                 max_consecutive_venue_failures: int = 3, pending_recovery_seconds: float = 120.0,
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
        self.pending_recovery = pending_recovery_seconds
        self.qty_tol, self.cash_tol = qty_tolerance, cash_tolerance
        self.rules = venue.rules()
        self.lock_name = f"exec:{account}"
        lim = risk.limits
        self.cost_rate = (lim.fee_bps + lim.slippage_allowance_bps) / 1e4

    # ---- audit -----------------------------------------------------------------------------------------------
    def log_event(self, now: datetime, kind: str, severity: str = "info", coid: str | None = None, **detail) -> None:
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
            c = ExecCursorRow(account=self.account, last_fill_seq=0, last_venue_order_id=0,
                              consecutive_venue_failures=0)
            s.add(c)
            s.flush()
        return c

    def _venue_ok(self) -> None:
        with self.sf.begin() as s:
            lock(s, self.lock_name)
            c = self._cursor(s)
            if c.consecutive_venue_failures:
                c.consecutive_venue_failures = 0

    def _venue_failed(self, now: datetime, what: str) -> None:
        with self.sf.begin() as s:
            lock(s, self.lock_name)
            c = self._cursor(s)
            c.consecutive_venue_failures += 1
            n = c.consecutive_venue_failures
        if n >= self.max_failures and self._mode() is Mode.NORMAL:
            self.risk.kill.engage(Mode.HALT_NEW_ORDERS, "execution_service",
                                  f"{n} consecutive venue failures ({what})")
            self.log_event(now, "kill_switch_engaged", "incident", reason="venue failures", failures=n)

    def _mode(self, session: Session | None = None) -> Mode:
        """Fresh durable kill-switch mode. With `session` it is read inside the caller's (locked) transaction, so no
        second pooled connection is needed while the lock is held (integration review R10: pool liveness)."""
        k = self.risk.kill
        if not hasattr(k, "refresh"):
            return k.mode
        return k.refresh(session=session) if session is not None else k.refresh()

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
            return list(s.scalars(q.order_by(ExecOrderRow.created_at, ExecOrderRow.client_order_id)))

    def open_order_for(self, strategy_id: str, symbol: str, order_type: str | None = None) -> list[ExecOrderRow]:
        return [o for o in self.orders(WORKING, strategy_id)
                if o.symbol == symbol and (order_type is None or o.type == order_type)]

    def exposure_view(self, s: Session, prices: dict[str, float], now: datetime) -> dict:
        """Portfolio + reservations from every outstanding order (read inside the locked transaction)."""
        st = self.tracker.state(prices, now, session=s)
        book = self.tracker.book(session=s)
        rows = list(s.scalars(select(ExecOrderRow).where(ExecOrderRow.account == self.account,
                                                         ExecOrderRow.status.in_(list(WORKING)))))
        res_cash, res_buy_qty, res_sell_qty, planned_pending = 0.0, {}, {}, 0.0
        stops: dict[str, list[tuple[float, float]]] = {}
        for o in rows:
            rem = max(o.quantity - o.filled_qty, 0.0)
            px = o.limit_price or prices.get(o.symbol) or o.decision_price or 0.0
            if o.side == "buy":
                res_cash += rem * px * (1 + self.cost_rate)
                res_buy_qty[o.symbol] = res_buy_qty.get(o.symbol, 0.0) + rem
                stop = o.attached_stop_price
                planned_pending += rem * ((px - stop) if stop and stop < px else px) + 2 * rem * px * self.cost_rate
            elif o.type == OrderType.STOP_MARKET.value:
                stops.setdefault(o.symbol, []).append((rem, o.stop_price or 0.0))
            else:
                res_sell_qty[o.symbol] = res_sell_qty.get(o.symbol, 0.0) + rem
        planned_held = 0.0
        for sym, q in book["positions"].items():
            px = prices.get(sym, 0.0)
            covered = 0.0
            for rem, stop in stops.get(sym, []):
                c = min(rem, q - covered)
                if c <= 0:
                    break
                planned_held += c * max(px - stop, 0.0)
                covered += c
            planned_held += max(q - covered, 0.0) * px   # unprotected quantity: full value at risk
        adj_pos = dict(st.positions)
        for sym, q in res_buy_qty.items():
            adj_pos[sym] = adj_pos.get(sym, 0.0) + q
        adjusted = st.model_copy(update={"cash": st.cash - res_cash, "positions": adj_pos})
        return {"state": st, "adjusted": adjusted, "reserved_cash": res_cash, "reserved_buy_qty": res_buy_qty,
                "reserved_sell_qty": res_sell_qty, "planned_risk": planned_held + planned_pending}

    def submit(self, intent: OrderIntent, prices: dict[str, float], market: MarketState, now: datetime, *,
               decision_key: str, order_type: OrderType = OrderType.MARKET, purpose: str = "rebalance",
               decision_price: float | None = None, market_event_ts: datetime | None = None,
               data_available_at: datetime | None = None, attached_stop_price: float | None = None,
               config_hash: str = "", authorize: Authorizer | None = None,
               oco_with: str | None = None) -> ExecOrderRow:
        rules = self.rules.get(intent.symbol)
        for _ in range(3):
            try:
                with self.sf.begin() as s:
                    lock(s, self.lock_name)
                    prior = s.scalar(select(ExecOrderRow).where(
                        ExecOrderRow.account == self.account, ExecOrderRow.decision_key == decision_key)
                        .order_by(ExecOrderRow.generation.desc()))
                    if prior is not None and prior.status not in REDECIDABLE:
                        s.expunge(prior)
                        row, dup = prior, True
                    else:
                        dup = False
                        row = self._authorise(s, intent, prices, market, now, rules, decision_key,
                                              0 if prior is None else prior.generation + 1, order_type, purpose,
                                              decision_price, market_event_ts, data_available_at,
                                              attached_stop_price, config_hash, authorize, oco_with)
                break
            except IntegrityError:   # a concurrent worker created this generation first: re-read and dedup
                continue
        else:
            raise RuntimeError("could not record order after concurrent conflicts")
        if dup:
            self.log_event(now, "duplicate_decision_ignored", coid=row.client_order_id, status=row.status)
            return row
        if row.status == "RISK_REJECTED" and row.reason.startswith("venue unreachable"):
            self._venue_failed(now, row.reason)   # after commit: never take the account lock twice
        self.log_event(now, "risk_approved" if row.status == "PENDING_SUBMIT" else row.status.lower(),
                       coid=row.client_order_id, reasons=row.reason, generation=row.generation,
                       reducing=row.reducing)
        if row.status != "PENDING_SUBMIT":
            return row
        return self._transmit(row.client_order_id, now)

    def _authorise(self, s: Session, intent: OrderIntent, prices, market, now, rules, decision_key, gen, order_type,
                   purpose, decision_price, market_event_ts, data_available_at, attached_stop_price, config_hash,
                   authorize, oco_with=None) -> ExecOrderRow:
        coid = client_order_id(self.account, decision_key, gen)
        qty = rules.floor_qty(intent.quantity) if rules else 0.0

        def rp(v):
            return rules.round_price(v) if rules and v else v
        stop, limit, att = rp(intent.stop_price), rp(intent.limit_price), rp(attached_stop_price)
        reducing = intent.side == "sell"
        ref = limit or (stop if order_type is OrderType.STOP_MARKET else None) or prices.get(intent.symbol)
        row = ExecOrderRow(client_order_id=coid, account=self.account, environment=self.environment,
                           decision_key=decision_key, generation=gen, strategy_id=intent.strategy_id,
                           strategy_version=intent.strategy_version, config_hash=config_hash, purpose=purpose,
                           reducing=reducing, symbol=intent.symbol, side=intent.side, type=order_type.value,
                           requested_qty=intent.quantity, quantity=qty, limit_price=limit, stop_price=stop,
                           attached_stop_price=att, oco_with=oco_with, decision_price=decision_price,
                           status="PENDING_SUBMIT",
                           market_event_ts=market_event_ts, data_available_at=data_available_at,
                           decision_ts=now, created_at=now, updated_at=now)
        pre: list[str] = []
        if rules is None:
            pre.append(f"unknown symbol {intent.symbol} (fail closed)")
        elif qty < rules.min_qty:
            pre.append(f"quantity {intent.quantity} rounds to {qty} < min qty {rules.min_qty}")
        elif ref is None or qty * ref < rules.min_notional:
            pre.append(f"notional below exchange minimum {rules.min_notional}")
        ingest_err = None
        if not pre:
            try:   # the ledger must include every fill already made at the venue before reserving headroom
                self._ingest(s, now)
            except VenueError as exc:
                ingest_err = f"venue unreachable, ledger may be incomplete (fail closed): {exc}"
        if oco_with is not None and (intent.side != "sell" or order_type is OrderType.STOP_MARKET):
            pre.append("OCO link only for sell exits")
        auth = None if pre or ingest_err or authorize is None else _call_authorizer(authorize, s)
        if ingest_err:
            row.status, row.reason = "RISK_REJECTED", ingest_err
        elif pre:
            row.status, row.reason = "PRECHECK_REJECTED", "; ".join(pre)
        elif auth:
            row.status, row.reason = "AUTH_REJECTED", auth
        else:
            self._mode(session=s)   # fresh durable kill-switch state, read in this locked transaction
            view = self.exposure_view(s, prices, now)
            checked = intent.model_copy(update={"client_order_id": coid, "quantity": qty, "limit_price": limit,
                                                "stop_price": att if not reducing else None})
            if reducing:
                reserved = view["reserved_sell_qty"].get(intent.symbol, 0.0)
                if order_type is OrderType.STOP_MARKET:   # stops protect the same units; venue locks prevent overlap
                    reserved = 0.0
                dec = self.risk.evaluate_reducing(checked, view["state"], now, reserved,
                                                  protective=purpose == "protective_stop")
            else:
                dec = self.risk.evaluate(checked, view["adjusted"], market, now)
                if dec.approved:
                    dec = self._aggregate_risk(dec, checked, view, prices)
            row.risk = {**dec.model_dump(mode="json"), "reserved_cash": view["reserved_cash"],
                        "planned_risk_before": view["planned_risk"], "reducing": reducing}
            if not dec.approved:
                row.status, row.reason = "RISK_REJECTED", "; ".join(dec.reasons)
        s.add(row)
        s.flush()
        s.expunge(row)
        return row

    def _aggregate_risk(self, dec, o: OrderIntent, view: dict, prices: dict[str, float]):
        """Derived constraint (no new limit value): planned loss of ALL open positions and working orders to their
        stops, plus this order, may not exceed the daily loss limit; otherwise a single day on which every stop is
        hit could breach it."""
        px = prices[o.symbol]
        new = o.quantity * (px - o.stop_price) + 2 * o.quantity * px * self.cost_rate
        total = view["planned_risk"] + new
        eq = view["state"].equity
        cap = self.risk.limits.max_daily_loss_pct / 100 * eq
        if total > cap + 1e-9:
            self.risk._seen_ids.discard(o.client_order_id)
            return dec.model_copy(update={"approved": False, "reasons": [
                f"aggregate planned risk {total / eq * 100:.3f}% > daily loss limit "
                f"{self.risk.limits.max_daily_loss_pct}% (all stops hit on one day)"]})
        return dec

    def _update(self, coid: str, **fields) -> ExecOrderRow:
        with self.sf.begin() as s:
            row = s.get(ExecOrderRow, coid)
            for k, v in fields.items():
                setattr(row, k, v)
            s.flush()
            s.expunge(row)
            return row

    def _adopt(self, coid: str, vo: VenueOrder, now: datetime) -> ExecOrderRow:
        return self._update(coid, status=vo.status.value, venue_order_id=vo.venue_order_id, filled_qty=vo.filled_qty,
                            avg_price=vo.avg_price, accepted_at=vo.created_at, quantity=vo.quantity, updated_at=now)

    def _void_unsent(self, coid: str, now: datetime, reason: str) -> ExecOrderRow | None:
        """Make sure a recorded order can never reach the venue later: burn its client id at the venue, then mark it
        NOT_SENT. If the venue already has it (a late arrival), adopt the venue state instead."""
        row = self.order(coid)
        try:
            vo = self.venue.void_client_order_id(coid, row.symbol, row.side, OrderType(row.type), now)
        except VenueError:
            return None   # can't guarantee it: leave it pending, retried by the next sync / cancel
        if vo.quantity > 0:   # it was accepted after all
            return self._adopt(coid, vo, now)
        return self._update(coid, status="NOT_SENT", reason=reason, updated_at=now)

    def _blocked(self, row: ExecOrderRow) -> Mode | None:
        """Owner policy (2026-12-13): risk-increasing orders are blocked by every suspension; strictly risk-reducing
        orders may still be sent under HALT_NEW_ORDERS / FLATTEN; under CANCEL_AND_HALT only protective stops
        (which keep existing positions protected) may be sent."""
        mode = self._mode()
        if mode is Mode.NORMAL:
            return None
        if not row.reducing:
            return mode
        if mode is Mode.CANCEL_AND_HALT and row.purpose != "protective_stop":
            return mode
        return None

    def _transmit(self, coid: str, now: datetime) -> ExecOrderRow:
        row = self.order(coid)
        if row.status != "PENDING_SUBMIT":   # cancelled / recovered meanwhile: never transmit
            return row
        req = OrderRequest(client_order_id=coid, symbol=row.symbol, side=row.side, type=OrderType(row.type),
                           quantity=row.quantity, limit_price=row.limit_price,
                           stop_price=row.stop_price if row.type == OrderType.STOP_MARKET.value else None,
                           attached_stop_price=row.attached_stop_price, oco_with=row.oco_with)
        last_err = ""
        waited = 0.0
        for attempt in range(1, self.max_retries + 1):
            t_attempt = now + timedelta(seconds=waited)   # retries/backoff happen later than the decision
            cur = self.order(coid)
            if cur.status != "PENDING_SUBMIT":
                return cur
            mode = self._blocked(cur)   # re-read the durable kill switch before EVERY attempt
            if mode is not None:
                self.log_event(t_attempt, "not_sent_kill_switch", "warning", coid, mode=mode.value, attempt=attempt)
                voided = self._void_unsent(coid, t_attempt, f"kill switch {mode.value} before transmission")
                return voided or self.order(coid)
            self.limiter.acquire()
            self._update(coid, attempts=attempt, submitted_at=row.submitted_at or t_attempt)
            try:
                vo = self.venue.place_order(req, t_attempt)
                self._venue_ok()
                self.log_event(t_attempt, "submitted", coid=coid, attempt=attempt, venue_order_id=vo.venue_order_id,
                               accepted_at=vo.created_at)
                return self._adopt(coid, vo, t_attempt)
            except DuplicateClientOrderId as dup:   # an earlier attempt arrived, or the id was voided meanwhile
                self.log_event(t_attempt, "duplicate_adopted", "warning", coid, attempt=attempt,
                               venue_status=dup.existing.status.value)
                if dup.existing.quantity == 0:   # voided by recovery / cancel: it must not be sent
                    return self._update(coid, status="NOT_SENT", reason="client id voided before transmission",
                                        updated_at=t_attempt)
                return self._adopt(coid, dup.existing, t_attempt)
            except OrderRejected as exc:
                self._venue_ok()
                self.log_event(t_attempt, "venue_rejected", "warning", coid, reason=str(exc))
                return self._update(coid, status="REJECTED", reason=str(exc), updated_at=t_attempt)
            except RateLimited as exc:
                last_err = str(exc)
                self.log_event(t_attempt, "rate_limited", "warning", coid, attempt=attempt, retry_after=exc.retry_after)
                self.sleeper(exc.retry_after)
                waited += exc.retry_after
            except VenueNetworkError as exc:
                last_err = str(exc)
                self.log_event(t_attempt, "network_error", "warning", coid, attempt=attempt, error=str(exc))
                try:   # did it arrive? look it up by client id before retrying
                    vo = self.venue.get_order(coid)
                    self._venue_ok()
                    self.log_event(t_attempt, "found_after_network_error", "warning", coid, attempt=attempt)
                    return self._adopt(coid, vo, t_attempt)
                except VenueError:
                    pass
                pause = self.backoff[min(attempt - 1, len(self.backoff) - 1)]
                self.sleeper(pause)
                waited += pause
        self._venue_failed(now, last_err)
        self.log_event(now, "submit_unknown", "incident", coid, error=last_err, attempts=self.max_retries)
        return self._update(coid, status="SUBMIT_UNKNOWN", reason=f"no confirmation after {self.max_retries} "
                            f"attempts: {last_err}", updated_at=now)

    def cancel(self, coid: str, now: datetime, reason: str = "") -> ExecOrderRow:
        row = self.order(coid)
        if row is None or row.status not in OPEN_LOCAL:
            return row
        if row.status in ("PENDING_SUBMIT", "SUBMIT_UNKNOWN"):   # make sure it can never be transmitted later
            voided = self._void_unsent(coid, now, f"cancelled before transmission: {reason}")
            if voided is None:
                return row
            if voided.status == "NOT_SENT":
                self.log_event(now, "unsent_cancelled", "warning", coid, reason=reason)
                return voided
        try:
            vo = self.venue.cancel_order(coid, now)
            self._venue_ok()
        except OrderNotFound:
            self.log_event(now, "cancel_not_found", "warning", coid, reason=reason)
            return self._update(coid, status="NOT_SENT", reason=f"not at venue; {reason}", updated_at=now)
        except VenueError as exc:
            self._venue_failed(now, str(exc))
            self.log_event(now, "cancel_failed", "warning", coid, error=str(exc), reason=reason)
            return row   # stays open; retried by the next sync / step
        self.log_event(now, "canceled", coid=coid, reason=reason, filled_qty=vo.filled_qty)
        return self._adopt(coid, vo, now)

    def amend(self, coid: str, new_qty: float, now: datetime, reason: str = "") -> bool:
        try:
            vo = self.venue.amend_quantity(coid, new_qty, now)
        except VenueError as exc:
            self.log_event(now, "amend_failed", "warning", coid, error=str(exc), reason=reason)
            return False
        self._adopt(coid, vo, now)
        self.log_event(now, "amended", coid=coid, new_qty=new_qty, reason=reason)
        return True

    def cancel_all(self, now: datetime, reason: str, symbol: str | None = None, types: set[str] | None = None,
                   strategy_id: str | None = None, side: str | None = None) -> int:
        n = 0
        for o in self.orders(OPEN_LOCAL, strategy_id):
            if (symbol is None or o.symbol == symbol) and (types is None or o.type in types) and \
                    (side is None or o.side == side):
                r = self.cancel(o.client_order_id, now, reason)
                if r is not None and r.status in ("CANCELED", "NOT_SENT"):
                    n += 1
        return n

    def _ingest(self, s: Session, now: datetime) -> tuple[int, int]:
        """Copy new venue fills and venue-created child orders into the local ledger. Caller holds the account lock.
        Also called inside every risk authorisation, so reservations never miss fills already made at the venue."""
        added = adopted_children = 0
        cur = self._cursor(s)
        fills = self.venue.fills_since(cur.last_fill_seq)
        for vo in self.venue.orders_since(cur.last_venue_order_id):
            cur.last_venue_order_id = max(cur.last_venue_order_id, vo.venue_order_id)
            if s.get(ExecOrderRow, vo.client_order_id) is not None:
                continue
            parent = s.get(ExecOrderRow, vo.parent_client_order_id) if vo.parent_client_order_id else None
            if parent is None:   # an order at the venue that we did not create
                s.add(ExecEventRow(account=self.account, ts=now, kind="unknown_venue_order",
                                   severity="incident", client_order_id=vo.client_order_id,
                                   detail=jsonable(vo.model_dump())))
                continue
            s.add(ExecOrderRow(
                client_order_id=vo.client_order_id, account=self.account, environment=self.environment,
                decision_key=f"child:{vo.client_order_id}", generation=0, strategy_id=parent.strategy_id,
                strategy_version=parent.strategy_version, config_hash=parent.config_hash,
                purpose="protective_stop", reducing=True, symbol=vo.symbol, side="sell", type=vo.type.value,
                requested_qty=vo.quantity, quantity=vo.quantity, stop_price=vo.stop_price,
                parent_client_order_id=parent.client_order_id, status=vo.status.value,
                filled_qty=vo.filled_qty, avg_price=vo.avg_price, venue_order_id=vo.venue_order_id,
                decision_ts=vo.created_at, submitted_at=vo.created_at, accepted_at=vo.created_at,
                created_at=vo.created_at, updated_at=now, reason="attached stop created by the venue"))
            s.flush()
            adopted_children += 1
        for f in fills:
            if s.get(ExecFillRow, f.fill_id) is not None:
                continue
            o = s.get(ExecOrderRow, f.client_order_id)
            if o is None:
                s.add(ExecEventRow(account=self.account, ts=now, kind="unknown_fill", severity="incident",
                                   client_order_id=f.client_order_id, detail=jsonable(f.model_dump())))
            s.add(ExecFillRow(fill_id=f.fill_id, account=self.account, venue_seq=f.seq,
                              client_order_id=f.client_order_id,
                              strategy_id=o.strategy_id if o else "UNKNOWN", symbol=f.symbol, side=f.side,
                              qty=f.qty, price=f.price, fee=f.fee,
                              decision_price=o.decision_price if o else None, ts=f.ts))
            added += 1
        if fills:
            cur.last_fill_seq = max(cur.last_fill_seq, max(f.seq for f in fills))
        return added, adopted_children

    # ---- sync & reconciliation -------------------------------------------------------------------------------
    def sync(self, now: datetime) -> dict:
        """Copy new venue fills and venue-created child orders (idempotent, under the lock) and refresh every open
        local order. Unsent orders found after a crash are marked NOT_SENT, never transmitted."""
        added = adopted_children = 0
        try:
            with self.sf.begin() as s:
                lock(s, self.lock_name)
                added, adopted_children = self._ingest(s, now)
        except VenueError as exc:
            self._venue_failed(now, str(exc))
            self.log_event(now, "sync_failed", "warning", error=str(exc))
            return {"ok": False, "error": str(exc)}
        updated = 0
        for o in self.orders(OPEN_LOCAL):
            try:
                vo = self.venue.get_order(o.client_order_id)
            except OrderNotFound:
                age = (now - _aware(o.created_at)).total_seconds()
                if o.status == "SUBMIT_UNKNOWN" or (o.status == "PENDING_SUBMIT" and age > self.pending_recovery):
                    r = self._void_unsent(o.client_order_id, now,
                                          "absent at venue; client id voided, never retransmitted (needs a fresh decision)")
                    if r is not None and r.status == "NOT_SENT":
                        self.log_event(now, "unsent_order_recovered", "warning", o.client_order_id, prior=o.status,
                                       age_s=age)
                    updated += 1
                continue
            except VenueError as exc:
                self._venue_failed(now, str(exc))
                return {"ok": False, "error": str(exc), "fills_added": added}
            if vo.status.value != o.status or abs(vo.filled_qty - o.filled_qty) > 1e-12 or \
                    abs(vo.quantity - o.quantity) > 1e-12:
                self._adopt(o.client_order_id, vo, now)
                updated += 1
        self._venue_ok()
        return {"ok": True, "fills_added": added, "orders_updated": updated, "children_adopted": adopted_children}

    def reconcile(self, now: datetime, quote_asset: str = "USDT") -> dict:
        """Compare a consistent venue snapshot with the local ledger. Mismatch -> incident + HALT_NEW_ORDERS."""
        try:
            self.sync(now)
            snap = self.venue.snapshot()
            self.sync(now)   # copy everything up to (at least) the snapshot
        except VenueError as exc:
            self._venue_failed(now, str(exc))
            self.log_event(now, "reconcile_failed", "warning", error=str(exc))
            return {"ok": False, "error": str(exc)}
        book = self.tracker.book(max_seq=snap["last_fill_seq"])
        bals, venue_open = snap["balances"], {o.client_order_id: o for o in snap["open_orders"]}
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
        for coid in set(venue_open) | set(local_open):
            lo, vo = local_open.get(coid), venue_open.get(coid)
            if lo is not None and vo is not None and abs(lo.filled_qty - vo.filled_qty) <= self.qty_tol:
                continue
            try:   # possibly only a timing difference: refresh this order and compare again
                fresh = self.venue.get_order(coid)
            except VenueError:
                fresh = None
            local = self.order(coid)
            if fresh is not None and local is not None:
                self._adopt(coid, fresh, now)
                continue
            diffs.append({"order": coid, "venue": fresh.status.value if fresh else "MISSING",
                          "local": local.status if local else "MISSING"})
        ok = not diffs
        self.log_event(now, "reconciliation", "info" if ok else "incident", ok=ok, diffs=diffs,
                       positions=book["positions"], cash=book["cash"], venue_fill_seq=snap["last_fill_seq"])
        if not ok and self._mode() is Mode.NORMAL:
            self.risk.kill.engage(Mode.HALT_NEW_ORDERS, "execution_service", f"reconciliation mismatch: {diffs[:3]}")
        return {"ok": ok, "diffs": diffs, "positions": book["positions"], "cash": book["cash"]}

    def portfolio_state(self, prices: dict[str, float], now: datetime) -> PortfolioState:
        return self.tracker.state(prices, now)
