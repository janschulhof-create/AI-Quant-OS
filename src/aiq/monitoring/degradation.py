"""Strategy degradation detection (deterministic, no LLM). Part of the daily paper audit.

Question answered: has a paper strategy's edge disappeared? The validated out-of-sample Sharpe, cut by a haircut
(`expected_sharpe_haircut`, because backtests overstate future performance), is the in-control expectation; the
out-of-control hypothesis is a forward Sharpe of `degraded_sharpe` (default 0: no edge). Detection is a one-sided
Page CUSUM on the standardised daily returns of the FROZEN configuration after its forward start:

    z_t = clip(r_t / sigma_{t-1}, -z_clip, z_clip)      sigma_{t-1}: expanding std of forward days before t (causal)
    C_t = max(0, C_{t-1} + (mu0 - z_t) - k)              mu0 = expected daily Sharpe, k = (mu0 - mu1) / 2
    DEGRADED once max_t C_t >= h;  WATCH when C_T >= watch_fraction * h

h is chosen so that the in-control average run length (expected days between false alarms) equals
`target_false_alarm_days` (Siegmund's approximation for Gaussian increments). The first `burn_in_days` forward days
only estimate sigma. The protocol, mu0, mu1, k and h are frozen in an append-only reference record per strategy
configuration the first time it is checked, so a later config edit or later data never moves the goalposts.

Honest limits (measured, docs/evidence/STRATEGY_DEGRADATION_ACCEPTANCE.md): the detector is a slow backstop for edge
decay, not an early warning. Daily Sharpe differences are small, so with Gaussian returns a lost edge (validated
Sharpe 2 -> 0 or 1 -> 0) takes on average about 2.5 or 4.5 YEARS to alarm, while an edge that still performs as
expected alarms falsely about once per `target_false_alarm_days`. Fat tails, autocorrelation and volatility regime
shifts after the burn-in can shorten the false-alarm run length; the nominal value is an approximation, not a
guarantee. Fast, large losses are caught by the hard auditor limits (drawdown, shortfall), the preregistered
prospective looks and the risk engine. The reference is frozen at the first audit after enrolment (a config edit
before that audit applies). A DEGRADED verdict only SUSPENDS the paper strategy (lifecycle actor
`performance_auditor`); it never promotes anything, changes capital, limits or thresholds. Returns come from the
idealised backtest of the frozen configuration on post-freeze bars (same evidence kind as the forward contests);
paper-execution quality is audited separately by the shortfall check."""
from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from ..backtesting.costs import CostModel, ExecutionConstraints
from ..backtesting.engine import run_backtest
from ..config import load_yaml
from ..registry.db import Base, utcnow

OK, WATCH, DEGRADED = "OK", "WATCH", "DEGRADED"
INSUFFICIENT_DATA, NO_REFERENCE, ERROR = "INSUFFICIENT_DATA", "NO_REFERENCE", "ERROR"
SIEGMUND_OFFSET = 1.166      # 2 * 0.583: overshoot correction of the Gaussian random-walk boundary


