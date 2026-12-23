"""Mandatory prospective validation (owner instruction 2026-12-14, item 3; `config/prospective.yaml`).

Every strategy, AI-generated, deterministic or ML, needs a PASS here before it can be eligible for production.

1. Freeze. `freeze_manifest` binds code digest, feature definitions, model artifacts, parameters, sizing, risk policy,
   the evaluation protocol and the acceptance criteria into one canonical JSON document with a SHA-256 digest.
   `register` records it (append-only) with `frozen_at` = the registration clock (never a caller-supplied value), and
   the prospective start = the first bar that OPENS strictly after the freeze. Backfill can't be registered.
2. Observe. Only bars in [start, start + checkpoint) count. Each pre-registered look uses exactly its own window,
   so the evaluation time can't be chosen after seeing data (no optional stopping). A look is evaluated once.
3. Decide. At a look: binding risk failure -> FAIL; sample requirements, significance (PSR of "Sharpe > 0" on the
   autocorrelation-adjusted sample >= 1 - alpha_look) and all acceptance criteria -> PASS; otherwise CONTINUE, or
   at the last look INSUFFICIENT_EVIDENCE (sample unmet) / FAIL. Error control: the i-th registration ever opened
   (any strategy, any version) gets alpha_i = family_alpha * w_i with sum(w_i) = 1 (zeta weights, fixed at
   registration), spent equally over its looks (Bonferroni). The family-wise error stays <= family_alpha under any
   dependence between candidates and for adaptive, repeated experimentation, restarts included.
4. Modify -> restart. A different manifest digest invalidates the registration; the new version starts from zero
   and draws a new (smaller) alpha. The FIRST final verdict of a registration is terminal: a FAIL, INSUFFICIENT or
   TERMINATED verdict is never replaced, and a safety termination dominates an earlier PASS.
5. Clock. Times come from the validator's clock. A clock away from wall-clock time (engineering simulations,
   replays) marks the records `clock_simulated`; simulated registrations, decisions or observations are never
   production evidence.

Results are evidence about a FROZEN configuration on simulated execution assumptions (idealised fills at the next
bar open). A PASS is not evidence of guaranteed profitability and never enables real-money trading by itself.
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats
from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    event,
    func,
    select,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..backtesting.costs import CostModel, ExecutionConstraints
from ..backtesting.engine import run_backtest
from ..backtesting.metrics import compute_metrics, probabilistic_sharpe
from ..config import load_yaml
from ..execution.locks import lock
from ..market_data.models import BARS_PER_YEAR, TIMEFRAME_FREQ
from ..registry.db import Base, utcnow
from ..strategies.base import Strategy
from .forward import data_integrity

PASS, FAIL, CONTINUE, INVALIDATED, DATA_INCOMPLETE = "PASS", "FAIL", "CONTINUE", "INVALIDATED_MODIFIED", \
    "DATA_INCOMPLETE"
INSUFFICIENT, TERMINATED, NOT_DUE = "INSUFFICIENT_EVIDENCE", "TERMINATED_SAFETY", "NOT_DUE"
FINAL = (PASS, FAIL, INVALIDATED, INSUFFICIENT, TERMINATED)
# Evidence classes (owner instruction item 7). Only the last two are prospective; real money does not exist.
EVIDENCE_KINDS = ("historical_backtest", "historical_engineering_simulation", "retrospective_analysis",
                  "prospective_theoretical_post_freeze", "prospective_paper_execution", "real_money_execution")


class ProspectiveError(PermissionError):
    pass


class ProspectiveRegistrationRow(Base):
    __tablename__ = "prospective_registrations"
    __table_args__ = (UniqueConstraint("strategy_id", "version", name="uq_prospective_strategy_version"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy_id: Mapped[str] = mapped_column(String(128), index=True)
    version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))              # deterministic | ai | ml
    timeframe: Mapped[str] = mapped_column(String(4))
    manifest: Mapped[dict] = mapped_column(JSON)
    manifest_digest: Mapped[str] = mapped_column(String(64), index=True)
    protocol_version: Mapped[int] = mapped_column(Integer)
    frozen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    family_index: Mapped[int] = mapped_column(Integer)          # i-th registration ever opened (error spending)
    alpha_budget: Mapped[float] = mapped_column(Float)          # family_alpha * w_i, fixed at registration
    clock_simulated: Mapped[bool] = mapped_column(Boolean, default=False)
    previous_registration_id: Mapped[int | None] = mapped_column(Integer, nullable=True)   # version lineage


class ProspectiveDecisionRow(Base):
    __tablename__ = "prospective_decisions"
    # one decision per look: a look is never re-evaluated (DATA_INCOMPLETE rows have look NULL and don't consume it)
    __table_args__ = (UniqueConstraint("registration_id", "look", name="uq_prospective_look"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    registration_id: Mapped[int] = mapped_column(ForeignKey("prospective_registrations.id"), index=True)
    look: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    status: Mapped[str] = mapped_column(String(24))
    alpha: Mapped[float | None] = mapped_column(Float, nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class ProspectiveObservationRow(Base):
    """When the platform FIRST saw each post-freeze bar of a registration (ingestion timestamps). A bar first seen long
    after it closed is late (retrospective ingestion) and does not count as timely prospective evidence."""
    __tablename__ = "prospective_observations"
    __table_args__ = (UniqueConstraint("registration_id", "bar_ts", name="uq_prospective_observation"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    registration_id: Mapped[int] = mapped_column(ForeignKey("prospective_registrations.id"), index=True)
    bar_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    bar_close: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    bar_digest: Mapped[str] = mapped_column(String(64))         # OHLCV content when first seen (revision check)
    clock_simulated: Mapped[bool] = mapped_column(Boolean, default=False)


@event.listens_for(ProspectiveObservationRow, "before_update")
@event.listens_for(ProspectiveObservationRow, "before_delete")
@event.listens_for(ProspectiveRegistrationRow, "before_update")
@event.listens_for(ProspectiveRegistrationRow, "before_delete")
@event.listens_for(ProspectiveDecisionRow, "before_update")
@event.listens_for(ProspectiveDecisionRow, "before_delete")
def _append_only(*_):
    raise PermissionError("prospective validation records are append-only")


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def canonical_digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def file_digest(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in sorted(paths, key=str):
        h.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def load_protocol(config_dir: Path) -> dict:
    proto = load_yaml(config_dir / "prospective.yaml")
    fwd = load_yaml(config_dir / "paper.yaml")["forward_validation"]
    if min(proto["checkpoints_days"]) < fwd["min_forward_days"]:
        raise ProspectiveError("first prospective look is shorter than paper forward_validation.min_forward_days")
    if list(proto["checkpoints_days"]) != sorted(set(proto["checkpoints_days"])):
        raise ProspectiveError("checkpoints must be strictly increasing")
    return {"protocol": proto, "acceptance": fwd}


def freeze_manifest(*, strategy_id: str, kind: str, timeframe: str, code_digest: str, features: dict, params: dict,
                    config_dir: Path, model_artifacts: dict | None = None, sizing: dict | None = None,
                    instruments: list[str] | None = None, extra: dict | None = None,
                    config_hash: str | None = None, code_scope: str = "given") -> dict:
    """Everything that defines the evaluated strategy and how it is judged. Any change -> new digest -> restart."""
    if kind not in ("deterministic", "ai", "ml"):
        raise ValueError(f"unknown strategy kind {kind!r}")
    if kind == "ml" and not model_artifacts:
        raise ProspectiveError("an ML strategy must freeze its model artifacts (digests)")
    pa = load_protocol(config_dir)
    paper = load_yaml(config_dir / "paper.yaml")
    risk_files = sorted((config_dir / "risk").glob("*.yaml"))
    instruments = sorted(instruments or ([features["symbol"]] if isinstance(features, dict) and
                                         features.get("symbol") else []))
    return {"strategy_id": strategy_id, "kind": kind, "timeframe": timeframe, "code_digest": code_digest,
            "config_hash": config_hash,
            # how the manifest is rebuilt from the CURRENT code and configuration at promotion time (stale check)
            "rebuild": {"code": code_scope, "sizing": "paper_config" if sizing is None else "given"},
            "strategy_version": canonical_digest([strategy_id, code_digest, features, params, model_artifacts or {}]),
            "features": features, "params": params, "model_artifacts": model_artifacts or {},
            "instruments": instruments, "initial_simulated_capital": float(paper["initial_cash"]),
            "sizing": sizing if sizing is not None else {"paper": paper.get("sizing"),
                                                         "allocation": paper.get("allocation")},
            "transaction_costs": paper.get("fill_model"), "risk_policy": {"files": [p.name for p in risk_files],
                                                                          "digest": file_digest(risk_files)},
            "benchmark": {"kind": "buy_and_hold", "instruments": instruments, "role": "reported, not a gate"},
            "metrics": ["net_return", "sharpe", "max_drawdown", "n_trades", "psr_effective_n"],
            "interim_monitoring": "risk only (drawdown multiple, data integrity, auditor suspension); efficacy "
                                  "only at pre-registered looks, alpha fixed at registration and spent over looks",
            "suspension_and_failure": ["drawdown beyond acceptance.max_drawdown_multiple x validation drawdown "
                                       "-> FAIL", "auditor suspension -> TERMINATED_SAFETY",
                                       "sample requirements unmet at the final look -> INSUFFICIENT_EVIDENCE",
                                       "data incomplete beyond the grace period -> look decided without a PASS",
                                       "material modification -> INVALIDATED_MODIFIED"],
            "protocol": pa["protocol"], "acceptance": pa["acceptance"], **({"extra": extra} if extra else {})}


def schedule(start: datetime, protocol: dict) -> dict:
    """Pre-registered evaluation dates (window ends), fixed at registration."""
    st = pd.Timestamp(_aware(start))
    ends = [str(st + pd.Timedelta(days=d)) for d in protocol["checkpoints_days"]]
    return {"start": str(st), "look_window_ends": ends, "scheduled_end": ends[-1]}


def effective_sample_size(r: np.ndarray, max_lag: int | None = None) -> float:
    """Dependence-aware sample size: n / (1 + 2 * sum of positive-lag autocorrelations with Bartlett weights),
    lags up to n^(1/3). Never larger than n; positively autocorrelated returns count as fewer observations."""
    n = len(r)
    if n < 4 or np.std(r) == 0:
        return float(n)
    x = r - r.mean()
    L = max_lag or max(1, int(round(n ** (1 / 3))))
    denom = float(x @ x)
    s_ = sum((1 - lag / (L + 1)) * float(x[lag:] @ x[:-lag]) / denom for lag in range(1, L + 1))
    return float(min(n, n / max(1.0, 1 + 2 * s_)))


def alpha_weight(i: int, protocol: dict) -> float:
    """w_i = i^-s / zeta(s): positive, summing to 1 over all registrations ever opened (i = 1, 2, ...)."""
    sp = protocol.get("alpha_spending") or {}
    if sp.get("kind") != "zeta" or float(sp.get("exponent", 0)) <= 1.0 or i < 1:
        raise ProspectiveError("alpha_spending must be a convergent zeta sequence (exponent > 1)")
    from scipy.special import zeta
    s_ = float(sp["exponent"])
    return float(i ** -s_ / zeta(s_))


def bar_digest(row) -> str:
    return hashlib.sha256(json.dumps([round(float(row[c]), 10) for c in ("open", "high", "low", "close", "volume")]
                                     ).encode()).hexdigest()


def advancing_clock(now: datetime):
    """A clock that starts at `now` and advances with wall-clock time: a long run does not drift away from real time
    (a real run stays genuine); a simulated `now` stays simulated."""
    offset = _aware(now) - datetime.now(UTC)
    return lambda: datetime.now(UTC) + offset


def first_bar_open_after(t: datetime, timeframe: str) -> datetime:
    freq = pd.Timedelta(TIMEFRAME_FREQ[timeframe])
    ts = pd.Timestamp(_aware(t))
    return (ts.floor(freq) + freq).to_pydatetime()       # strictly after: a bar opening exactly at t was observable


def _final_of(rows: list[ProspectiveDecisionRow]) -> str | None:
    """The verdict of a registration: its FIRST final row is terminal (never replaced); a safety termination
    recorded at any time dominates an earlier PASS (a suspended strategy is never production eligible)."""
    final = [d.status for d in rows if d.status in FINAL]
    if not final:
        return None
    if final[0] == PASS and TERMINATED in final:
        return TERMINATED
    return final[0]


class ProspectiveValidator:
    def __init__(self, sf: sessionmaker[Session], clock=None, *, max_clock_skew_minutes: float = 15.0):
        from ..registry.db import install_append_only
        Base.metadata.create_all(sf.kw["bind"], tables=[ProspectiveRegistrationRow.__table__,
                                                        ProspectiveDecisionRow.__table__,
                                                        ProspectiveObservationRow.__table__])
        install_append_only(sf.kw["bind"], ["prospective_registrations", "prospective_decisions",
                                            "prospective_observations"])
        self.sf, self.clock = sf, clock or (lambda: datetime.now(UTC))
        self.skew = pd.Timedelta(minutes=max_clock_skew_minutes)

    def _now(self) -> tuple[datetime, bool]:
        """(clock time, simulated?) A clock away from wall-clock time marks every record it produces as simulated."""
        now = _aware(self.clock())
        return now, abs(pd.Timestamp(now) - pd.Timestamp(datetime.now(UTC))) > self.skew

    def _guard(self, reg: ProspectiveRegistrationRow, simulated: bool) -> None:
        if simulated and not reg.clock_simulated:
            raise ProspectiveError("a simulated clock can't write to a genuine (wall-clock) registration")

    # ---- registration -----------------------------------------------------------------------------------------
    def current(self, strategy_id: str) -> ProspectiveRegistrationRow | None:
        with self.sf() as s:
            return s.scalars(select(ProspectiveRegistrationRow).where(
                ProspectiveRegistrationRow.strategy_id == strategy_id)
                .order_by(ProspectiveRegistrationRow.version.desc())).first()

    def attempts(self, registration_id: int) -> list[ProspectiveDecisionRow]:
        """Every recorded row of a registration: decisions, DATA_INCOMPLETE and NOT_DUE evaluation attempts."""
        with self.sf() as s:
            return list(s.scalars(select(ProspectiveDecisionRow).where(
                ProspectiveDecisionRow.registration_id == registration_id).order_by(ProspectiveDecisionRow.id)))

    def decisions(self, registration_id: int) -> list[ProspectiveDecisionRow]:
        """Rows that decided something (a look, invalidation, termination, incomplete data); not NOT_DUE attempts."""
        return [d for d in self.attempts(registration_id) if d.status != NOT_DUE]

    def final_status(self, reg: ProspectiveRegistrationRow) -> str | None:
        return _final_of(self.attempts(reg.id))

    @staticmethod
    def _final_in(s: Session, reg_id: int) -> str | None:
        return _final_of(list(s.scalars(select(ProspectiveDecisionRow).where(
            ProspectiveDecisionRow.registration_id == reg_id).order_by(ProspectiveDecisionRow.id))))

    def register(self, manifest: dict, restart: dict | None = None) -> ProspectiveRegistrationRow:
        """Freeze now. Same manifest as the open registration -> that registration (idempotent). A different
        manifest -> the open one is invalidated (material modification) and version + 1 starts from zero with a
        new alpha. After a terminal verdict the verdict stays; a new version is a new, separately charged test.

        `restart` ({"transition_id": ..., "reason": ...}) is an owner-signed reinstatement of a suspended strategy: it
        opens version + 1 from zero with a new alpha even for an unchanged manifest. The earlier registration keeps
        its verdict; one still open (or passed) is closed as TERMINATED first. Idempotent per transition."""
        digest = canonical_digest(manifest)
        now, simulated = self._now()
        start = first_bar_open_after(now, manifest["timeframe"])
        stored = {**json.loads(json.dumps(manifest, default=str)), "_schedule": schedule(start, manifest["protocol"]),
                  **({"_restart": restart} if restart else {})}
        with self.sf.begin() as s:
            lock(s, "prospective:registrations")       # serialises family indices and versions (lock order:
            cur = s.scalars(select(ProspectiveRegistrationRow).where(   # global first, then per registration)
                ProspectiveRegistrationRow.strategy_id == manifest["strategy_id"])
                .order_by(ProspectiveRegistrationRow.version.desc())).first()
            if cur is not None:
                lock(s, f"prospective:{cur.id}")
            first = s.scalars(select(ProspectiveRegistrationRow).order_by(ProspectiveRegistrationRow.id)).first()
            spend = [manifest["protocol"].get(k) for k in ("family_alpha", "alpha_spending")]
            if first is not None and [first.manifest.get("protocol", {}).get(k)
                                      for k in ("family_alpha", "alpha_spending")] != spend:
                raise ProspectiveError("family_alpha / alpha_spending differ from the family's first registration: the "
                                       "error-spending sequence can't change within one registration family")
            if restart is not None:
                done = cur is not None and (cur.manifest.get("_restart") or {}).get("transition_id") == \
                    restart["transition_id"]
                if done:                                # crash after the registration: reuse it, never charge twice
                    s.expunge(cur)
                    return cur
                if cur is not None and self._final_in(s, cur.id) in (None, PASS):
                    s.add(ProspectiveDecisionRow(registration_id=cur.id, look=None, ts=now, status=TERMINATED,
                                                 detail={"reason": "suspended; restarted by an owner reinstatement",
                                                         "restart": restart, "clock_simulated": simulated}))
                    s.flush()
            elif cur is not None and cur.manifest_digest == digest and self._final_in(s, cur.id) != INVALIDATED:
                s.expunge(cur)
                return cur
            if cur is not None and self._final_in(s, cur.id) is None:
                changed = sorted(k for k in (set(cur.manifest) | set(manifest)) - {"_schedule", "_restart"}
                                 if canonical_digest(cur.manifest.get(k)) != canonical_digest(manifest.get(k)))
                s.add(ProspectiveDecisionRow(registration_id=cur.id, look=None, ts=now, status=INVALIDATED,
                                             detail={"reason": "material modification", "changed": changed,
                                                     "new_digest": digest, "clock_simulated": simulated}))
            index = int(s.scalar(select(func.count(ProspectiveRegistrationRow.id))) or 0) + 1
            row = ProspectiveRegistrationRow(
                strategy_id=manifest["strategy_id"], version=(cur.version + 1) if cur else 1, kind=manifest["kind"],
                timeframe=manifest["timeframe"], manifest=stored, manifest_digest=digest,
                protocol_version=int(manifest["protocol"]["version"]), frozen_at=now, start=start, recorded_at=now,
                family_index=index, alpha_budget=float(manifest["protocol"]["family_alpha"])
                * alpha_weight(index, manifest["protocol"]), clock_simulated=simulated,
                previous_registration_id=cur.id if cur else None)
            s.add(row)
            s.flush()
            s.expunge(row)
        return row

    def verify_unchanged(self, reg: ProspectiveRegistrationRow, manifest: dict) -> bool:
        """Call with the manifest of what is actually running. A difference invalidates an OPEN registration;
        a decided registration keeps its verdict (a FAIL can't be turned into a restart by editing the config)."""
        if canonical_digest(manifest) == reg.manifest_digest:
            return True
        now, simulated = self._now()
        if simulated and not reg.clock_simulated:
            return False                                 # reported, but a simulated clock writes nothing here
        with self.sf.begin() as s:
            lock(s, f"prospective:{reg.id}")
            if self._final_in(s, reg.id) is None:
                s.add(ProspectiveDecisionRow(registration_id=reg.id, look=None, ts=now, status=INVALIDATED,
                                             detail={"reason": "running configuration differs from the frozen "
                                                     "manifest", "clock_simulated": simulated}))
        return False

    # ---- evaluation -------------------------------------------------------------------------------------------
    def terminate(self, reg: ProspectiveRegistrationRow, reason: str) -> None:
        """Early termination for safety, operational failure or deterioration. Never a PASS: it also overrides an
        earlier PASS of the registration (recorded, nothing is deleted)."""
        now, simulated = self._now()
        with self.sf.begin() as s:
            lock(s, f"prospective:{reg.id}")
            if self._final_in(s, reg.id) in (None, PASS):
                s.add(ProspectiveDecisionRow(registration_id=reg.id, look=None, ts=now, status=TERMINATED,
                                             detail={"reason": reason[:1000], "clock_simulated": simulated}))

    def observe(self, reg: ProspectiveRegistrationRow, df: pd.DataFrame) -> int:
        """Record the first time the platform saw each post-freeze bar (ingestion timestamp + content digest).
        Concurrent observers: per-bar insert-if-absent, the first writer's timestamp stands."""
        now, simulated = self._now()
        self._guard(reg, simulated)
        freq = pd.Timedelta(TIMEFRAME_FREQ[reg.timeframe])
        start = pd.Timestamp(_aware(reg.start))
        sub = df[(df.index >= start) & (df.index + freq <= pd.Timestamp(now))]
        if sub.empty:
            return 0
        with self.sf() as s:
            seen = {_aware(r) for r in s.scalars(select(ProspectiveObservationRow.bar_ts).where(
                ProspectiveObservationRow.registration_id == reg.id))}
        new = [(t, row) for t, row in sub.iterrows() if _aware(t.to_pydatetime()) not in seen]
        if not new:
            return 0
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert
        with self.sf.begin() as s:
            ins = pg_insert if s.get_bind().dialect.name == "postgresql" else sqlite_insert
            values = [{"registration_id": reg.id, "bar_ts": t.to_pydatetime(), "bar_close": (t + freq).to_pydatetime(),
                       "first_seen_at": now, "bar_digest": bar_digest(row), "clock_simulated": simulated}
                      for t, row in new]
            s.execute(ins(ProspectiveObservationRow).values(values).on_conflict_do_nothing(
                index_elements=["registration_id", "bar_ts"]))
        return len(new)

    def _ingestion(self, reg, start, end, window: pd.DataFrame) -> dict:
        tol = pd.Timedelta(hours=float(reg.manifest["protocol"]["max_ingestion_delay_hours"][reg.timeframe]))
        with self.sf() as s:
            rows = list(s.scalars(select(ProspectiveObservationRow).where(
                ProspectiveObservationRow.registration_id == reg.id)))
        inwin = [r for r in rows if start <= pd.Timestamp(_aware(r.bar_ts)) < end]
        late = [r for r in inwin if pd.Timestamp(_aware(r.first_seen_at)) - pd.Timestamp(_aware(r.bar_close)) > tol]
        sim = [r for r in inwin if r.clock_simulated]
        idx = {pd.Timestamp(t): row for t, row in window.iterrows()}
        revised = [r for r in inwin if pd.Timestamp(_aware(r.bar_ts)) in idx
                   and bar_digest(idx[pd.Timestamp(_aware(r.bar_ts))]) != r.bar_digest]
        return {"observed": len(inwin), "late": len(late), "tolerance_hours": tol.total_seconds() / 3600,
                "late_examples": [str(_aware(r.bar_ts)) for r in late[:5]], "clock_simulated": len(sim),
                "revised_after_first_seen": len(revised),
                "revised_examples": [str(_aware(r.bar_ts)) for r in revised[:5]]}

    def evaluate(self, reg: ProspectiveRegistrationRow, strategy: Strategy, df: pd.DataFrame, costs: CostModel,
                 *, running_manifest: dict, validation_max_drawdown: float | None = None) -> dict:
        """Evaluate every pre-registered look whose window has fully closed and has not been decided yet.
        `running_manifest` is rebuilt from what actually runs; a difference invalidates the registration.
        Every call is recorded (an attempt with no due look is a NOT_DUE row)."""
        now, simulated = self._now()
        self._guard(reg, simulated)
        man = reg.manifest
        proto, acc = man["protocol"], man["acceptance"]
        looks = list(proto["checkpoints_days"])
        self.verify_unchanged(reg, running_manifest)
        out = {"registration": reg.id, "strategy_id": reg.strategy_id, "version": reg.version,
               "manifest_digest": reg.manifest_digest, "start": str(reg.start), "looks": looks,
               "schedule": man.get("_schedule"), "alpha_budget": reg.alpha_budget, "family_index": reg.family_index,
               "kind": "prospective_validation", "evidence_kind": "prospective_theoretical_post_freeze",
               "simulated_execution": True, "clock_simulated": bool(reg.clock_simulated or simulated)}
        status = self.final_status(reg)
        if status is not None:
            return {**out, "status": status, "decided": True}
        self.observe(reg, df)
        decided = {d.look for d in self.decisions(reg.id) if d.look is not None}
        start = pd.Timestamp(_aware(reg.start))
        result = {**out, "status": CONTINUE, "decided": False, "evaluated": []}
        for k, days in enumerate(looks):
            if k in decided:
                continue
            end = start + pd.Timedelta(days=days)
            if pd.Timestamp(now) < end:
                result["next_look"] = {"look": k, "window_end": str(end)}
                break                                     # this window has not closed yet: no decision possible
            dec = self._decide_look(reg, k, len(looks), start, end, strategy, df, costs, acc, proto,
                                    validation_max_drawdown, now, simulated)
            result["evaluated"].append(dec)
            if dec["status"] == DATA_INCOMPLETE:
                result["status"] = DATA_INCOMPLETE
                break
            if dec["status"] in FINAL:
                result.update(status=self.final_status(reg) or dec["status"], decided=True)
                break
        if not result["evaluated"]:
            with self.sf.begin() as s:   # persistent record of every evaluation attempt
                lock(s, f"prospective:{reg.id}")
                s.add(ProspectiveDecisionRow(registration_id=reg.id, look=None, ts=now, status=NOT_DUE,
                                             detail={"next_look": result.get("next_look"),
                                                     "clock_simulated": simulated}))
        return result

    def _record(self, reg, k, status, alpha, detail, now) -> dict:
        """Insert a look decision under the registration lock; a final verdict recorded meanwhile (termination,
        invalidation, a concurrent evaluator) wins and is returned instead."""
        detail = json.loads(json.dumps(detail, default=float))
        try:
            with self.sf.begin() as s:
                lock(s, f"prospective:{reg.id}")
                prior = self._final_in(s, reg.id)
                existing = s.scalars(select(ProspectiveDecisionRow).where(
                    ProspectiveDecisionRow.registration_id == reg.id, ProspectiveDecisionRow.look == k)).first()
                if existing is not None:
                    return {"status": existing.status, **existing.detail, "alpha": existing.alpha,
                            "concurrent": True}
                if prior is not None:
                    return {"status": prior, **detail, "alpha": alpha, "superseded_by_final_verdict": prior}
                s.add(ProspectiveDecisionRow(registration_id=reg.id, look=k, ts=now, status=status, alpha=alpha,
                                             detail=detail))
        except IntegrityError:           # concurrent evaluator without the lock table (defensive)
            with self.sf() as s:
                d = s.scalars(select(ProspectiveDecisionRow).where(ProspectiveDecisionRow.registration_id == reg.id,
                                                                   ProspectiveDecisionRow.look == k)).one()
            return {"status": d.status, **d.detail, "alpha": d.alpha, "concurrent": True}
        return {"status": status, **detail, "alpha": alpha}

    def _decide_look(self, reg, k, n_looks, start, end, strategy, df, costs, acc, proto, val_dd, now,
                     simulated=False) -> dict:
        window = df[df.index < end]
        integ = data_integrity(window, reg.timeframe, start)
        expected = int((end - start) / pd.Timedelta(TIMEFRAME_FREQ[reg.timeframe]))
        alpha = float(reg.alpha_budget) / n_looks
        last_look = k == n_looks - 1
        if integ["missing_bars"] or integ["expected_bars"] < expected:
            detail = {"look": k, "window": [str(start), str(end)], "data": integ, "expected_bars": expected,
                      "clock_simulated": simulated}
            grace = pd.Timedelta(days=float(proto["incomplete_grace_days"]))
            if pd.Timestamp(now) < end + grace:   # does not consume the look until the grace period has passed
                with self.sf.begin() as s:
                    lock(s, f"prospective:{reg.id}")
                    s.add(ProspectiveDecisionRow(registration_id=reg.id, look=None, ts=now, status=DATA_INCOMPLETE,
                                                 detail=detail))
                return {"status": DATA_INCOMPLETE, **detail}
            # the scheduled date (+ grace) has passed without complete data: the look is decided, never extended
            detail["sample_unmet"] = [f"data still incomplete {proto['incomplete_grace_days']} days after the "
                                      "scheduled window end"]
            return self._record(reg, k, INSUFFICIENT if last_look else CONTINUE, alpha, detail, now)
        res = run_backtest(window, strategy.target_exposure(window), costs, ExecutionConstraints(),
                           float(reg.manifest["initial_simulated_capital"]), start=start)
        m = compute_metrics(res, BARS_PER_YEAR[reg.timeframe])
        r = res.returns.to_numpy()[1:]
        n = len(r)
        n_eff = effective_sample_size(r)
        sr = float(r.mean() / r.std(ddof=1)) if n > 2 and r.std(ddof=1) > 0 else 0.0
        psr = probabilistic_sharpe(sr, 0.0, max(3, int(n_eff)), float(stats.skew(r)) if n > 2 else 0.0,
                                   float(stats.kurtosis(r, fisher=False)) if n > 3 else 3.0) if n > 2 else 0.0
        min_bars = int(proto["min_bars"][reg.timeframe])
        ingest = self._ingestion(reg, start, end, window)
        risk_fail, sample_fail, accept_fail = [], [], []
        if val_dd is None or not np.isfinite(val_dd) or val_dd >= 0:
            sample_fail.append("validation drawdown unknown: the binding drawdown criterion can't be evaluated")
        elif m["max_drawdown"] < val_dd * acc["max_drawdown_multiple"]:
            risk_fail.append(f"max drawdown {m['max_drawdown']:.2%} worse than {val_dd * acc['max_drawdown_multiple']:.2%}")
        if n < min_bars:
            sample_fail.append(f"{n} bars < {min_bars}")
        if n_eff < float(proto["min_effective_observations"]):
            sample_fail.append(f"effective sample {n_eff:.0f} < {proto['min_effective_observations']} "
                               "(autocorrelation-adjusted)")
        if m["n_trades"] < acc["min_trades"]:
            sample_fail.append(f"{m['n_trades']} trades < {acc['min_trades']}")
        if ingest["late"] > float(proto["max_late_share"]) * max(1, expected):
            sample_fail.append(f"{ingest['late']} bars ingested late (retrospective), more than "
                               f"{proto['max_late_share']:.0%} of the window")
        if ingest["revised_after_first_seen"]:
            sample_fail.append(f"{ingest['revised_after_first_seen']} bars changed after they were first observed")
        if m["sharpe"] < acc["min_sharpe"]:
            accept_fail.append(f"Sharpe {m['sharpe']:.2f} < {acc['min_sharpe']}")
        if not (np.isfinite(psr) and psr >= 1 - alpha):
            accept_fail.append(f"PSR {psr:.6f} < {1 - alpha:.6f} (alpha {alpha:.6f} = registration budget "
                               f"{reg.alpha_budget:.6f} / {n_looks} looks)")
        if risk_fail and proto.get("binding_risk_failures", True):
            status = FAIL
        elif not sample_fail and not accept_fail:
            status = PASS
        elif not last_look:
            status = CONTINUE
        else:
            status = INSUFFICIENT if sample_fail else FAIL
        detail = {"look": k, "window": [str(start), str(end)], "bars": n, "effective_n": n_eff, "psr": psr,
                  "per_bar_sharpe": sr, "family_index": reg.family_index, "alpha_budget": reg.alpha_budget,
                  "looks": n_looks,
                  "metrics": {key: m[key] for key in ("net_return", "sharpe", "max_drawdown", "n_trades")},
                  "benchmark_buy_and_hold": float(window["close"].iloc[-1] / window.loc[window.index >= start,
                                                                                         "open"].iloc[0] - 1),
                  "risk_failures": risk_fail, "sample_unmet": sample_fail, "unmet": accept_fail, "data": integ,
                  "ingestion": ingest, "evidence_kind": "prospective_theoretical_post_freeze",
                  "clock_simulated": simulated}
        return self._record(reg, k, status, alpha, detail, now)

    # ---- eligibility ------------------------------------------------------------------------------------------
    def production_eligible(self, strategy_id: str, manifest: dict) -> tuple[bool, str]:
        """True only for a genuine (not clock-simulated) PASS of the CURRENT version whose manifest equals what
        would run."""
        reg = self.current(strategy_id)
        if reg is None:
            return False, "no prospective registration"
        if canonical_digest(manifest) != reg.manifest_digest:
            return False, "configuration differs from the prospectively validated manifest (new version needed)"
        with self.sf() as s:
            return _eligible(s, reg)


def _eligible(s: Session, reg: ProspectiveRegistrationRow) -> tuple[bool, str]:
    rows = list(s.scalars(select(ProspectiveDecisionRow).where(
        ProspectiveDecisionRow.registration_id == reg.id).order_by(ProspectiveDecisionRow.id)))
    st = _final_of(rows)
    if st != PASS:
        return False, f"prospective validation not passed (status {st or 'IN_PROGRESS'})"
    if reg.clock_simulated or any((d.detail or {}).get("clock_simulated") for d in rows if d.status == PASS):
        return False, "the PASS comes from an engineering simulation (simulated clock): not production evidence"
    n_sim = s.scalar(select(func.count(ProspectiveObservationRow.id)).where(
        ProspectiveObservationRow.registration_id == reg.id, ProspectiveObservationRow.clock_simulated.is_(True)))
    if n_sim:
        return False, f"{n_sim} observations were recorded under a simulated clock: not production evidence"
    return True, f"prospective PASS (registration {reg.id}, version {reg.version})"


def close_for_restart(s: Session, strategy_id: str) -> None:
    """Close the strategy's open or passed registration as TERMINATED inside the caller's transaction (owner
    reinstatement of a suspended strategy). No table or no registration: nothing to close."""
    from sqlalchemy import inspect as sa_inspect
    if not sa_inspect(s.connection()).has_table(ProspectiveRegistrationRow.__tablename__):
        return
    reg = s.scalars(select(ProspectiveRegistrationRow).where(ProspectiveRegistrationRow.strategy_id == strategy_id)
                    .order_by(ProspectiveRegistrationRow.version.desc())).first()
    if reg is None:
        return
    lock(s, f"prospective:{reg.id}")
    if ProspectiveValidator._final_in(s, reg.id) in (None, PASS):
        s.add(ProspectiveDecisionRow(registration_id=reg.id, look=None, ts=utcnow(), status=TERMINATED,
                                     detail={"reason": "suspended strategy reinstated by the owner: starts over"}))


def prospective_status(s: Session, strategy_id: str) -> str:
    """Verdict of the strategy's current (latest) registration: PASS, FAIL, INSUFFICIENT_EVIDENCE, TERMINATED_SAFETY,
    INVALIDATED_MODIFIED, IN_PROGRESS or NOT_REGISTERED."""
    reg = s.scalars(select(ProspectiveRegistrationRow).where(ProspectiveRegistrationRow.strategy_id == strategy_id)
                    .order_by(ProspectiveRegistrationRow.version.desc())).first()
    if reg is None:
        return "NOT_REGISTERED"
    return _final_of(list(s.scalars(select(ProspectiveDecisionRow).where(
        ProspectiveDecisionRow.registration_id == reg.id).order_by(ProspectiveDecisionRow.id)))) or "IN_PROGRESS"


def production_check(s: Session, strategy_id: str, config_hash: str | None = None,
                     artifact_sha256: str | None = None, config_dir: Path | None = None) -> tuple[bool, str]:
    """Gate used by the registry lifecycle and ML activation: a genuine PASS of the strategy's CURRENT registration,
    bound to the exact configuration (registry config hash) or model artifact being promoted, and still matching
    the current evaluation code and paper / risk / protocol configuration (rebuilt manifest digest)."""
    reg = s.scalars(select(ProspectiveRegistrationRow).where(ProspectiveRegistrationRow.strategy_id == strategy_id)
                    .order_by(ProspectiveRegistrationRow.version.desc())).first()
    if reg is None:
        return False, "no prospective registration"
    if config_hash is not None and reg.manifest.get("config_hash") != config_hash:
        return False, "the prospective PASS belongs to another configuration than the version being promoted"
    if artifact_sha256 is not None and \
            (reg.manifest.get("model_artifacts") or {}).get("artifact_sha256") != artifact_sha256:
        return False, "the prospective PASS belongs to another model artifact"
    from ..config import REPO_ROOT
    try:
        now_digest = canonical_digest(rebuild_manifest(reg.manifest, config_dir or REPO_ROOT / "config"))
    except (ProspectiveError, KeyError, OSError, TypeError) as exc:
        return False, f"frozen manifest can't be compared with the current configuration ({type(exc).__name__})"
    if now_digest != reg.manifest_digest:
        return False, ("code or configuration changed since the prospective registration (engine, costs, risk "
                       "policy, sizing, acceptance or protocol): a new version must be validated")
    return _eligible(s, reg)


_SRC = Path(__file__).resolve().parents[1]
COMPOSED_CODE = [_SRC / "research" / "spec.py", _SRC / "strategies" / "base.py", _SRC / "strategies" / "indicators.py",
                 _SRC / "backtesting" / "engine.py", _SRC / "backtesting" / "costs.py"]


def composed_manifest(strategy_id: str, spec: dict, params: dict, config_dir: Path, *, kind: str = "deterministic",
                      code_digest: str | None = None, model_artifacts: dict | None = None,
                      config_hash: str | None = None) -> dict:
    """Manifest of a grammar-composed strategy (paper engine): signal code + evaluation code digests, the spec
    (feature definitions) and parameters. AI code strategies pass their sandboxed code digest; ML strategies their
    model artifact digests."""
    return freeze_manifest(strategy_id=strategy_id, kind=kind, timeframe=spec["timeframe"],
                           code_digest=code_digest or file_digest(COMPOSED_CODE), features=spec, params=params,
                           config_dir=config_dir, model_artifacts=model_artifacts, config_hash=config_hash,
                           code_scope="given" if code_digest else "composed")


def rebuild_manifest(reg_manifest: dict, config_dir: Path) -> dict:
    """The manifest the frozen strategy would have if frozen NOW: same strategy fields, current evaluation code (for
    composed strategies), current paper/risk/protocol configuration. Differs from the frozen one after any change of
    engine, costs, risk policy, sizing, acceptance criteria or protocol."""
    m = {k: v for k, v in reg_manifest.items() if k not in ("_schedule", "_restart")}
    rb = m.get("rebuild")
    if not isinstance(rb, dict):
        raise ProspectiveError("manifest can't be rebuilt (no rebuild information): fail closed")
    return freeze_manifest(
        strategy_id=m["strategy_id"], kind=m["kind"], timeframe=m["timeframe"],
        code_digest=file_digest(COMPOSED_CODE) if rb.get("code") == "composed" else m["code_digest"],
        features=m["features"], params=m["params"], config_dir=config_dir,
        model_artifacts=m.get("model_artifacts") or None, sizing=None if rb.get("sizing") == "paper_config"
        else m["sizing"], instruments=m.get("instruments"), extra=m.get("extra"), config_hash=m.get("config_hash"),
        code_scope=rb.get("code", "given"))
