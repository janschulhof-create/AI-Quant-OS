"""Champion–Challenger (§26): newly validated strategies compete against the slot's paper champion through
independent forward testing, under a protocol frozen when the contest opens.

A slot is one symbol. Its champion is the paper strategy of record (`research.loop.ChampionRow`). A challenger that
passed every research gate, the deterministic promotion gate and the one-time holdout confirmation enters paper
trading NEXT TO the champion; the champion is not replaced on historical evidence any more. A contest is opened
with a frozen protocol (start = first bar after opening, scheduled end, test, alpha, sample minima). Both frozen
configurations are run on the SAME post-start bars; the paired daily return differences are tested ONCE, at the
scheduled end:

- one-sided test of mean(challenger - champion) > 0 with a Newey–West (HAC) standard error (dependence-aware), at
  the contest's fixed alpha; sample minima on days and on the autocorrelation-adjusted effective sample size;
- the challenger's forward drawdown may not be worse than the champion's (at least `drawdown_floor`) times
  `max_drawdown_multiple`, so a nearly flat champion does not make every invested challenger fail;
- the challenger's own prospective validation must not have failed or been terminated.

Verdicts: CHALLENGER_WINS (champion RETIRED, challenger becomes champion), CHAMPION_RETAINED or
INSUFFICIENT_EVIDENCE (challenger RETIRED), INVALIDATED_MODIFIED (a frozen configuration no longer reproduces its
hash: challenger RETIRED, champion keeps the slot), ABORTED (a contestant left paper trading early: the one that
left is RETIRED; the one still in paper trading holds the slot WITHOUT a contest win, exactly as a first champion
does when a slot is empty; it has passed the same research gates, promotion gate and holdout confirmation). A
window is never extended or shortened because of observed performance; there is no early success. A decision is
taken only while the paper kill switch is NORMAL (otherwise OPERATIONAL_HOLD, then INSUFFICIENT_EVIDENCE after the
grace period). Evaluation errors are recorded as attempts; a contest still failing after the grace period ends as
INSUFFICIENT_EVIDENCE, so no slot is blocked forever. Contests and decisions are
append-only. No decision here can move a strategy to a live state or change capital, limits or permissions:
the only lifecycle targets used are RETIRED, by the performance auditor.
"""
from __future__ import annotations

import json
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field
from scipy import stats
from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from ..backtesting.costs import CostModel, ExecutionConstraints
from ..backtesting.engine import run_backtest
from ..backtesting.metrics import max_drawdown
from ..config import load_yaml
from ..execution.locks import lock
from ..market_data.models import TIMEFRAME_FREQ
from ..registry.db import Base, Registry, StrategyRow, utcnow
from ..registry.lifecycle import Actor, State
from ..validation.forward import data_integrity

OPEN = "OPEN"
CHALLENGER_WINS, CHAMPION_RETAINED = "CHALLENGER_WINS", "CHAMPION_RETAINED"
INSUFFICIENT, ABORTED, DATA_INCOMPLETE, NOT_DUE = "INSUFFICIENT_EVIDENCE", "ABORTED", "DATA_INCOMPLETE", "NOT_DUE"
INVALIDATED, ERROR, OPERATIONAL_HOLD = "INVALIDATED_MODIFIED", "ERROR", "OPERATIONAL_HOLD"
FINAL = (CHALLENGER_WINS, CHAMPION_RETAINED, INSUFFICIENT, ABORTED, INVALIDATED)
WARMUP_BARS = 1000      # causal indicator warm-up loaded before the contest start


class ModifiedConfiguration(PermissionError):
    """A frozen contestant no longer reproduces its configuration hash (code or configuration changed)."""
LIVE_STATES = {State.LIVE_CANDIDATE.value, State.LIVE_APPROVED.value, State.ACTIVE.value}