class DetectionProtocol(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_sharpe_haircut: float = Field(gt=0, le=1.0)
    degraded_sharpe: float = Field(ge=-3.0, le=1.0)
    target_false_alarm_days: float = Field(ge=365, le=36500)
    burn_in_days: int = Field(ge=20, le=365)
    z_clip: float = Field(ge=2.0, le=10.0)
    watch_fraction: float = Field(gt=0, lt=1.0)


class ReplacementPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retire_suspended_after_days: int = Field(ge=7, le=365)
    max_attempts_per_slot: int = Field(ge=1, le=5)


class DegradationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    detection: DetectionProtocol
    replacement: ReplacementPolicy

    @model_validator(mode="after")
    def _sane(self):
        if self.detection.degraded_sharpe >= 0.5:
            raise ValueError("degraded_sharpe must describe a lost edge (< 0.5)")
        return self


def load_config(config_dir: Path) -> DegradationConfig:
    return DegradationConfig(**load_yaml(Path(config_dir) / "degradation.yaml"))


class DegradationReferenceRow(Base):
    """Frozen detection protocol and in-control expectation of one strategy configuration (immutable)."""
    __tablename__ = "degradation_references"
    __table_args__ = (UniqueConstraint("strategy_id", "config_hash", name="uq_degradation_reference"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy_id: Mapped[str] = mapped_column(String(64), index=True)
    config_hash: Mapped[str] = mapped_column(String(64))
    config_version: Mapped[int] = mapped_column(Integer)
    protocol: Mapped[dict] = mapped_column(JSON)
    validated_sharpe: Mapped[float] = mapped_column(Float)
    expected_sharpe: Mapped[float] = mapped_column(Float)      # annualised, after the haircut
    degraded_sharpe: Mapped[float] = mapped_column(Float)
    k: Mapped[float] = mapped_column(Float)                    # daily units of sigma
    h: Mapped[float] = mapped_column(Float)
    forward_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source: Mapped[str] = mapped_column(String(128))
    frozen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DegradationCheckRow(Base):
    """Every daily check (append-only), so a suspension can always be traced to its statistic."""
    __tablename__ = "degradation_checks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    strategy_id: Mapped[str] = mapped_column(String(64), index=True)
    reference_id: Mapped[int | None] = mapped_column(ForeignKey("degradation_references.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(24))
    statistic: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_statistic: Mapped[float | None] = mapped_column(Float, nullable=True)
    threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    days: Mapped[int] = mapped_column(Integer, default=0)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


@event.listens_for(DegradationReferenceRow, "before_update")
@event.listens_for(DegradationReferenceRow, "before_delete")
@event.listens_for(DegradationCheckRow, "before_update")
@event.listens_for(DegradationCheckRow, "before_delete")
def _append_only(*_):
    raise PermissionError("degradation records are append-only")


TABLES = ["degradation_references", "degradation_checks"]


# ---- statistics ------------------------------------------------------------------------------------------------
def siegmund_arl(k: float, h: float) -> float:
    """In-control average run length of C_t = max(0, C_{t-1} + X_t - k), X_t ~ N(0, 1) (Siegmund 1985)."""
    b = h + SIEGMUND_OFFSET
    if k <= 0:
        return b * b
    x = 2 * k * b
    return (math.expm1(x) - x) / (2 * k * k)


def cusum_threshold(k: float, target_arl: float) -> float:
    """Smallest h with siegmund_arl(k, h) >= target_arl (bisection; monotone in h)."""
    lo, hi = 0.0, 1.0
    while siegmund_arl(k, hi) < target_arl:
        hi *= 2
        if hi > 1e6:
            raise ValueError("no CUSUM threshold reaches the target run length")
    for _ in range(200):
        mid = (lo + hi) / 2
        if siegmund_arl(k, mid) < target_arl:
            lo = mid
        else:
            hi = mid
    return hi


def standardise(daily: np.ndarray, burn_in: int, z_clip: float) -> np.ndarray:
    """Causal z-scores: day t is scaled by the std of forward days strictly before t; the first `burn_in` days only
    estimate the scale. A zero prior scale (strategy flat so far) maps a loss to -z_clip and a gain to +z_clip."""
    out = []
    for t in range(burn_in, len(daily)):
        sd = float(np.std(daily[:t], ddof=1)) if t > 1 else 0.0
        r = float(daily[t])
        z = r / sd if sd > 0 else (0.0 if r == 0 else math.copysign(z_clip, r))
        out.append(min(max(z, -z_clip), z_clip))
    return np.asarray(out, dtype=float)


def cusum_path(z: np.ndarray, mu0: float, k: float) -> np.ndarray:
    c, out = 0.0, []
    for x in z:
        c = max(0.0, c + (mu0 - x) - k)
        out.append(c)
    return np.asarray(out, dtype=float)


def daily_forward_returns(df: pd.DataFrame, strat, costs: CostModel, start: pd.Timestamp, now: datetime,
                          initial_cash: float = 100_000.0) -> pd.Series:
    """Daily returns of the frozen configuration from its forward start; only complete UTC days before `now`."""
    from ..portfolio.champion_challenger import daily_returns
    res = run_backtest(df, strat.target_exposure(df), costs, ExecutionConstraints(), initial_cash, start=start)
    rets = res.returns[res.returns.index >= start]
    if not len(rets):
        return pd.Series(dtype=float)
    d = daily_returns(rets)
    return d[d.index < pd.Timestamp(now).floor("1D")]


# ---- monitor ---------------------------------------------------------------------------------------------------
class DegradationMonitor:
    def __init__(self, sf, config_dir: Path, costs: CostModel):
        self.sf, self.config_dir, self.costs = sf, Path(config_dir), costs
        from ..registry.db import install_append_only
        bind = sf.kw["bind"]
        Base.metadata.create_all(bind, tables=[DegradationReferenceRow.__table__, DegradationCheckRow.__table__])
        install_append_only(bind, TABLES)

    def _validated_sharpe(self, strategy_id: str) -> tuple[float | None, str]:
        """The Critic-evaluated out-of-sample Sharpe from the trusted candidate record (never paper results)."""
        from ..research.loop import CandidateRow
        with self.sf() as s:
            rows = list(s.scalars(select(CandidateRow).where(CandidateRow.strategy_id == strategy_id)))
        vals = [float(r.metrics["oos_sharpe"]) for r in rows
                if r.verdict == "APPROVED_FOR_PAPER" and isinstance(r.metrics, dict)
                and isinstance(r.metrics.get("oos_sharpe"), int | float) and math.isfinite(r.metrics["oos_sharpe"])]
        # the most conservative approved estimate if a strategy was evaluated more than once
        return (min(vals), "candidate oos_sharpe (APPROVED_FOR_PAPER)") if vals else (None, "no approved candidate")

    def reference(self, strategy_id: str, config_hash: str, forward_start: datetime) -> DegradationReferenceRow | None:
        with self.sf() as s:
            row = s.scalar(select(DegradationReferenceRow).where(
                DegradationReferenceRow.strategy_id == strategy_id, DegradationReferenceRow.config_hash == config_hash))
            if row is not None:
                s.expunge(row)
                return row
        cfg = load_config(self.config_dir)
        p = cfg.detection
        validated, source = self._validated_sharpe(strategy_id)
        if validated is None:
            return None
        expected = validated * p.expected_sharpe_haircut
        if expected <= p.degraded_sharpe:
            return None
        mu0, mu1 = expected / math.sqrt(365.0), p.degraded_sharpe / math.sqrt(365.0)
        k = (mu0 - mu1) / 2
        h = cusum_threshold(k, p.target_false_alarm_days)
        row = DegradationReferenceRow(
            strategy_id=strategy_id, config_hash=config_hash, config_version=cfg.version,
            protocol=p.model_dump(), validated_sharpe=validated, expected_sharpe=expected,
            degraded_sharpe=p.degraded_sharpe, k=k, h=h, forward_start=forward_start, source=source)
        try:
            with self.sf.begin() as s:
                s.add(row)
        except IntegrityError:      # a concurrent audit froze it first: use that one
            return self.reference(strategy_id, config_hash, forward_start)
        with self.sf() as s:
            fresh = s.get(DegradationReferenceRow, row.id)
            s.expunge(fresh)
            return fresh

    def last_status(self, strategy_id: str) -> str | None:
        with self.sf() as s:
            r = s.scalars(select(DegradationCheckRow.status).where(DegradationCheckRow.strategy_id == strategy_id)
                          .order_by(DegradationCheckRow.id.desc())).first()
        return r

    def check(self, strategy_id: str, config_hash: str, forward_start: datetime, strat, df: pd.DataFrame,
              now: datetime) -> dict:
        """Evaluate and record one check. Never raises for data or statistical problems (recorded as ERROR)."""
        ref, out = None, {"strategy_id": strategy_id, "evidence_kind": "prospective_theoretical_post_freeze"}
        try:
            ref = self.reference(strategy_id, config_hash, forward_start)
            if ref is None:
                out |= {"status": NO_REFERENCE, "reason": "no validated Sharpe above the degraded hypothesis; the "
                                                          "hard auditor limits still apply"}
            else:
                p = DetectionProtocol(**ref.protocol)
                start = pd.Timestamp(forward_start if forward_start.tzinfo else forward_start.replace(tzinfo=UTC))
                daily = daily_forward_returns(df, strat, self.costs, start, now)
                n = len(daily)
                out |= {"days": n, "expected_sharpe": ref.expected_sharpe, "degraded_sharpe": ref.degraded_sharpe,
                        "threshold": ref.h, "k": ref.k, "reference": ref.id}
                if n <= p.burn_in_days:
                    out |= {"status": INSUFFICIENT_DATA,
                            "reason": f"{n} forward days <= burn-in {p.burn_in_days}"}
                else:
                    z = standardise(daily.to_numpy(), p.burn_in_days, p.z_clip)
                    mu0 = ref.expected_sharpe / math.sqrt(365.0)
                    path = cusum_path(z, mu0, ref.k)
                    stat, peak = float(path[-1]), float(path.max())
                    mon = daily.iloc[p.burn_in_days:]       # the days the statistic monitors
                    realised = float(mon.mean() / mon.std(ddof=1) * math.sqrt(365)) if mon.std(ddof=1) > 0 else 0.0
                    alarm_day = str(daily.index[p.burn_in_days + int(np.argmax(path >= ref.h))].date()) \
                        if peak >= ref.h else None
                    status = DEGRADED if peak >= ref.h else (WATCH if stat >= p.watch_fraction * ref.h else OK)
                    out |= {"status": status, "statistic": stat, "max_statistic": peak,
                            "monitored_days": len(z), "realised_forward_sharpe": realised,
                            "first_alarm_day": alarm_day, "window": [str(daily.index[0]), str(daily.index[-1])]}
                    if status == DEGRADED:
                        out["reason"] = (f"degradation CUSUM {peak:.2f} >= {ref.h:.2f} (expected Sharpe "
                                         f"{ref.expected_sharpe:.2f} vs lost-edge {ref.degraded_sharpe:.2f}; "
                                         f"realised forward Sharpe {realised:.2f} over {n} days)")
        except Exception as exc:  # noqa: BLE001 - one strategy's problem never blocks the audit
            out |= {"status": ERROR, "reason": f"{type(exc).__name__}: {str(exc)[:300]}"}
        with self.sf.begin() as s:
            s.add(DegradationCheckRow(
                ts=now, strategy_id=strategy_id, reference_id=ref.id if ref is not None else None,
                status=out["status"], statistic=out.get("statistic"), max_statistic=out.get("max_statistic"),
                threshold=out.get("threshold"), days=int(out.get("days") or 0),
                detail={k: v for k, v in out.items() if k not in ("statistic", "max_statistic", "threshold")}))
        return out


def latest_checks(sf) -> list[dict]:
    """Latest check per strategy (for the CLI, dashboard and reports)."""
    from sqlalchemy import inspect
    if not inspect(sf.kw["bind"]).has_table(DegradationCheckRow.__tablename__):
        return []
    with sf() as s:
        rows = list(s.scalars(select(DegradationCheckRow).order_by(DegradationCheckRow.id)))
    last: dict[str, DegradationCheckRow] = {}
    for r in rows:
        last[r.strategy_id] = r
    return [{"strategy_id": r.strategy_id, "ts": str(r.ts), "status": r.status, "statistic": r.statistic,
             "max_statistic": r.max_statistic, "threshold": r.threshold, "days": r.days,
             "reason": (r.detail or {}).get("reason")} for r in last.values()]
