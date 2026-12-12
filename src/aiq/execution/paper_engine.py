"""Paper Trading Engine: runs PAPER_TRADING strategies forward on new market data against the simulated venue.

One `step(now)` (scheduled, idempotent, restart-safe):
 1. refresh the durable kill switch; enrol new PAPER_TRADING strategies (frozen config) and retire others;
 2. pull fills / refresh orders from the venue (execution service sync);
 3. per (symbol, timeframe): fetch CLOSED bars; match the venue on bars after the cursor (orders decided at a
    bar's close fill no earlier than the next bar's open); keep protective stops in place; cancel stale remainders;
 4. decide target exposure at the latest bar close -> sized order intent (allocation x exposure, capped by the
    risk-per-trade limit with an ATR protective stop) -> RiskEngine -> venue;
 5. snapshot the portfolio, reconcile with the venue, write an audit event.

Forward-only: an enrolment's `forward_start` is the first bar opening after enrolment. No bar before it is ever
matched, evaluated or reported; earlier bars are indicator warm-up only. Missing or stale data -> NO TRADE.
Every number this engine produces is SIMULATED paper trading on real market data.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime

import numpy as np
import pandas as pd
from sqlalchemy import JSON, DateTime, Float, String, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..market_data.live_feed import BarFeed, FeedUnavailable
from ..market_data.models import TIMEFRAME_FREQ
from ..portfolio.allocator import inverse_vol_weights
from ..registry.db import Base, Registry, StrategyRow, utcnow
from ..registry.lifecycle import State
from ..research.loop import CandidateRow
from ..research.spec import ComposedStrategy, StrategySpec
from ..risk.engine import MarketState, Mode, OrderIntent
from ..strategies.indicators import atr
from .models import Bar, OrderType, client_order_id
from .service import ExecutionService, jsonable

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


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)


def next_bar_open(now: datetime, timeframe: str) -> datetime:
    freq = pd.Timedelta(TIMEFRAME_FREQ[timeframe])
    t = pd.Timestamp(now)
    floor = t.floor(freq)
    return (floor if floor == t else floor + freq).to_pydatetime()


class PaperTradingEngine:
    def __init__(self, sf: sessionmaker[Session], registry: Registry, service: ExecutionService, feed: BarFeed,
                 cfg: dict, *, research_cfg: dict | None = None):
        self.sf, self.reg, self.svc, self.feed, self.cfg = sf, registry, service, feed, cfg
        self.venue, self.risk, self.tracker = service.venue, service.risk, service.tracker
        self.account = cfg["account"]
        self.rcfg = research_cfg or {}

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
        self.svc.log_event(now, "paper_enrolled", strategy_id=strategy_id, config_hash=row.config_hash,
                           forward_start=row.forward_start.isoformat())
        return row

    def enrollments(self, statuses: set[str] | None = None) -> list[PaperEnrollmentRow]:
        with self.sf() as s:
            q = select(PaperEnrollmentRow).where(PaperEnrollmentRow.account == self.account)
            rows = list(s.scalars(q.order_by(PaperEnrollmentRow.enrolled_at)))
        return [r for r in rows if statuses is None or r.status in statuses]

    def _set(self, sid: str, **fields) -> None:
        with self.sf.begin() as s:
            row = s.get(PaperEnrollmentRow, sid)
            for k, v in fields.items():
                setattr(row, k, v)

    def sync_enrollments(self, now: datetime) -> dict:
        """Enrol PAPER_TRADING strategies produced by the research loop; mirror registry state changes."""
        enrolled = {r.strategy_id: r for r in self.enrollments()}
        out = {"enrolled": [], "deactivated": []}
        with self.sf() as s:
            paper = list(s.scalars(select(StrategyRow).where(StrategyRow.state == State.PAPER_TRADING.value)))
            states = {r.id: r.state for r in s.scalars(select(StrategyRow).where(
                StrategyRow.id.in_(list(enrolled) or [""])))}
            cands = {c.strategy_id: c for c in s.scalars(select(CandidateRow).where(
                CandidateRow.strategy_id.in_([p.id for p in paper] or [""])))}
        for p in paper:
            if p.id in enrolled:
                continue
            c = cands.get(p.id)
            if c is None or not c.metrics or "params" not in c.metrics:
                self.svc.log_event(now, "enrol_skipped", "warning", strategy_id=p.id,
                                   reason="no frozen spec/params found for PAPER_TRADING strategy")
                continue
            self.enrol(p.id, c.spec, c.metrics["params"], now, c.metrics.get("oos_max_drawdown"))
            out["enrolled"].append(p.id)
        for sid, row in enrolled.items():
            st = states.get(sid)
            if row.status == "ACTIVE" and st != State.PAPER_TRADING.value:
                self._set(sid, status=st or "MISSING", status_reason=f"registry state {st}")
                out["deactivated"].append(sid)
        return out

    # ---- helpers ---------------------------------------------------------------------------------------------
    def _bars(self, symbol: str, timeframe: str, now: datetime) -> pd.DataFrame:
        lb = int(self.cfg["feed"]["lookback_bars"].get(timeframe, 1000))
        return self.feed.closed_bars(symbol, timeframe, now, lb)

    @staticmethod
    def _bar(symbol: str, timeframe: str, ts: pd.Timestamp, r) -> Bar:
        return Bar(symbol=symbol, timeframe=timeframe, ts=ts.to_pydatetime(),
                   close_time=(ts + pd.Timedelta(TIMEFRAME_FREQ[timeframe])).to_pydatetime(), open=r["open"],
                   high=r["high"], low=r["low"], close=r["close"], quote_volume=r["quote_volume"])

    def _held(self, sid: str, symbol: str) -> float:
        return self.tracker.book()["strategy_positions"].get(sid, {}).get(symbol, 0.0)

    def _intent(self, e: PaperEnrollmentRow, side: str, qty: float, coid: str, stop: float | None) -> OrderIntent:
        return OrderIntent(client_order_id=coid, strategy_id=e.strategy_id, strategy_version=e.version,
                           environment="paper", symbol=e.symbol, side=side, quantity=qty, stop_price=stop,
                           timeframe=e.timeframe)

    # ---- step ------------------------------------------------------------------------------------------------
    def step(self, now: datetime | None = None) -> dict:
        now = now or datetime.now(UTC)
        mode = self.risk.kill.refresh() if hasattr(self.risk.kill, "refresh") else self.risk.kill.mode
        report: dict = {"ts": now.isoformat(), "simulated": True, "kill_switch": mode.value,
                        "enrollments": self.sync_enrollments(now), "decisions": {}, "no_trade": {}}
        report["sync"] = self.svc.sync(now)
        if mode is Mode.CANCEL_AND_HALT:
            report["canceled"] = self.svc.cancel_all(now, "kill switch CANCEL_AND_HALT")
        elif mode is Mode.FLATTEN:   # keep risk-reducing orders working, drop everything that adds risk
            report["canceled"] = sum(self.svc.cancel(o.client_order_id, now, "kill switch FLATTEN").status == "CANCELED"
                                     for o in self.svc.orders({"NEW", "PARTIALLY_FILLED", "SUBMIT_UNKNOWN"})
                                     if o.side == "buy")
        rows = [r for r in self.enrollments() if r.status == "ACTIVE" or abs(self._held(r.strategy_id, r.symbol)) > 0]
        frames: dict[tuple[str, str], pd.DataFrame] = {}
        for key in sorted({(r.symbol, r.timeframe) for r in rows}):
            try:
                frames[key] = self._bars(*key, now)
            except FeedUnavailable as exc:
                self.svc.log_event(now, "feed_unavailable", "warning", symbol=key[0], timeframe=key[1], error=str(exc))
                report["no_trade"][f"{key[0]}:{key[1]}"] = f"market data unavailable: {exc}"
        # 3. match venue on new forward bars (finest timeframe first)
        order = sorted(frames, key=lambda k: pd.Timedelta(TIMEFRAME_FREQ[k[1]]))
        for key in order:
            df = frames[key]
            starts = [_aware(r.forward_start) for r in rows if (r.symbol, r.timeframe) == key]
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
        prices = {k[0]: float(df["close"].iloc[-1]) for k, df in frames.items() if len(df)}
        book = self.tracker.book()
        missing = [s for s in book["positions"] if s not in prices]
        for s in missing:
            p = self.venue.last_price(s)
            if p:
                prices[s] = p
        if any(s not in prices for s in book["positions"]):
            report["no_trade"]["portfolio"] = "missing price for a held symbol (fail closed)"
            report["reconciliation"] = self.svc.reconcile(now, self.cfg["quote_asset"])
            self.svc.log_event(now, "paper_step", report=report)
            return report
        # weights (portfolio management)
        active = [r for r in rows if r.status == "ACTIVE" and (r.symbol, r.timeframe) in frames]
        vols = {}
        for r in active:
            c = frames[(r.symbol, r.timeframe)]["close"]
            n = int(self.cfg["allocation"]["vol_lookback_bars"])
            lr = np.log(c).diff().iloc[-n:]
            ppy = pd.Timedelta("365D") / pd.Timedelta(TIMEFRAME_FREQ[r.timeframe])
            vols[r.strategy_id] = float(lr.std() * np.sqrt(ppy)) if len(lr.dropna()) > 5 else float("nan")
        weights = inverse_vol_weights(vols, {r.strategy_id: r.symbol for r in active}, self.risk.limits)
        pstate = self.tracker.state(prices, now)
        mstate = MarketState(last_bar_close_time={
            k[0]: (df.index[-1] + pd.Timedelta(TIMEFRAME_FREQ[k[1]])).to_pydatetime()
            for k, df in frames.items() if len(df)})
        # 3b. hygiene: stale remainders, protective stops
        self._cancel_stale(now, rows)
        for r in rows:
            if (r.symbol, r.timeframe) in frames:
                self._ensure_stop(r, now, pstate, mstate, frames[(r.symbol, r.timeframe)].index[-1])
        # 4. decisions
        for r in rows:
            key = (r.symbol, r.timeframe)
            if key not in frames or not len(frames[key]):
                report["no_trade"][r.strategy_id] = "no market data"
                continue
            report["decisions"][r.strategy_id] = self._decide(r, frames[key], weights.get(r.strategy_id, 0.0),
                                                              now, mode)
        report["snapshot"] = self.tracker.snapshot(now, prices)
        report["reconciliation"] = self.svc.reconcile(now, self.cfg["quote_asset"])
        self.svc.log_event(now, "paper_step", report=jsonable(report))
        return report

    def _cancel_stale(self, now: datetime, rows: list[PaperEnrollmentRow]) -> None:
        tf = {r.strategy_id: r.timeframe for r in rows}
        for o in self.svc.orders({"NEW", "PARTIALLY_FILLED"}):
            if o.type == OrderType.STOP_MARKET.value or o.strategy_id not in tf:
                continue
            age = now - _aware(o.decision_ts)
            if age > int(self.cfg["execution"]["max_order_age_bars"]) * pd.Timedelta(TIMEFRAME_FREQ[tf[o.strategy_id]]):
                self.svc.cancel(o.client_order_id, now, "stale remainder (max_order_age_bars)")

    def _ensure_stop(self, r: PaperEnrollmentRow, now: datetime, pstate, mstate, bar_ts: pd.Timestamp) -> None:
        held = self._held(r.strategy_id, r.symbol)
        stops = self.svc.open_order_for(r.strategy_id, r.symbol, OrderType.STOP_MARKET.value)
        covered = sum(o.quantity - o.filled_qty for o in stops)
        selling = sum(o.quantity - o.filled_qty for o in self.svc.open_order_for(r.strategy_id, r.symbol)
                      if o.side == "sell" and o.type != OrderType.STOP_MARKET.value)
        held -= selling
        if held <= 0 or r.stop_level is None:
            for o in stops:
                self.svc.cancel(o.client_order_id, now, "no position to protect")
            return
        rules = self.svc.rules[r.symbol]
        if abs(covered - rules.floor_qty(held)) < rules.step_size / 2:
            return
        for o in stops:
            self.svc.cancel(o.client_order_id, now, "resize protective stop")
        qty = rules.floor_qty(held)
        if qty < rules.min_qty:
            return
        coid = client_order_id(self.account, r.strategy_id, r.config_hash, r.symbol, bar_ts.isoformat(), "stop", qty)
        self.svc.submit(self._intent(r, "sell", qty, coid, r.stop_level), pstate, mstate, now,
                        order_type=OrderType.STOP_MARKET, purpose="protective_stop")

    def _decide(self, r: PaperEnrollmentRow, df: pd.DataFrame, weight: float, now: datetime, mode: Mode) -> dict:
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
        if r.status != "ACTIVE" or mode is Mode.FLATTEN:
            exposure = 0.0
        pstate = self.tracker.state({**{s: self.venue.last_price(s) or price for s in self.tracker.book()["positions"]},
                                     r.symbol: price}, now)
        mstate = MarketState(last_bar_close_time={r.symbol: close_time.to_pydatetime()})
        a = atr(df, int(self.cfg["sizing"]["protective_stop"]["atr_period"])).iloc[-1]
        stop = price - float(self.cfg["sizing"]["protective_stop"]["atr_mult"]) * float(a) if np.isfinite(a) else None
        capital = pstate.equity * weight
        desired = exposure * capital / price if price > 0 else 0.0
        if stop is not None and 0 < stop < price:
            desired = min(desired, self.risk.max_quantity_for_risk(price, stop, pstate.equity))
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
            if side == "sell":
                for o in self.svc.open_order_for(r.strategy_id, r.symbol, OrderType.STOP_MARKET.value):
                    self.svc.cancel(o.client_order_id, now, "free position for strategy sell")
            coid = client_order_id(self.account, r.strategy_id, r.config_hash, r.symbol, bar_ts.isoformat(), side)
            row = self.svc.submit(self._intent(r, side, qty, coid, stop if side == "buy" else None), pstate, mstate,
                                  now, purpose="rebalance", decision_price=price)
            d.update(action=side, qty=qty, client_order_id=coid, status=row.status, reason=row.reason)
            if side == "buy" and row.status not in ("RISK_REJECTED", "PRECHECK_REJECTED", "REJECTED"):
                self._set(r.strategy_id, stop_level=self.svc.rules[r.symbol].round_price(stop))
        self._set(r.strategy_id, last_decision_ts=bar_ts.to_pydatetime(), weight=weight, last_decision=jsonable(d))
        return d