class ContestProtocol(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    contest_days: int = Field(ge=30, le=365)
    alpha: float = Field(gt=0, le=0.10)
    min_overlap_days: int = Field(ge=20)
    min_effective_observations: int = Field(ge=10)
    max_drawdown_multiple: float = Field(ge=1.0, le=2.0)
    drawdown_floor: float = Field(gt=0, le=0.25)
    incomplete_grace_days: int = Field(ge=0, le=30)


class ContestRow(Base):
    """A contest's frozen protocol and both frozen configurations (immutable once opened)."""
    __tablename__ = "champion_challenger_contests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slot: Mapped[str] = mapped_column(String(32), index=True)
    champion_id: Mapped[str] = mapped_column(String(64))
    challenger_id: Mapped[str] = mapped_column(String(64))
    champion: Mapped[dict] = mapped_column(JSON)       # {spec, params, config_hash, timeframe}
    challenger: Mapped[dict] = mapped_column(JSON)
    protocol: Mapped[dict] = mapped_column(JSON)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    scheduled_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ContestDecisionRow(Base):
    """Every evaluation attempt (NOT_DUE / DATA_INCOMPLETE) and the one final verdict of a contest."""
    __tablename__ = "champion_challenger_decisions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    contest_id: Mapped[int] = mapped_column(ForeignKey("champion_challenger_contests.id"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    status: Mapped[str] = mapped_column(String(32))
    final: Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)  # = contest_id for the verdict
    p_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


@event.listens_for(ContestRow, "before_update")
@event.listens_for(ContestRow, "before_delete")
@event.listens_for(ContestDecisionRow, "before_update")
@event.listens_for(ContestDecisionRow, "before_delete")
def _append_only(*_):
    raise PermissionError("champion-challenger records are append-only")


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def next_bar_open(now: datetime, timeframe: str) -> datetime:
    freq = pd.Timedelta(TIMEFRAME_FREQ[timeframe])
    return pd.Timestamp(now).ceil(freq).to_pydatetime()


def newey_west_se(d: np.ndarray, lag: int | None = None) -> float:
    """HAC (Bartlett kernel) standard error of the mean of `d`."""
    n = len(d)
    if n < 3:
        return float("nan")
    lag = int(math.floor(4 * (n / 100.0) ** (2 / 9))) if lag is None else lag
    x = d - d.mean()
    s = float(x @ x) / n
    for k in range(1, min(lag, n - 1) + 1):
        s += 2 * (1 - k / (lag + 1)) * float(x[k:] @ x[:-k]) / n
    return math.sqrt(max(s, 0.0) / n)


def effective_n(d: np.ndarray) -> float:
    from ..validation.prospective import effective_sample_size
    return float(effective_sample_size(d))


def daily_returns(returns: pd.Series) -> pd.Series:
    """Compound per-bar returns to UTC calendar days, so contestants on different timeframes are compared on one grid."""
    return (1 + returns).groupby(returns.index.floor("1D")).prod() - 1


def challengers_in_contest(sf) -> set[str]:
    """Strategy ids that are challengers in a contest without a final verdict (staged capital). A deployment
    without the contest tables has no contests."""
    from sqlalchemy import inspect
    if not inspect(sf.kw["bind"]).has_table(ContestRow.__tablename__):
        return set()
    with sf() as s:
        final = set(s.scalars(select(ContestDecisionRow.contest_id).where(ContestDecisionRow.final.is_not(None))))
        return {c.challenger_id for c in s.scalars(select(ContestRow)) if c.id not in final}


def staged_strategies(sf, symbols: dict[str, str]) -> set[str]:
    """Strategies that trade with staged capital: challengers in an undecided contest, and any strategy that is not
    the champion of a slot that has one (e.g. promoted but its contest not opened yet). symbols: sid -> slot."""
    from ..research.loop import ChampionRow
    staged = challengers_in_contest(sf)
    with sf() as s:
        for sid, slot in symbols.items():
            row = s.get(ChampionRow, slot)
            if row is not None and row.strategy_id != sid:
                staged.add(sid)
    return staged


