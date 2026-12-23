"""Paper Trading Engine: runs PAPER_TRADING strategies forward on new market data against the simulated venue.

One `step(now)` (scheduled, idempotent, restart-safe):
 1. refresh the durable kill switch; enrol new PAPER_TRADING strategies (frozen config) and retire others; verify
    every frozen configuration (hash) -> mismatch suspends the enrolment and raises an incident;
 2. pull fills / refresh orders from the venue (execution service sync; unsent orders become NOT_SENT, never resent);
 3. EMERGENCY handling, independent of new bars or signals (owner policy 2026-12-13): every suspension cancels
    risk-increasing orders and KEEPS protective stops; FLATTEN also sends OCO-linked exits
    for every position; removing stops needs an owner-signed cancel-all;
 4. per (symbol, timeframe): fetch CLOSED bars; match the venue on bars after the cursor (strict causality: an
    order only fills on a bar that opened at or after its acceptance); cancel stale remainders;
 5. PROTECTION: every held quantity that is not already being sold is covered by a protective stop. Entries carry a
    venue-attached stop (protected from the first fill, across catch-up bars and crashes); any shortfall is topped
    up; if a stop cannot be placed -> incident + market exit of the unprotected quantity; if that also fails ->
    incident + kill switch HALT_NEW_ORDERS (safe recovery policy);
 6. decide target exposure at the latest bar close -> sized order intent (allocation x exposure, capped by the
    risk-per-trade limit with an ATR protective stop) -> fresh authorisation + RiskEngine with reservations -> venue;
    protection is re-checked afterwards (re-protects if an exit was rejected);
 7. snapshot the portfolio, reconcile with the venue, write an audit event.

Forward-only: an enrolment's `forward_start` is the first bar opening after enrolment. No bar before it is ever
matched, evaluated or reported; earlier bars are indicator warm-up only. Missing or stale data -> NO TRADE.
Every number this engine produces is SIMULATED paper trading on real market data.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime

import numpy as np
import pandas as pd
from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text, event, inspect, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..config import load_yaml
from ..market_data.live_feed import BarFeed, FeedUnavailable
from ..market_data.models import TIMEFRAME_FREQ
from ..portfolio.allocator import inverse_vol_weights
from ..registry.db import Base, Registry, StrategyRow, TransitionRow, utcnow
from ..registry.lifecycle import Actor, State
from ..research.loop import CandidateRow
from ..research.spec import ComposedStrategy, StrategySpec
from ..risk.engine import MarketState, Mode, OrderIntent
from ..strategies.indicators import atr
from .models import Bar, OrderType, client_order_id
from .service import WORKING, ExecOrderRow, ExecutionService, jsonable

log = logging.getLogger("aiq.paper")


class PaperEnrollmentRow(Base):
    __tablename__ = "paper_enrollments"
    strategy_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account: Mapped[str] = mapped_column(String(64), index=True)
    version: Mapped[int] = mapped_column(default=1)
    config_hash: Mapped[str] = mapped_column(String(64))
    spec: Mapped[dict] = mapped_column(JSON)
    params: Mapped[dict] = mapped_column(JSON)
    symbol: Mapped[str] = mapped_column(String(20))
    timeframe: Mapped[str] = mapped_column(String(4))
    validation_max_drawdown: Mapped[float | None] = mapped_column(Float, nullable=True)
    enrolled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    forward_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")   # ACTIVE | SUSPENDED | RETIRED | ...
    status_reason: Mapped[str] = mapped_column(Text, default="")
    last_bar_ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_decision_ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stop_level: Mapped[float | None] = mapped_column(Float, nullable=True)
    weight: Mapped[float] = mapped_column(Float, default=0.0)
    last_decision: Mapped[dict] = mapped_column(JSON, default=dict)


class PaperReinstatementRow(Base):
    """A new forward period of an existing enrolment after an owner-signed reinstatement (append-only). The frozen
    configuration and the original enrolment never change; everything that measures forward performance starts at the
    latest period (`forward_period`)."""
    __tablename__ = "paper_reinstatements"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy_id: Mapped[str] = mapped_column(ForeignKey("paper_enrollments.strategy_id"), index=True)
    transition_id: Mapped[int] = mapped_column(ForeignKey("lifecycle_transitions.id"), unique=True)
    prospective_registration_id: Mapped[int] = mapped_column(Integer)
    config_hash: Mapped[str] = mapped_column(String(64))
    reinstated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    forward_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    previous_status: Mapped[str] = mapped_column(String(16))
    previous_reason: Mapped[str] = mapped_column(Text, default="")


@event.listens_for(PaperReinstatementRow, "before_update")
@event.listens_for(PaperReinstatementRow, "before_delete")
def _reinstatements_append_only(*_):
    raise PermissionError("paper reinstatements are append-only")


def forward_period(s: Session, e: PaperEnrollmentRow) -> tuple[datetime, datetime, int]:
    """(start of the period, first forward bar, period number) of the enrolment's CURRENT forward period."""
    rows = list(s.scalars(select(PaperReinstatementRow).where(PaperReinstatementRow.strategy_id == e.strategy_id)
                          .order_by(PaperReinstatementRow.id)))
    if not rows:
        return _aware(e.enrolled_at), _aware(e.forward_start), 1
    return _aware(rows[-1].reinstated_at), _aware(rows[-1].forward_start), len(rows) + 1


def pending_reinstatement(s: Session, strategy_id: str) -> TransitionRow | None:
    """The latest owner SUSPENDED -> PAPER_TRADING transition (signed since migration 0014) if no forward period was
    opened for it yet."""
    t = s.scalars(select(TransitionRow).where(
        TransitionRow.strategy_id == strategy_id, TransitionRow.from_state == State.SUSPENDED.value,
        TransitionRow.to_state == State.PAPER_TRADING.value, TransitionRow.actor == Actor.OWNER.value)
        .order_by(TransitionRow.id.desc())).first()
    if t is None or s.scalar(select(PaperReinstatementRow.id).where(PaperReinstatementRow.transition_id == t.id)):
        return None
    return t