class ChampionChallenger:
    def __init__(self, registry: Registry, config_dir: Path, costs: CostModel, *, initial_cash: float = 100_000.0,
                 bars: Callable[[str, str, datetime, int], pd.DataFrame] | None = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 kill_switch_mode: Callable[[], str] | None = None):
        self.reg, self.sf, self.config_dir, self.costs = registry, registry.sf, config_dir, costs
        self.initial_cash, self.bars, self.clock = initial_cash, bars, clock
        self.kill_switch_mode = kill_switch_mode   # () -> "NORMAL" | ...; None = unreadable -> no decision (hold)
        from ..registry.db import install_append_only
        from ..validation import prospective as pv  # contests read the challenger's prospective verdict
        Base.metadata.create_all(self.sf.kw["bind"], tables=[
            ContestRow.__table__, ContestDecisionRow.__table__, pv.ProspectiveRegistrationRow.__table__,
            pv.ProspectiveDecisionRow.__table__, pv.ProspectiveObservationRow.__table__])
        install_append_only(self.sf.kw["bind"], ["champion_challenger_contests", "champion_challenger_decisions"])

    def enrolled_config(self, sid: str) -> dict | None:
        """The configuration the paper engine froze at enrolment (configuration only, never paper results)."""
        from ..execution.paper_engine import PaperEnrollmentRow
        try:
            with self.sf() as s:
                e = s.get(PaperEnrollmentRow, sid)
                return None if e is None else {"spec": e.spec, "params": e.params, "config_hash": e.config_hash}
        except Exception:  # noqa: BLE001 - paper tables not created in this deployment yet
            return None

    def protocol(self) -> ContestProtocol:
        return ContestProtocol(**load_yaml(self.config_dir / "champion_challenger.yaml"))

    # ---- contests --------------------------------------------------------------------------------------------
    def open_contest(self, slot: str) -> ContestRow | None:
        with self.sf() as s:
            for c in s.scalars(select(ContestRow).where(ContestRow.slot == slot)):
                if self._final(s, c.id) is None:
                    return c
        return None

    def open(self, slot: str, champion: dict, challenger: dict) -> ContestRow:
        """Freeze a contest. `champion` / `challenger`: {strategy_id, spec, params, config_hash}."""
        proto = self.protocol()
        now = self.clock()
        tfs = [champion["spec"]["timeframe"], challenger["spec"]["timeframe"]]
        start = max(next_bar_open(now, tf) for tf in tfs)
        start = pd.Timestamp(start).ceil("1D").to_pydatetime()         # whole UTC days on the common grid
        from ..research.spec import ComposedStrategy, StrategySpec
        frozen = {k: {"spec": v["spec"], "params": v["params"], "config_hash": v["config_hash"],
                      "oos_sharpe": v.get("oos_sharpe"),
                      "running_hash": ComposedStrategy(StrategySpec(**v["spec"]), **v["params"]).config_hash()}
                  for k, v in (("champion", champion), ("challenger", challenger))}
        with self.sf.begin() as s:
            lock(s, f"champion_challenger:{slot}")
            for c in s.scalars(select(ContestRow).where(ContestRow.slot == slot)):
                if self._final(s, c.id) is None:
                    raise PermissionError(f"slot {slot} already has an open contest #{c.id}")
            row = ContestRow(slot=slot, champion_id=champion["strategy_id"], challenger_id=challenger["strategy_id"],
                             champion=frozen["champion"], challenger=frozen["challenger"],
                             protocol=proto.model_dump(), opened_at=now, start=start,
                             scheduled_end=start + timedelta(days=proto.contest_days))
            s.add(row)
            s.flush()
            s.expunge(row)
        return row

    def contests(self, slot: str | None = None) -> list[dict]:
        with self.sf() as s:
            q = select(ContestRow).order_by(ContestRow.id)
            if slot:
                q = q.where(ContestRow.slot == slot)
            out = []
            for c in s.scalars(q):
                decs = list(s.scalars(select(ContestDecisionRow).where(ContestDecisionRow.contest_id == c.id)
                                      .order_by(ContestDecisionRow.id)))
                out.append({"id": c.id, "slot": c.slot, "champion": c.champion_id, "challenger": c.challenger_id,
                            "start": str(c.start), "scheduled_end": str(c.scheduled_end), "protocol": c.protocol,
                            "status": self._final(s, c.id) or OPEN,
                            "attempts": [{"ts": str(d.ts), "status": d.status, "p_value": d.p_value, **d.detail}
                                         for d in decs]})
        return out

    @staticmethod
    def _final(s, contest_id: int) -> str | None:
        d = s.scalar(select(ContestDecisionRow).where(ContestDecisionRow.contest_id == contest_id,
                                                      ContestDecisionRow.final.is_not(None)))
        return d.status if d is not None else None

    def _record(self, c: ContestRow, status: str, detail: dict, p: float | None = None) -> str:
        """Append an attempt or the final verdict; a verdict recorded concurrently wins."""
        detail = json.loads(json.dumps(detail, default=str))
        try:
            with self.sf.begin() as s:
                lock(s, f"champion_challenger:{c.slot}")
                prior = self._final(s, c.id)
                if prior is not None:
                    return prior
                s.add(ContestDecisionRow(contest_id=c.id, ts=self.clock(), status=status, p_value=p, detail=detail,
                                         final=c.id if status in FINAL else None))
        except IntegrityError:
            with self.sf() as s:
                return self._final(s, c.id) or status
        return status

    # ---- evaluation ------------------------------------------------------------------------------------------
    def _state(self, sid: str) -> str | None:
        with self.sf() as s:
            r = s.get(StrategyRow, sid)
            return r.state if r else None

    def _prospective(self, sid: str) -> str:
        from ..validation.prospective import prospective_status
        with self.sf() as s:
            return prospective_status(s, sid)

    def _forward(self, side: dict, start: pd.Timestamp, end: pd.Timestamp, now: datetime) -> dict:
        from ..research.spec import ComposedStrategy, StrategySpec
        spec = StrategySpec(**side["spec"])
        strat = ComposedStrategy(spec, **side["params"])
        if strat.config_hash() != side["running_hash"]:   # code or configuration changed since the contest opened
            raise ModifiedConfiguration("frozen configuration no longer reproduces its hash (material modification)")
        freq = pd.Timedelta(TIMEFRAME_FREQ[spec.timeframe])
        lookback = int(math.ceil((pd.Timestamp(now) - start) / freq)) + WARMUP_BARS   # whole window + warm-up
        df = self.bars(spec.symbol, spec.timeframe, now, lookback)
        window = df[df.index + freq <= end]
        integ = data_integrity(window, spec.timeframe, start)
        expected = int((end - start) / freq)
        res = run_backtest(window, strat.target_exposure(window), self.costs, ExecutionConstraints(),
                           self.initial_cash, start=start)
        rets = res.returns[res.returns.index >= start]
        eq = (1 + rets).cumprod()
        return {"daily": daily_returns(rets), "max_drawdown": float(max_drawdown(eq)) if len(eq) else 0.0,
                "net_return": float(eq.iloc[-1] - 1) if len(eq) else 0.0, "data": integ, "expected_bars": expected,
                "complete": not integ["missing_bars"] and integ["expected_bars"] >= expected}

    def _applied(self, c: ContestRow, status: str) -> bool:
        from ..research.loop import ChampionEventRow
        with self.sf() as s:
            for e in s.scalars(select(ChampionEventRow).where(ChampionEventRow.slot == c.slot,
                                                              ChampionEventRow.event == f"contest_{status.lower()}")):
                if (e.detail or {}).get("contest") == c.id:
                    return True
        return False

    def _final_row(self, c: ContestRow) -> ContestDecisionRow | None:
        with self.sf() as s:
            d = s.scalar(select(ContestDecisionRow).where(ContestDecisionRow.contest_id == c.id,
                                                          ContestDecisionRow.final.is_not(None)))
            if d is not None:
                s.expunge(d)
            return d

    def evaluate(self, c: ContestRow) -> dict:
        now = self.clock()
        prior = self._final_row(c)
        if prior is not None:   # decided; finish applying it if an earlier run stopped between verdict and roles
            if not self._applied(c, prior.status):
                self._apply(c, prior.status, prior.detail or {})
            return {"contest": c.id, "status": prior.status, "decided": True}
        proto = ContestProtocol(**c.protocol)
        ch_state, cp_state = self._state(c.challenger_id), self._state(c.champion_id)
        base = {"contest": c.id, "slot": c.slot, "champion": c.champion_id, "challenger": c.challenger_id,
                "evidence_kind": "prospective_theoretical_post_freeze", "simulated_execution": True}
        if ch_state != State.PAPER_TRADING.value or cp_state != State.PAPER_TRADING.value:
            detail = {**base, "reason": f"contestant left paper trading early (champion {cp_state}, challenger "
                                        f"{ch_state}); no contest win: the contestant that left is retired, one "
                                        "still in paper trading holds the slot as an uncontested champion"}
            st = self._record(c, ABORTED, detail)
            self._apply(c, st, detail)
            return {**detail, "status": st, "decided": True}
        start, end = pd.Timestamp(_aware(c.start)), pd.Timestamp(_aware(c.scheduled_end))
        if pd.Timestamp(now) < end:
            detail = {**base, "scheduled_end": str(end), "reason": "scheduled evaluation date not reached"}
            return {**detail, "status": self._record(c, NOT_DUE, detail), "decided": False}
        in_grace = pd.Timestamp(now) < end + pd.Timedelta(days=proto.incomplete_grace_days)
        try:
            cp = self._forward(c.champion, start, end, now)
            ch = self._forward(c.challenger, start, end, now)
        except ModifiedConfiguration as exc:
            detail = {**base, "reason": f"{exc}; the contest is void, the champion keeps the slot"}
            st = self._record(c, INVALIDATED, detail)
            self._apply(c, st, detail)
            return {**detail, "status": st, "decided": True}
        data = {"champion": cp["data"], "challenger": ch["data"]}
        if not (cp["complete"] and ch["complete"]) and in_grace:
            detail = {**base, "data": data, "reason": "forward data incomplete; waiting within the grace period"}
            return {**detail, "status": self._record(c, DATA_INCOMPLETE, detail), "decided": False}
        try:
            ks = self.kill_switch_mode() if self.kill_switch_mode else None
        except Exception as exc:  # noqa: BLE001 - unreadable switch -> no decision
            ks = f"unreadable: {type(exc).__name__}"
        operational_unmet = [] if ks == "NORMAL" else [f"paper kill switch {ks}: no decision while not NORMAL"]
        if operational_unmet and in_grace:
            detail = {**base, "data": data, "reason": operational_unmet[0]}
            return {**detail, "status": self._record(c, OPERATIONAL_HOLD, detail), "decided": False}
        joined = pd.concat([ch["daily"].rename("ch"), cp["daily"].rename("cp")], axis=1).dropna()
        joined = joined[(joined.index >= start.floor("1D")) & (joined.index < end.floor("1D"))]
        d = (joined["ch"] - joined["cp"]).to_numpy()
        n = len(d)
        n_eff = effective_n(d) if n > 2 else 0.0
        se = newey_west_se(d) if n > 2 else float("nan")
        mean = float(d.mean()) if n else 0.0
        t = mean / se if se and np.isfinite(se) and se > 0 else 0.0
        p = float(stats.t.sf(t, n - 1)) if n > 2 else 1.0     # Student-t: conservative at contest sample sizes
        sample_unmet, unmet = list(operational_unmet), []
        if not (cp["complete"] and ch["complete"]):
            sample_unmet.append(f"forward data still incomplete {proto.incomplete_grace_days} days after the end")
        if n < proto.min_overlap_days:
            sample_unmet.append(f"{n} overlapping days < {proto.min_overlap_days}")
        if n_eff < proto.min_effective_observations:
            sample_unmet.append(f"effective sample {n_eff:.0f} < {proto.min_effective_observations}")
        if not (mean > 0 and p < proto.alpha):
            unmet.append(f"mean daily excess {mean:.6f}, HAC one-sided p {p:.4f} (alpha {proto.alpha})")
        dd_limit = min(cp["max_drawdown"], -proto.drawdown_floor) * proto.max_drawdown_multiple
        if ch["max_drawdown"] < dd_limit:
            unmet.append(f"challenger drawdown {ch['max_drawdown']:.2%} worse than {dd_limit:.2%} (champion "
                         f"{cp['max_drawdown']:.2%}, floor {proto.drawdown_floor:.0%}, x{proto.max_drawdown_multiple})")
        pstat = self._prospective(c.challenger_id)
        if pstat in ("FAIL", "TERMINATED_SAFETY", "INVALIDATED_MODIFIED"):
            unmet.append(f"challenger prospective validation {pstat}")
        status = INSUFFICIENT if sample_unmet else (CHALLENGER_WINS if not unmet else CHAMPION_RETAINED)
        detail = {**base, "days": n, "effective_n": n_eff, "mean_daily_excess": mean, "hac_se": se, "t": t,
                  "alpha": proto.alpha, "champion_forward": {k: cp[k] for k in ("net_return", "max_drawdown")},
                  "challenger_forward": {k: ch[k] for k in ("net_return", "max_drawdown")},
                  "challenger_prospective": pstat, "sample_unmet": sample_unmet, "unmet": unmet, "data": data,
                  "window": [str(start), str(end)]}
        st = self._record(c, status, detail, p)
        self._apply(c, st, detail)
        return {**detail, "status": st, "p_value": p, "decided": True}

    def _apply(self, c: ContestRow, status: str, detail: dict) -> None:
        """Paper roles only: retire the loser, hand the slot to the winner. Never a live state, capital or limit."""
        from ..research.loop import ChampionEventRow, ChampionRow
        evidence = {k: detail.get(k) for k in ("days", "mean_daily_excess", "t", "alpha", "unmet", "sample_unmet",
                                               "reason")} | {"contest": c.id}
        if status == CHALLENGER_WINS:
            loser, winner = c.champion_id, c.challenger_id
        elif status in (CHAMPION_RETAINED, INSUFFICIENT):
            loser, winner = c.challenger_id, c.champion_id
        elif status == INVALIDATED:
            loser, winner = c.challenger_id, c.champion_id
        else:  # ABORTED: the contestant that left is retired; one still in paper trading holds the slot uncontested
            paper = [x for x in (c.champion_id, c.challenger_id) if self._state(x) == State.PAPER_TRADING.value]
            winner = paper[0] if paper else None
            for x in (c.champion_id, c.challenger_id):
                if self._state(x) == State.SUSPENDED.value:   # never left as an orphan that could be reinstated
                    self.reg.transition(x, State.RETIRED, Actor.AUDITOR,
                                        f"champion-challenger contest #{c.id}: {status}", evidence)
            loser = None
        if loser is not None and self._state(loser) in (State.PAPER_TRADING.value, State.SUSPENDED.value):
            self.reg.transition(loser, State.RETIRED, Actor.AUDITOR, f"champion-challenger contest #{c.id}: {status}",
                                evidence)
        side = c.champion if winner == c.champion_id else c.challenger
        sharpe = side.get("oos_sharpe")
        with self.sf.begin() as s:
            lock(s, f"champion_challenger:{c.slot}")
            if winner is not None:   # re-checked under the slot lock: a strategy suspended meanwhile never holds it
                st = s.get(StrategyRow, winner)
                if st is None or st.state != State.PAPER_TRADING.value:
                    evidence["winner_not_in_paper"] = {"strategy_id": winner, "state": st.state if st else None}
                    winner = None
            row = s.get(ChampionRow, c.slot)
            ours = row is not None and row.strategy_id in (c.champion_id, c.challenger_id)
            if winner is None:
                if ours:
                    s.delete(row)
            elif row is None:
                s.add(ChampionRow(slot=c.slot, strategy_id=winner, oos_sharpe=float(sharpe or 0.0),
                                  since=self.clock()))
            elif ours and row.strategy_id != winner:   # never overwrite a slot that is no longer this contest's
                row.strategy_id, row.since = winner, self.clock()
                if sharpe is not None:
                    row.oos_sharpe = float(sharpe)
            s.add(ChampionEventRow(slot=c.slot, event=f"contest_{status.lower()}", strategy_id=c.challenger_id,
                                   detail=json.loads(json.dumps(evidence, default=str))))

    def _error(self, c: ContestRow, exc: Exception) -> dict:
        """Ledger the failed attempt; past the grace period the contest ends as INSUFFICIENT_EVIDENCE (no win)."""
        err = f"{type(exc).__name__}: {str(exc)[:300]}"
        detail = {"contest": c.id, "slot": c.slot, "champion": c.champion_id, "challenger": c.challenger_id,
                  "error": err}
        try:
            grace = ContestProtocol(**c.protocol).incomplete_grace_days
            limit = pd.Timestamp(_aware(c.scheduled_end)) + pd.Timedelta(days=grace)
            if pd.Timestamp(self.clock()) >= limit:
                detail["reason"] = "evaluation still failing after the grace period; no win"
                st = self._record(c, INSUFFICIENT, detail)
                self._apply(c, st, detail)
                return {**detail, "status": st, "decided": True}
            self._record(c, ERROR, detail)   # attempt (ignored if a verdict is already final)
            return {**detail, "status": ERROR, "decided": False}
        except Exception as exc2:  # noqa: BLE001 - recording itself failed (e.g. database down)
            return {**detail, "status": ERROR, "error": f"{err}; record failed: {type(exc2).__name__}"}

    def evaluate_due(self) -> dict:
        out: dict = {"evaluated": [], "decided": 0}
        with self.sf() as s:
            rows = [c for c in s.scalars(select(ContestRow).order_by(ContestRow.id))
                    if (f := self._final(s, c.id)) is None or not self._applied(c, f)]
            for r in rows:
                s.expunge(r)
        for c in rows:
            try:
                res = self.evaluate(c)
            except Exception as exc:  # noqa: BLE001 - one contest's data problem never blocks the others
                res = self._error(c, exc)
            out["evaluated"].append({k: res.get(k) for k in ("contest", "slot", "status", "p_value", "error")})
            out["decided"] += int(bool(res.get("decided")))
        return out