FROZEN_FIELDS = ("config_hash", "spec", "params", "symbol", "timeframe", "version", "forward_start", "strategy_id",
                 "account", "enrolled_at", "validation_max_drawdown")


@event.listens_for(PaperEnrollmentRow, "before_update")
def _frozen_guard(_mapper, _conn, target) -> None:
    """A frozen paper configuration can never be modified (only status / bookkeeping fields change)."""
    st = inspect(target)
    changed = [f for f in FROZEN_FIELDS if st.attrs[f].history.has_changes()]
    if changed:
        raise PermissionError(f"paper enrolment {target.strategy_id}: frozen fields cannot change: {changed}")


# Database-level guard as well (also blocks raw SQL updates). Installed idempotently by `ensure_paper_schema`,
# so databases created before the guard existed get it too.
_FROZEN_COLS = ("config_hash", "spec", "params", "symbol", "timeframe", "version", "forward_start",
                "validation_max_drawdown")
_SQLITE_TRIGGER = (
    "CREATE TRIGGER IF NOT EXISTS paper_enrollments_frozen BEFORE UPDATE ON paper_enrollments FOR EACH ROW WHEN "
    + " OR ".join(f"CAST(NEW.{c} AS TEXT) IS NOT CAST(OLD.{c} AS TEXT)" for c in _FROZEN_COLS)
    + " BEGIN SELECT RAISE(ABORT, 'paper enrollment configuration is frozen'); END")
_PG_GUARDS = (
    "CREATE OR REPLACE FUNCTION paper_enrollments_frozen() RETURNS trigger AS $$ BEGIN IF "
    + " OR ".join(f"NEW.{c}::text IS DISTINCT FROM OLD.{c}::text" for c in _FROZEN_COLS)
    + " THEN RAISE EXCEPTION 'paper enrollment configuration is frozen'; END IF; RETURN NEW; END; $$ LANGUAGE plpgsql",
    "DROP TRIGGER IF EXISTS paper_enrollments_frozen ON paper_enrollments",
    "CREATE TRIGGER paper_enrollments_frozen BEFORE UPDATE ON paper_enrollments FOR EACH ROW "
    "EXECUTE FUNCTION paper_enrollments_frozen()",
)
_REQUIRED = {"exec_orders": {"decision_key", "generation", "accepted_at"}, "paper_venue_orders": {"triggered_at"},
             "exec_cursor": {"last_venue_order_id"}}


def ensure_paper_schema(sf: sessionmaker[Session]) -> None:
    """Install the frozen-configuration trigger (idempotent) and fail closed on a pre-hardening schema. PostgreSQL
    schemas are versioned by Alembic (`aiq db upgrade`); records are never dropped or recreated implicitly."""
    from sqlalchemy import inspect as sa_inspect
    eng = sf.kw["bind"]
    insp = sa_inspect(eng)
    for table, cols in _REQUIRED.items():
        have = {c["name"] for c in insp.get_columns(table)} if insp.has_table(table) else cols
        if not cols <= have:
            raise RuntimeError(f"table {table} predates the Phase 4 hardening (missing {sorted(cols - have)}); "
                               "back up, then run `aiq db upgrade` (see docs/BACKUP_AND_RECOVERY.md)")
    with eng.begin() as con:
        if eng.dialect.name == "postgresql":
            con.exec_driver_sql("SELECT pg_advisory_xact_lock(424242)")   # concurrent installers
            from ..registry.db import GUARD_DDL_LOCK
            con.exec_driver_sql(GUARD_DDL_LOCK)
            for stmt in _PG_GUARDS:
                con.exec_driver_sql(stmt)
        elif eng.dialect.name == "sqlite":
            con.exec_driver_sql(_SQLITE_TRIGGER)
    from ..registry.db import install_append_only
    install_append_only(eng, [PaperReinstatementRow.__tablename__])


def decision_key(kind: str, *parts: object) -> str:
    """Deterministic decision identity (dedup across retries, restarts and concurrent workers)."""
    return f"{kind}:{client_order_id(kind, *parts)}"


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)


def next_bar_open(now: datetime, timeframe: str) -> datetime:
    freq = pd.Timedelta(TIMEFRAME_FREQ[timeframe])
    t = pd.Timestamp(now)
    floor = t.floor(freq)
    return (floor if floor == t else floor + freq).to_pydatetime()


def validation_drawdown(metrics: dict) -> float | None:
    """Validation-period (out-of-sample) max drawdown frozen with a candidate: research stores it as `oos_max_dd`.
    Only a finite negative value is usable; anything else is None (the prospective drawdown check then fails closed)."""
    import math
    v = metrics.get("oos_max_dd", metrics.get("oos_max_drawdown"))
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v < 0 else None


class PaperTradingEngine:
    def __init__(self, sf: sessionmaker[Session], registry: Registry, service: ExecutionService, feed: BarFeed,
                 cfg: dict, *, research_cfg: dict | None = None, config_dir=None):
        from ..config import REPO_ROOT
        self.sf, self.reg, self.svc, self.feed, self.cfg = sf, registry, service, feed, cfg
        self.config_dir = config_dir or REPO_ROOT / "config"
        self.venue, self.risk, self.tracker = service.venue, service.risk, service.tracker
        self.account = cfg["account"]
        self.rcfg = research_cfg or {}
        ensure_paper_schema(sf)

    # ---- enrolment -------------------------------------------------------------------------------------------
    def enrol(self, strategy_id: str, spec: dict, params: dict, now: datetime,
              validation_max_drawdown: float | None = None) -> PaperEnrollmentRow:
        """Freeze a strategy configuration for paper trading. Requires registry state PAPER_TRADING."""
        if self.reg.get(strategy_id).state != State.PAPER_TRADING.value:
            raise PermissionError(f"{strategy_id} is not in PAPER_TRADING (fail closed)")
        sp = StrategySpec(**spec)
        strat = ComposedStrategy(sp, **params)
        with self.sf.begin() as s:
            row = s.get(PaperEnrollmentRow, strategy_id)
            if row is not None:
                return row
            row = PaperEnrollmentRow(strategy_id=strategy_id, account=self.account, config_hash=strat.config_hash(),
                                     spec=sp.model_dump(mode="json"), params=strat.params, symbol=sp.symbol,
                                     timeframe=sp.timeframe, validation_max_drawdown=validation_max_drawdown,
                                     enrolled_at=now, forward_start=next_bar_open(now, sp.timeframe))
            s.add(row)
        # mandatory prospective validation: freeze the manifest now; observations start after the freeze
        from ..validation.prospective import ProspectiveValidator, advancing_clock, composed_manifest
        pv = ProspectiveValidator(self.sf, clock=advancing_clock(now))
        reg = pv.register(composed_manifest(strategy_id, sp.model_dump(mode="json"), strat.params, self.config_dir,
                                            config_hash=row.config_hash))
        self.svc.log_event(now, "paper_enrolled", strategy_id=strategy_id, config_hash=row.config_hash,
                           forward_start=row.forward_start.isoformat(), prospective_registration=reg.id,
                           prospective_start=reg.start.isoformat(), manifest_digest=reg.manifest_digest)
        return row

    def enrollments(self, statuses: set[str] | None = None) -> list[PaperEnrollmentRow]:
        with self.sf() as s:
            q = select(PaperEnrollmentRow).where(PaperEnrollmentRow.account == self.account)
            rows = list(s.scalars(q.order_by(PaperEnrollmentRow.enrolled_at)))
            for r in rows:      # plain attributes (not columns): the current forward period
                r.period_since, r.period_start, r.period = forward_period(s, r)
        return [r for r in rows if statuses is None or r.status in statuses]

    def _set(self, sid: str, **fields) -> None:
        with self.sf.begin() as s:
            row = s.get(PaperEnrollmentRow, sid)
            for k, v in fields.items():
                setattr(row, k, v)

    def sync_enrollments(self, now: datetime) -> dict:
        """Enrol PAPER_TRADING strategies produced by the research loop; mirror registry state changes."""
        enrolled = {r.strategy_id: r for r in self.enrollments()}
        out: dict = {"enrolled": [], "deactivated": [], "reinstated": [], "reinstatement_waiting": {}}
        with self.sf() as s:
            paper = list(s.scalars(select(StrategyRow).where(StrategyRow.state == State.PAPER_TRADING.value)))
            states = {r.id: r.state for r in s.scalars(select(StrategyRow).where(
                StrategyRow.id.in_(list(enrolled) or [""])))}
            cands = {c.strategy_id: c for c in s.scalars(select(CandidateRow).where(
                CandidateRow.strategy_id.in_([p.id for p in paper] or [""])))}
        for p in paper:
            if p.id in enrolled:
                self._reinstate(enrolled[p.id], now, out)
                continue
            c = cands.get(p.id)
            if c is None or not c.metrics or "params" not in c.metrics:
                self.svc.log_event(now, "enrol_skipped", "warning", strategy_id=p.id,
                                   reason="no frozen spec/params found for PAPER_TRADING strategy")
                continue
            self.enrol(p.id, c.spec, c.metrics["params"], now, validation_drawdown(c.metrics))
            out["enrolled"].append(p.id)
        for sid, row in enrolled.items():
            st = states.get(sid)
            if row.status == "ACTIVE" and st != State.PAPER_TRADING.value:
                self._set(sid, status=st or "MISSING", status_reason=f"registry state {st}")
                out["deactivated"].append(sid)
        return out

    def _reinstate(self, e: PaperEnrollmentRow, now: datetime, out: dict) -> None:
        """Open a new forward period after an owner-signed SUSPENDED -> PAPER_TRADING transition: same frozen
        configuration, prospective validation from zero with a new alpha. The old position is closed first (only a
        remainder too small to sell is carried over). An
        enrolment the engine itself deactivated (e.g. configuration mismatch) has no such transition and stays off."""
        with self.sf.begin() as s:
            if pending_reinstatement(s, e.strategy_id) is None:
                return
            row = s.get(PaperEnrollmentRow, e.strategy_id, with_for_update=True)
            t = pending_reinstatement(s, e.strategy_id)       # again under the lock: a concurrent step may have won
            if t is None:
                return
            if row.status == "ACTIVE":   # suspended and reinstated between two steps: wind down first, then start over
                row.status, row.status_reason = "SUSPENDED", "suspended; owner reinstatement pending"
        rules = self.svc.rules[e.symbol]
        held = self._held(e.strategy_id, e.symbol)
        sellable = rules.floor_qty(held)
        working = self.svc.open_order_for(e.strategy_id, e.symbol)
        # a remainder below the exchange minimum can't be sold: it is carried over together with its stop
        dust = held > 0 and (sellable < rules.min_qty
                             or sellable * (self.venue.last_price(e.symbol) or np.inf) < rules.min_notional)
        if dust:
            working = [o for o in working if o.type != OrderType.STOP_MARKET.value]
        if (held > 0 and not dust) or working:
            out["reinstatement_waiting"][e.strategy_id] = "the suspended position or its orders are not closed yet"
            return
        from ..validation.prospective import ProspectiveValidator, advancing_clock, composed_manifest
        try:
            if self._config_hash(e) != e.config_hash:
                raise PermissionError("frozen configuration hash mismatch")
            reg = ProspectiveValidator(self.sf, clock=advancing_clock(now)).register(
                composed_manifest(e.strategy_id, e.spec, e.params, self.config_dir, config_hash=e.config_hash),
                restart={"transition_id": t.id, "reason": t.reason[:500]})
        except Exception as exc:  # noqa: BLE001 - stays inactive (fail closed); never blocks the other strategies
            why = f"{type(exc).__name__}: {str(exc)[:300]}"
            out["reinstatement_waiting"][e.strategy_id] = why
            self.svc.log_event(now, "paper_reinstatement_failed", "incident", strategy_id=e.strategy_id, reason=why)
            return
        start = max(next_bar_open(now, e.timeframe), _aware(reg.start))
        with self.sf.begin() as s:
            row = s.get(PaperEnrollmentRow, e.strategy_id, with_for_update=True)
            st = s.get(StrategyRow, e.strategy_id)
            cur = pending_reinstatement(s, e.strategy_id)
            if cur is None or cur.id != t.id or st.state != State.PAPER_TRADING.value:
                return                                   # a concurrent step or a new suspension was first
            s.add(PaperReinstatementRow(
                strategy_id=e.strategy_id, transition_id=t.id, prospective_registration_id=reg.id,
                config_hash=e.config_hash, reinstated_at=now, forward_start=start, previous_status=row.status,
                previous_reason=row.status_reason))
            row.status, row.status_reason = "ACTIVE", f"reinstated by the owner (transition {t.id})"
            if not dust:
                row.last_bar_ts, row.stop_level = None, None     # bars of the suspension are never matched
        self.svc.log_event(now, "paper_reinstated", strategy_id=e.strategy_id, transition=t.id,
                           forward_start=start.isoformat(), prospective_registration=reg.id,
                           prospective_version=reg.version, alpha_budget=reg.alpha_budget, carried_over=held)
        out["reinstated"].append(e.strategy_id)

    # ---- helpers ---------------------------------------------------------------------------------------------
    def _bars(self, symbol: str, timeframe: str, now: datetime) -> pd.DataFrame:
        lb = int(self.cfg["feed"]["lookback_bars"].get(timeframe, 1000))
        return self.feed.closed_bars(symbol, timeframe, now, lb)

    @staticmethod
    def _bar(symbol: str, timeframe: str, ts: pd.Timestamp, r) -> Bar:
        return Bar(symbol=symbol, timeframe=timeframe, ts=ts.to_pydatetime(),
                   close_time=(ts + pd.Timedelta(TIMEFRAME_FREQ[timeframe])).to_pydatetime(), open=r["open"],
                   high=r["high"], low=r["low"], close=r["close"], quote_volume=r["quote_volume"])

    def _held(self, sid: str, symbol: str, book: dict | None = None) -> float:
        b = book or self.tracker.book()
        return b["strategy_positions"].get(sid, {}).get(symbol, 0.0)

    def _intent(self, e: PaperEnrollmentRow, side: str, qty: float, stop: float | None) -> OrderIntent:
        # client_order_id is assigned by the execution service per (decision_key, generation)
        return OrderIntent(client_order_id="pending-assignment", strategy_id=e.strategy_id, strategy_version=e.version,
                           environment="paper", symbol=e.symbol, side=side, quantity=qty, stop_price=stop,
                           timeframe=e.timeframe)

    @staticmethod
    def _remaining(o: ExecOrderRow) -> float:
        return max(o.quantity - o.filled_qty, 0.0)

    def _authorizer(self, e: PaperEnrollmentRow):
        """Fresh authorisation, evaluated by the execution service inside its locked transaction right before the
        risk check of every risk-increasing order (also of a later generation after a crash)."""
        def check(session: Session | None = None) -> str | None:
            if session is not None:      # inside the execution service's locked transaction (R10)
                cur = session.get(PaperEnrollmentRow, e.strategy_id)
                st = session.get(StrategyRow, e.strategy_id)
            else:
                with self.sf() as s:
                    cur = s.get(PaperEnrollmentRow, e.strategy_id)
                    st = s.get(StrategyRow, e.strategy_id)
            if cur is None or cur.status != "ACTIVE":
                return f"enrolment not ACTIVE ({cur.status if cur else 'missing'})"
            if st is None or st.state != State.PAPER_TRADING.value:
                return f"registry state is {st.state if st else 'missing'}, not PAPER_TRADING"
            if cur.config_hash != e.config_hash or cur.version != e.version:
                return "strategy configuration/version changed since the decision"
            if self._config_hash(cur) != cur.config_hash:
                return "frozen configuration hash mismatch"
            return None
        return check

    @staticmethod
    def _config_hash(e: PaperEnrollmentRow) -> str:
        return ComposedStrategy(StrategySpec(**e.spec), **e.params).config_hash()

    def verify_frozen(self, now: datetime) -> list[str]:
        bad = []
        for e in self.enrollments({"ACTIVE"}):
            try:
                h = self._config_hash(e)
            except Exception as exc:   # noqa: BLE001 - a config that no longer loads is a mismatch too
                h = f"error: {exc}"
            if h != e.config_hash:
                self._set(e.strategy_id, status="SUSPENDED",
                          status_reason=f"frozen configuration mismatch (stored {e.config_hash}, now {h})")
                self.svc.log_event(now, "frozen_config_mismatch", "incident", strategy_id=e.strategy_id,
                                   stored=e.config_hash, recomputed=h)
                bad.append(e.strategy_id)
        return bad

    # ---- emergency -------------------------------------------------------------------------------------------
    def _kill_epoch(self) -> int:
        k = self.risk.kill
        return len(k.events()) if hasattr(k, "events") else 0

    def emergency(self, mode: Mode, now: datetime, prices: dict[str, float]) -> dict:
        """Kill-switch actions that do not wait for a new bar or a strategy signal (owner policy 2026-12-13):
        - HALT_NEW_ORDERS: cancel every risk-increasing order; protective stops and working exits stay;
        - CANCEL_AND_HALT: cancel every risk-increasing order (incl. recorded-but-unsent); protective stops are
          PRESERVED and kept topped up; no other new order is sent;
        - FLATTEN: additionally send an OCO-linked exit for every position (the stop keeps protecting until the
          exit is confirmed filled; a rejected exit is retried with a new decision).
        Removing protective stops needs the exceptional, owner-signed `cancel_all_including_protective`."""
        out: dict = {"mode": mode.value}
        if mode is Mode.NORMAL:
            return out
        out["canceled_buys"] = self.svc.cancel_all(now, f"kill switch {mode.value}: cancel risk-increasing orders",
                                                   side="buy")
        if mode is not Mode.FLATTEN:
            return out
        book = self.tracker.book()
        epoch = self._kill_epoch()
        out["flatten"] = {}
        for e in self.enrollments():
            held = self._held(e.strategy_id, e.symbol, book)
            rules = self.svc.rules[e.symbol]
            working = self.svc.open_order_for(e.strategy_id, e.symbol)
            selling = sum(self._remaining(o) for o in working if o.side == "sell" and o.type != OrderType.STOP_MARKET)
            qty = rules.floor_qty(held - selling)
            if qty < rules.min_qty:
                continue
            attempt = sum(1 for o in self.svc.orders(None, e.strategy_id)
                          if o.symbol == e.symbol and o.purpose == "flatten" and o.status not in WORKING)
            rows = self._submit_exit(e, qty, prices, now, ("flatten", e.strategy_id, e.symbol, epoch, attempt),
                                     purpose="flatten", decision_price=prices.get(e.symbol))
            out["flatten"][e.strategy_id] = {"qty": qty, "orders": [(r.client_order_id, r.status, r.reason)
                                                                    for r in rows]}
        return out

    def cancel_all_including_protective(self, owner_token: str, verifier, now: datetime, reason: str) -> dict:
        """EXCEPTIONAL: cancel every working order INCLUDING protective stops. Positions are then UNPROTECTED (a
        price fall is no longer limited by any stop, and stops never guaranteed a maximum loss anyway). Requires an
        owner-signed `kill_switch.cancel_all_protective` token for this account; logs an incident with the
        consequences."""
        with self.sf.begin() as s:
            verifier.verify(owner_token, "kill_switch.cancel_all_protective", {"account": self.account}, session=s)
        book = self.tracker.book()
        n = self.svc.cancel_all(now, f"owner-authorised cancel-all incl. protective stops: {reason}")
        consequences = ("all protective stops removed; open positions are UNPROTECTED until new stops are placed; "
                        "losses are not limited by stops (stops never guaranteed a maximum loss)")
        self.svc.log_event(now, "protective_orders_cancelled", "incident", positions=book["positions"],
                           canceled=n, reason=reason, consequences=consequences)
        return {"canceled": n, "positions": book["positions"], "consequences": consequences}

    def _submit_exit(self, e: PaperEnrollmentRow, qty: float, prices: dict[str, float], now: datetime,
                     key_parts: tuple, *, purpose: str, decision_price: float | None,
                     market_event_ts: datetime | None = None, mstate: MarketState | None = None) -> list:
        """Exit `qty` without ever unprotecting it first: one exit per protective stop, linked OCO to that stop
        (the venue shares the stop's units; the stop shrinks only by confirmed exit fills). Units not covered by any
        stop get a plain exit. Never more than the free holding (RiskEngine.evaluate_reducing)."""
        rules = self.svc.rules[e.symbol]
        working = self.svc.open_order_for(e.strategy_id, e.symbol)
        stops = sorted([o for o in working if o.type == OrderType.STOP_MARKET.value],
                       key=lambda o: o.created_at, reverse=True)
        linked: dict[str, float] = {}
        for o in working:
            if o.oco_with:
                linked[o.oco_with] = linked.get(o.oco_with, 0.0) + self._remaining(o)
        px = prices.get(e.symbol) or decision_price or 0.0
        rows, remaining = [], rules.floor_qty(qty)
        for i, st in enumerate(stops):
            room = rules.floor_qty(self._remaining(st) - linked.get(st.client_order_id, 0.0))
            q = rules.floor_qty(min(room, remaining))
            if q < rules.min_qty or q * px < rules.min_notional:
                continue
            row = self.svc.submit(self._intent(e, "sell", q, None), prices, mstate or MarketState(last_bar_close_time={}),
                                  now, decision_key=decision_key(*key_parts, "oco", i), purpose=purpose,
                                  decision_price=decision_price, market_event_ts=market_event_ts,
                                  data_available_at=now, config_hash=e.config_hash, oco_with=st.client_order_id)
            rows.append(row)
            if row.status in WORKING or row.status == "FILLED":
                remaining = rules.floor_qty(remaining - q)
        covered = sum(self._remaining(o) for o in stops)
        held = self._held(e.strategy_id, e.symbol)
        plain = rules.floor_qty(min(remaining, max(held - covered, 0.0)))
        if plain >= rules.min_qty and plain * px >= rules.min_notional:
            rows.append(self.svc.submit(self._intent(e, "sell", plain, None), prices,
                                        mstate or MarketState(last_bar_close_time={}), now,
                                        decision_key=decision_key(*key_parts, "plain"), purpose=purpose,
                                        decision_price=decision_price, market_event_ts=market_event_ts,
                                        data_available_at=now, config_hash=e.config_hash))
        return rows

    # ---- protection ------------------------------------------------------------------------------------------
    def _resize_stops(self, e: PaperEnrollmentRow, target: float, now: datetime, reason: str) -> bool:
        """Reduce the strategy's protective stops to cover at most `target` units (amend in place: no gap)."""
        stops = sorted(self.svc.open_order_for(e.strategy_id, e.symbol, OrderType.STOP_MARKET.value),
                       key=lambda o: o.created_at, reverse=True)
        rules = self.svc.rules[e.symbol]
        excess = sum(self._remaining(o) for o in stops) - target
        ok = True
        for o in stops:
            if excess <= rules.step_size / 2:
                break
            cut = min(self._remaining(o), excess)
            new_qty = max(rules.floor_qty(o.quantity - cut), o.filled_qty)   # whole lot-size steps only
            if self.svc.amend(o.client_order_id, new_qty, now, reason):
                excess -= o.quantity - new_qty
            else:
                ok = False
        return ok and excess <= rules.step_size / 2

    def ensure_protection(self, rows: list[PaperEnrollmentRow], prices: dict[str, float], now: datetime) -> dict:
        """Every held unit that is not already being sold is covered by a protective stop. Policy if not possible:
        incident -> market exit of the unprotected quantity -> if that fails too: incident + HALT_NEW_ORDERS."""
        out: dict = {}
        book = self.tracker.book()
        for e in rows:
            rules = self.svc.rules[e.symbol]
            held = self._held(e.strategy_id, e.symbol, book)
            working = self.svc.open_order_for(e.strategy_id, e.symbol)
            stops = [o for o in working if o.type == OrderType.STOP_MARKET.value]
            # OCO exits share the stop's units: they do NOT reduce the protection need until they fill
            selling = sum(self._remaining(o) for o in working
                          if o.side == "sell" and o.type != OrderType.STOP_MARKET.value and not o.oco_with)
            need = max(held - selling, 0.0)
            covered = sum(self._remaining(o) for o in stops)
            if held <= 0 and not stops:
                continue
            linked = sum(self._remaining(o) for o in working if o.oco_with)
            if covered > need + rules.step_size / 2 and covered - linked > rules.step_size / 2:
                self._resize_stops(e, max(need, linked), now, "stop larger than the unsold position")
                out[e.strategy_id] = {"status": "stop_reduced", "need": need}
                continue
            short = rules.floor_qty(need - covered)
            if short < rules.min_qty or short * prices.get(e.symbol, 0.0) < rules.min_notional:
                out[e.strategy_id] = {"status": "protected" if short <= 0 else "residual_below_exchange_minimum",
                                      "held": held, "covered": covered, "selling": selling}
                continue
            closed = sum(1 for o in self.svc.orders(None, e.strategy_id)
                         if o.symbol == e.symbol and o.status not in WORKING)
            seq = max((f.venue_seq for f in self.tracker.fills(e.strategy_id)), default=0)
            stop = e.stop_level
            res: dict = {"held": held, "covered": covered, "short": short, "stop": stop}
            row = None
            if stop is not None:
                row = self.svc.submit(self._intent(e, "sell", short, stop), prices, MarketState(last_bar_close_time={}), now,
                                      decision_key=decision_key("protect", e.strategy_id, e.symbol, seq, closed),
                                      order_type=OrderType.STOP_MARKET, purpose="protective_stop",
                                      data_available_at=now, config_hash=e.config_hash)
                res["stop_status"] = row.status
            if row is not None and row.status in WORKING:
                res["status"] = "stop_topped_up"
                out[e.strategy_id] = res
                continue
            self.svc.log_event(now, "protection_failed", "incident", strategy_id=e.strategy_id, symbol=e.symbol,
                               unprotected_qty=short, stop=stop, reason=row.reason if row else "no stop level")
            if self.risk.kill.mode is Mode.CANCEL_AND_HALT:
                res["status"] = "UNPROTECTED"
                self.svc.log_event(now, "unprotected_position", "incident", strategy_id=e.strategy_id,
                                   symbol=e.symbol, qty=short, note="stop not accepted under CANCEL_AND_HALT")
                out[e.strategy_id] = res
                continue
            ex = self.svc.submit(self._intent(e, "sell", short, None), prices, MarketState(last_bar_close_time={}), now,
                                 decision_key=decision_key("unprotected_exit", e.strategy_id, e.symbol, seq, closed),
                                 purpose="unprotected_exit", decision_price=prices.get(e.symbol),
                                 data_available_at=now, config_hash=e.config_hash)
            res["exit_status"] = ex.status
            if ex.status in WORKING:
                res["status"] = "unprotected_exit_sent"
            else:
                res["status"] = "UNPROTECTED"
                self.svc.log_event(now, "unprotected_position", "incident", strategy_id=e.strategy_id,
                                   symbol=e.symbol, qty=short, exit_reason=ex.reason)
                if self.risk.kill.mode is Mode.NORMAL:
                    self.risk.kill.engage(Mode.HALT_NEW_ORDERS, "paper_engine",
                                          f"{e.strategy_id}: position could not be protected or exited")
            out[e.strategy_id] = res
        return out

    # ---- step ------------------------------------------------------------------------------------------------
    def _prices(self, frames: dict, book: dict) -> dict[str, float]:
        prices = {k[0]: float(df["close"].iloc[-1]) for k, df in frames.items() if len(df)}
        for s in list(book["positions"]) + [e.symbol for e in self.enrollments()]:
            if s not in prices:
                p = self.venue.last_price(s)
                if p:
                    prices[s] = p
        return prices

    def step(self, now: datetime | None = None) -> dict:
        now = now or datetime.now(UTC)
        mode = self.risk.kill.refresh() if hasattr(self.risk.kill, "refresh") else self.risk.kill.mode
        report: dict = {"ts": now.isoformat(), "simulated": True, "kill_switch": mode.value,
                        "enrollments": self.sync_enrollments(now), "frozen_mismatch": self.verify_frozen(now),
                        "decisions": {}, "no_trade": {}}
        report["sync"] = self.svc.sync(now)
        rows = [r for r in self.enrollments() if r.status == "ACTIVE" or abs(self._held(r.strategy_id, r.symbol)) > 0
                or self.svc.open_order_for(r.strategy_id, r.symbol)]
        frames: dict[tuple[str, str], pd.DataFrame] = {}
        for key in sorted({(r.symbol, r.timeframe) for r in rows}):
            try:
                frames[key] = self._bars(*key, now)
                if getattr(self.feed, "last_provider", None):
                    report.setdefault("data_provider", {})[f"{key[0]}:{key[1]}"] = self.feed.last_provider
            except FeedUnavailable as exc:
                self.svc.log_event(now, "feed_unavailable", "warning", symbol=key[0], timeframe=key[1], error=str(exc))
                report["no_trade"][f"{key[0]}:{key[1]}"] = f"market data unavailable: {exc}"
        # match venue on new forward bars (finest timeframe first)
        order = sorted(frames, key=lambda k: pd.Timedelta(TIMEFRAME_FREQ[k[1]]))
        for key in order:
            df = frames[key]
            starts = [_aware(r.forward_start) if r.last_bar_ts else r.period_start for r in rows
                      if (r.symbol, r.timeframe) == key]
            cursors = [_aware(r.last_bar_ts) for r in rows if (r.symbol, r.timeframe) == key and r.last_bar_ts]
            lo = max([min(starts)] + ([max(cursors) + pd.Timedelta(TIMEFRAME_FREQ[key[1]])] if cursors else []))
            new = df[df.index >= pd.Timestamp(lo)].iloc[: int(self.cfg["feed"]["max_catchup_bars"])]
            if len(df):   # first contact: reference price; nothing before `mark` is ever matched
                before = df[df.index < pd.Timestamp(lo)]
                ref = float((before if len(before) else df)["close"].iloc[-1])
                mark = pd.Timestamp(lo) if len(new) else df.index[-1] + pd.Timedelta(TIMEFRAME_FREQ[key[1]])
                self.venue.mark_price(key[0], mark.to_pydatetime(), ref)
            for ts, r in new.iterrows():
                self.venue.process_bar(self._bar(key[0], key[1], ts, r))
            if len(new):
                for r in rows:
                    if (r.symbol, r.timeframe) == key:
                        self._set(r.strategy_id, last_bar_ts=new.index[-1].to_pydatetime())
        report["sync_after_match"] = self.svc.sync(now)
        # an order of a deactivated strategy was live during the matched bars; it must not open a position later
        for r in rows:
            if r.status != "ACTIVE":
                for o in self.svc.open_order_for(r.strategy_id, r.symbol):
                    if o.side == "buy":
                        self.svc.cancel(o.client_order_id, now, f"enrolment {r.status}: no new positions")
        # emergency actions AFTER matching the bars that closed by `now` (orders and stops were live during those
        # bars; cancelling first would rewrite history). They need no new bar or signal: run on every step.
        mode = self.risk.kill.refresh() if hasattr(self.risk.kill, "refresh") else self.risk.kill.mode
        report["kill_switch"] = mode.value
        report["emergency"] = self.emergency(mode, now, self._prices(frames, self.tracker.book()))
        book = self.tracker.book()
        prices = self._prices(frames, book)
        if any(s not in prices for s in book["positions"]):
            report["no_trade"]["portfolio"] = "missing price for a held symbol (fail closed)"
            self.svc.log_event(now, "missing_price", "incident", positions=book["positions"])
            report["reconciliation"] = self.svc.reconcile(now, self.cfg["quote_asset"])
            self.svc.log_event(now, "paper_step", report=jsonable(report))
            return report
        mode = self.risk.kill.refresh() if hasattr(self.risk.kill, "refresh") else self.risk.kill.mode
        self._cancel_stale(now, rows)
        report["protection"] = self.ensure_protection(rows, prices, now)    # also under CANCEL_AND_HALT (policy)
        # weights (portfolio management)
        active = [r for r in rows if r.status == "ACTIVE" and (r.symbol, r.timeframe) in frames]
        vols = {}
        for r in active:
            c = frames[(r.symbol, r.timeframe)]["close"]
            n = int(self.cfg["allocation"]["vol_lookback_bars"])
            lr = np.log(c).diff().iloc[-n:]
            ppy = pd.Timedelta("365D") / pd.Timedelta(TIMEFRAME_FREQ[r.timeframe])
            vols[r.strategy_id] = float(lr.std() * np.sqrt(ppy)) if len(lr.dropna()) > 5 else float("nan")
        weights, report["allocation"] = self._weights(active, frames, vols)
        # decisions (none under FLATTEN / CANCEL_AND_HALT: the emergency path owns those)
        for r in rows:
            key = (r.symbol, r.timeframe)
            if mode in (Mode.FLATTEN, Mode.CANCEL_AND_HALT):
                report["no_trade"][r.strategy_id] = f"kill switch {mode.value}"
                continue
            if key not in frames or not len(frames[key]):
                report["no_trade"][r.strategy_id] = "no market data"
                continue
            report["decisions"][r.strategy_id] = self._decide(r, frames[key], weights.get(r.strategy_id, 0.0),
                                                              now, prices)
        report["protection_after"] = self.ensure_protection(self.enrollments(), prices, now)   # re-protect
        report["snapshot"] = self.tracker.snapshot(now, prices)
        report["reconciliation"] = self.svc.reconcile(now, self.cfg["quote_asset"])
        self.svc.log_event(now, "paper_step", report=jsonable(report))
        return report

    def _weights(self, active: list[PaperEnrollmentRow], frames: dict, vols: dict[str, float]) -> tuple[dict, dict]:
        """Portfolio management: risk-budget optimisation with staged challengers (config/portfolio.yaml); the
        previous inverse-volatility allocation when configured. An unreadable policy or contest table fails safe:
        inverse volatility, and every strategy that might be a challenger is treated as staged."""
        symbols = {r.strategy_id: r.symbol for r in active}
        if self.cfg["allocation"].get("method", "inverse_volatility") != "risk_budget":
            return inverse_vol_weights(vols, symbols, self.risk.limits), {"method_used": "inverse_volatility"}
        from ..portfolio.champion_challenger import staged_strategies
        from ..portfolio.optimizer import CONSERVATIVE_STAGE_FRACTION, PortfolioPolicy, optimise
        try:
            staged = staged_strategies(self.sf, symbols)
        except Exception as exc:  # noqa: BLE001 - contest table missing/unreadable
            log.warning("contest state unreadable, allocation falls back: %s", exc)
            staged = None
        try:
            policy = PortfolioPolicy(**load_yaml(self.config_dir / "portfolio.yaml"))
        except Exception as exc:  # noqa: BLE001 - unreadable policy
            log.warning("portfolio policy unreadable, allocation falls back: %s", exc)
            policy = None
        if policy is None or staged is None:
            w = inverse_vol_weights(vols, symbols, self.risk.limits)
            # cannot tell champions from challengers: nobody gets more than a stage; known challengers stay staged
            w = {k: x * CONSERVATIVE_STAGE_FRACTION if staged is None or k in staged else x for k, x in w.items()}
            return w, {"method_used": "inverse_volatility", "fallback_reason":
                       "portfolio policy unreadable" if policy is None else "contest state unreadable"}
        closes: dict[str, pd.Series] = {}
        for (sym, _tf), df in frames.items():   # per symbol the frame covering the most days; closed bars only
            if sym in symbols.values() and len(df):
                if sym not in closes or df.index[-1] - df.index[0] > closes[sym].index[-1] - closes[sym].index[0]:
                    closes[sym] = df["close"]
        return optimise(closes, vols, symbols, self.risk.limits, policy, staged)

    def _cancel_stale(self, now: datetime, rows: list[PaperEnrollmentRow]) -> None:
        tf = {r.strategy_id: r.timeframe for r in rows}
        for o in self.svc.orders({"NEW", "PARTIALLY_FILLED"}):
            if o.type == OrderType.STOP_MARKET.value or o.strategy_id not in tf or o.purpose != "rebalance":
                continue
            age = now - _aware(o.decision_ts)
            if age > int(self.cfg["execution"]["max_order_age_bars"]) * pd.Timedelta(TIMEFRAME_FREQ[tf[o.strategy_id]]):
                self.svc.cancel(o.client_order_id, now, "stale remainder (max_order_age_bars)")

    def _decide(self, r: PaperEnrollmentRow, df: pd.DataFrame, weight: float, now: datetime,
                prices: dict[str, float]) -> dict:
        bar_ts = df.index[-1]
        close_time = bar_ts + pd.Timedelta(TIMEFRAME_FREQ[r.timeframe])
        if r.last_decision_ts is not None and pd.Timestamp(_aware(r.last_decision_ts)) >= bar_ts:
            return {"action": "none", "reason": "no new closed bar since last decision"}
        age = (pd.Timestamp(now) - close_time).total_seconds()
        max_age = self.risk.limits.max_data_age_seconds.get(r.timeframe)
        held = self._held(r.strategy_id, r.symbol)
        price = float(df["close"].iloc[-1])
        stale = max_age is None or age > max_age
        if stale and held <= 0:
            d = {"action": "NO_TRADE", "reason": f"stale data: last bar closed {age:.0f}s ago (max {max_age}s)",
                 "bar": str(bar_ts)}
            self._set(r.strategy_id, last_decision=jsonable(d))
            return d
        strat = ComposedStrategy(StrategySpec(**r.spec), **r.params)
        exposure = float(strat.target_exposure(df).iloc[-1])
        if r.status != "ACTIVE":
            exposure = 0.0
        px = {**prices, r.symbol: price}
        pstate = self.tracker.state(px, now)
        mstate = MarketState(last_bar_close_time={r.symbol: close_time.to_pydatetime()})
        a = atr(df, int(self.cfg["sizing"]["protective_stop"]["atr_period"])).iloc[-1]
        stop = price - float(self.cfg["sizing"]["protective_stop"]["atr_mult"]) * float(a) if np.isfinite(a) else None
        capital = pstate.equity * weight
        desired = exposure * capital / price if price > 0 else 0.0
        if stop is not None and 0 < stop < price:
            desired = min(desired, self.risk.max_quantity_for_risk(price, stop, pstate.equity))
            stop = self.svc.rules[r.symbol].round_price(stop)
        else:
            desired = 0.0 if desired > held else desired
        working = [o for o in self.svc.open_order_for(r.strategy_id, r.symbol)
                   if o.type != OrderType.STOP_MARKET.value]
        if working:
            if desired == 0 and any(o.side == "buy" for o in working):
                for o in working:
                    if o.side == "buy":
                        self.svc.cancel(o.client_order_id, now, "target exposure dropped to zero")
            d0 = {"bar": str(bar_ts), "action": "wait", "reason": "previous order still working",
                  "working": [o.client_order_id for o in working]}
            self._set(r.strategy_id, last_decision_ts=bar_ts.to_pydatetime(), last_decision=jsonable(d0))
            return d0
        delta = desired - held
        thr = float(self.cfg["sizing"]["rebalance_threshold"]) * max(capital, 1e-9)
        d = {"bar": str(bar_ts), "price": price, "exposure": exposure, "weight": weight, "held": held,
             "desired": desired, "stop": stop, "data_age_s": age}
        if abs(delta) * price < thr and not (desired == 0 and held > 0):
            d.update(action="hold", reason="change below rebalance threshold")
        else:
            side = "buy" if delta > 0 else "sell"
            qty = delta if delta > 0 else min(held, -delta if desired > 0 else held)
            rules = self.svc.rules[r.symbol]
            qty = rules.floor_qty(qty)   # the venue only accepts whole lot steps: size the stop resize to match
            if side == "sell" and (qty < rules.min_qty or qty * price < rules.min_notional):
                d.update(action="hold", reason="residual below the exchange minimum (dust): cannot be sold")
                self._set(r.strategy_id, last_decision_ts=bar_ts.to_pydatetime(), weight=weight,
                          last_decision=jsonable(d))
                return d
            dk = decision_key("rebalance", r.strategy_id, r.config_hash, r.symbol, bar_ts.isoformat(), side)
            if side == "sell":       # OCO exit(s): the stop keeps protecting until the exit is confirmed filled
                rows = self._submit_exit(r, qty, px, now, ("rebalance", r.strategy_id, r.config_hash, r.symbol,
                                                           bar_ts.isoformat(), side),
                                         purpose="rebalance", decision_price=price,
                                         market_event_ts=close_time.to_pydatetime(), mstate=mstate)
                ok = [x for x in rows if x.status in WORKING or x.status == "FILLED"]
                d.update(action="sell" if ok else "deferred", qty=qty,
                         orders=[(x.client_order_id, x.status, x.reason) for x in rows],
                         reason=None if ok else "exit not accepted; position stays protected, retried next bar")
                if not ok:
                    self.svc.log_event(now, "sell_deferred", "warning", strategy_id=r.strategy_id, qty=qty)
                    self._set(r.strategy_id, last_decision=jsonable(d))   # no last_decision_ts: retried next step
                    return d
                self._set(r.strategy_id, last_decision_ts=bar_ts.to_pydatetime(), weight=weight,
                          last_decision=jsonable(d))
                return d
            row = self.svc.submit(self._intent(r, side, qty, stop if side == "buy" else None), px, mstate, now,
                                  decision_key=dk, purpose="rebalance", decision_price=price,
                                  market_event_ts=close_time.to_pydatetime(), data_available_at=now,
                                  attached_stop_price=stop if side == "buy" else None, config_hash=r.config_hash,
                                  authorize=self._authorizer(r) if side == "buy" else None)
            d.update(action=side, qty=qty, client_order_id=row.client_order_id, generation=row.generation,
                     status=row.status, reason=row.reason)
            if side == "buy" and row.status in WORKING:
                self._set(r.strategy_id, stop_level=stop)
        self._set(r.strategy_id, last_decision_ts=bar_ts.to_pydatetime(), weight=weight, last_decision=jsonable(d))
        return d
