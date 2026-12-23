"""§26 Full Autonomy Mode: disabled by default, owner-authorised, bounded by a mandate. Deterministic, no LLM.

What the mode can ever unlock (only while ACTIVE): promotion of a strategy that passed every deterministic gate and
independent prospective forward testing, and stage-ups of its capital inside the authorised mandate.
What it can NEVER do, authorised or not: raise the authorised capital, change hard risk limits, enable leverage or
short selling, expand financial permissions or change the deployment policy. Those stay owner-only.
Safety actions (suspend, retire, roll back, reduce allocation, engage the kill switch) are always allowed.

Integrity model (integration review of PR #11, docs/evidence/INTEGRATED_SYSTEM_ACCEPTANCE.md):
- Owner identity: `authorize` requires an Ed25519-signed owner token (security/owner_auth.py) whose scope names the
  exact mandate binding hash and validity. No CLI flag or in-process enum value is accepted as proof of identity.
- Authorisation log: append-only (ORM guard + PostgreSQL trigger), hash-chained. `verify_log` RECOMPUTES every record
  hash from the record's canonical content and the previous hash; a fork is impossible (UNIQUE prev_hash) and appends
  are serialised by a named database lock.
- Evidence: gated decisions read validation, version, paper enrolment, forward evidence, allocations and live counts
  from trusted persistent records; nothing evidential is accepted from the caller.
- Atomicity: `execute` re-evaluates status and evidence and records the allocation in ONE transaction under the same
  lock that `authorize` / `revoke` take, so concurrent actions cannot exceed the mandate and a revocation committed
  before the decision always wins. `permits_live` must be re-checked by any future live consumer before each order.
- Configuration is schema-validated (finite, non-negative, consistent values); an invalid configuration, an
  unavailable kill-switch state or a broken log fail closed for every risk-increasing action."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import JSON, DateTime, Float, Index, Integer, String, Text, event, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..execution.locks import NamedLockRow, lock
from ..registry.db import (
    Base,
    Registry,
    StrategyRow,
    StrategyVersionRow,
    TransitionRow,
    install_append_only,
    utcnow,
)
from ..registry.lifecycle import Actor, State
from ..security.owner_auth import OwnerAuthError, OwnerNonceRow, OwnerVerifier
from ..validation.evidence import ForwardEvidenceRow

GENESIS = "0" * 64
LOCK = "autonomy:mandate"


class Status(StrEnum):
    DISABLED = "DISABLED"
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"
    INVALIDATED = "INVALIDATED"      # mandate / risk limits changed, invalid config or broken log
    SUSPENDED = "SUSPENDED"          # kill switch engaged or its state unverifiable


NEVER_AUTONOMOUS = frozenset({"increase_capital", "change_risk_limits", "enable_leverage", "enable_short",
                              "expand_permissions", "change_deployment_policy", "withdraw_funds"})
ALWAYS_ALLOWED = frozenset({"suspend_strategy", "retire_strategy", "rollback", "reduce_allocation",
                            "engage_kill_switch", "paper_reallocate"})
GATED = frozenset({"promote_to_live", "stage_up"})


# ---- configuration schema -----------------------------------------------------------------------------------------
def _finite_nonneg(v: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
        raise ValueError("must be a finite, non-negative number")
    return float(v)


class Mandate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=False)
    max_capital_usd: float
    stages: list[float] = Field(min_length=1)
    min_forward_days_per_stage: int = Field(ge=1)
    max_live_strategies: int = Field(ge=0)
    symbols: list[str] = Field(min_length=1)
    risk_limits_file: str
    max_authorisation_days: int = Field(ge=1, le=365)
    max_forward_evidence_age_hours: float = 48.0

    @field_validator("max_capital_usd", "max_forward_evidence_age_hours")
    @classmethod
    def _num(cls, v):
        return _finite_nonneg(v)

    @field_validator("stages")
    @classmethod
    def _stages(cls, v):
        v = [_finite_nonneg(x) for x in v]
        if any(not 0 < x <= 1 for x in v) or any(b <= a for a, b in zip(v, v[1:], strict=False)):
            raise ValueError("stages must be strictly increasing fractions in (0, 1]")
        return v

    @field_validator("risk_limits_file")
    @classmethod
    def _file(cls, v):
        if "/" in v or "\\" in v or v.startswith(".") or not v.endswith(".yaml"):
            raise ValueError("risk_limits_file must be a plain *.yaml file name in config/risk/")
        return v


class AutonomyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    full_autonomy_mode: Literal["disabled", "enabled"]
    live_venue_available: bool
    mandate: Mandate

    @model_validator(mode="after")
    def _consistent(self):
        if self.full_autonomy_mode == "enabled" and self.mandate.max_capital_usd <= 0 and self.live_venue_available:
            raise ValueError("an enabled mode with a live venue needs a positive authorised capital")
        return self


# ---- persistent records ---------------------------------------------------------------------------------------------
class AutonomyEventRow(Base):
    __tablename__ = "autonomy_authorizations"
    __table_args__ = (Index("uq_autonomy_authorizations_prev_hash", "prev_hash", unique=True),)   # no forks
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    event: Mapped[str] = mapped_column(String(16))              # authorize | revoke
    actor: Mapped[str] = mapped_column(String(32))
    authorized_by: Mapped[str] = mapped_column(String(128))     # owner key id for authorize
    mandate: Mapped[dict] = mapped_column(JSON)
    binding_hash: Mapped[str] = mapped_column(String(64))       # mandate + risk-limits content
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    prev_hash: Mapped[str] = mapped_column(String(64))
    record_hash: Mapped[str] = mapped_column(String(64), unique=True)


class AutonomyAllocationRow(Base):
    """Append-only allocation journal; totals and live counts are derived from it inside the mandate lock."""
    __tablename__ = "autonomy_allocations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    action: Mapped[str] = mapped_column(String(32))
    strategy_id: Mapped[str] = mapped_column(String(64), index=True)
    version_id: Mapped[int] = mapped_column(Integer)
    config_hash: Mapped[str] = mapped_column(String(64))
    stage: Mapped[int] = mapped_column(Integer)
    amount_usd: Mapped[float] = mapped_column(Float)            # delta: + allocate, - reduce
    authorization_hash: Mapped[str] = mapped_column(String(64))
    binding_hash: Mapped[str] = mapped_column(String(64))
    risk_limits_version: Mapped[str] = mapped_column(String(32))
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)


@event.listens_for(AutonomyEventRow, "before_update")
@event.listens_for(AutonomyEventRow, "before_delete")
@event.listens_for(AutonomyAllocationRow, "before_update")
@event.listens_for(AutonomyAllocationRow, "before_delete")
def _append_only(*_):
    raise PermissionError("autonomy records are append-only")


@dataclass
class Decision:
    allowed: bool
    action: str
    status: Status
    reasons: list[str] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"allowed": self.allowed, "action": self.action, "status": self.status.value, "reasons": self.reasons,
                "evidence": self.evidence}


def _canonical(o) -> str:
    return json.dumps(o, sort_keys=True, separators=(",", ":"), default=str)


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _iso(dt: datetime | None) -> str | None:
    dt = _utc(dt)
    return dt.isoformat(timespec="microseconds") if dt else None


def record_hash(prev: str, ts: datetime, ev: str, actor: str, by: str, mandate: dict, binding: str,
                expires: datetime | None, reason: str) -> str:
    body = _canonical({"ts": _iso(ts), "event": ev, "actor": actor, "by": by, "mandate": mandate,
                       "binding": binding, "expires": _iso(expires), "reason": reason})
    return hashlib.sha256((prev + body).encode()).hexdigest()


class AutonomyMode:
    def __init__(self, sf: sessionmaker[Session], config_dir: Path, kill_switch_mode=None,
                 verifier: OwnerVerifier | None = None):
        self.sf, self.config_dir = sf, Path(config_dir)
        self.kill_switch_mode = kill_switch_mode          # callable -> current kill-switch mode; REQUIRED for ACTIVE
        self.verifier = verifier or OwnerVerifier(self.config_dir, sf)
        bind = sf.kw["bind"]
        Base.metadata.create_all(bind, tables=[AutonomyEventRow.__table__, AutonomyAllocationRow.__table__,
                                               NamedLockRow.__table__, OwnerNonceRow.__table__,
                                               ForwardEvidenceRow.__table__])
        install_append_only(bind, ["autonomy_authorizations", "autonomy_allocations", "owner_authorization_nonces"])

    # ---- configuration -----------------------------------------------------------------------
    def raw_config(self) -> dict:
        return yaml.safe_load((self.config_dir / "autonomy.yaml").read_text())

    def config(self) -> AutonomyConfig:
        """Schema-validated configuration; raises ValueError when invalid (callers fail closed)."""
        try:
            return AutonomyConfig.model_validate(self.raw_config())
        except ValidationError as exc:
            raise ValueError(f"config/autonomy.yaml invalid: {exc.errors()[0].get('msg')}") from None

    def _limits(self, cfg: AutonomyConfig) -> tuple[bytes, str]:
        raw = (self.config_dir / "risk" / cfg.mandate.risk_limits_file).read_bytes()
        return raw, str((yaml.safe_load(raw) or {}).get("version", "unknown"))

    def binding_hash(self, cfg: AutonomyConfig | None = None) -> str:
        cfg = cfg or self.config()
        limits, _ = self._limits(cfg)
        mandate = cfg.mandate.model_dump()
        return hashlib.sha256((_canonical(mandate) + hashlib.sha256(limits).hexdigest()).encode()).hexdigest()

    # ---- authorisation log ---------------------------------------------------------------------
    def _events(self, s: Session) -> list[AutonomyEventRow]:
        return list(s.scalars(select(AutonomyEventRow).order_by(AutonomyEventRow.id)))

    def events(self) -> list[AutonomyEventRow]:
        with self.sf() as s:
            return self._events(s)

    @staticmethod
    def _verify(evs: list[AutonomyEventRow]) -> bool:
        prev = GENESIS
        for e in evs:
            if e.prev_hash != prev:
                return False
            h = record_hash(prev, e.ts, e.event, e.actor, e.authorized_by, e.mandate, e.binding_hash, e.expires_at,
                            e.reason)
            if h != e.record_hash:
                return False
            prev = e.record_hash
        return True

    def verify_log(self) -> bool:
        """Recompute every record hash from its canonical content and the previous hash (not only the links)."""
        return self._verify(self.events())

    def _append(self, s: Session, ev: str, actor: str, authorized_by: str, mandate: dict, binding: str,
                expires_at: datetime | None, reason: str) -> AutonomyEventRow:
        """Caller holds the mandate lock inside transaction `s`."""
        last = s.scalar(select(AutonomyEventRow).order_by(AutonomyEventRow.id.desc()).limit(1))
        prev = last.record_hash if last else GENESIS
        ts = utcnow()
        row = AutonomyEventRow(ts=ts, event=ev, actor=actor, authorized_by=authorized_by, mandate=mandate,
                               binding_hash=binding, expires_at=expires_at, reason=reason, prev_hash=prev,
                               record_hash=record_hash(prev, ts, ev, actor, authorized_by, mandate, binding,
                                                       expires_at, reason))
        s.add(row)
        s.flush()
        return row

    def authorize(self, token: str, days: int, reason: str = "") -> dict:
        """Owner-only. `token` is an owner-signed authorisation with action `autonomy.authorize` and scope
        {"binding_hash": <current mandate + risk-limits binding>, "days": days}. Binds to the CURRENT config."""
        if not isinstance(token, str) or isinstance(days, bool) or not isinstance(days, int):
            raise OwnerAuthError("an owner-signed authorisation token (str) and integer days are required")
        cfg = self.config()
        if cfg.full_autonomy_mode != "enabled":
            raise PermissionError("config/autonomy.yaml has full_autonomy_mode: disabled; enable it first")
        if not 1 <= days <= cfg.mandate.max_authorisation_days:
            raise PermissionError(f"days must be within 1..{cfg.mandate.max_authorisation_days}")
        binding = self.binding_hash(cfg)
        with self.sf.begin() as s:
            lock(s, LOCK)
            auth = self.verifier.verify(token, "autonomy.authorize", {"binding_hash": binding, "days": days},
                                        session=s)
            if not self._verify(self._events(s)):
                raise PermissionError("authorisation log integrity check failed; refusing to extend a broken log")
            self._append(s, "authorize", Actor.OWNER.value, auth.key_id, cfg.mandate.model_dump(), binding,
                         utcnow() + timedelta(days=days), reason)
        return self.status_report()

    def revoke(self, actor: str, reason: str) -> dict:
        """Anyone (owner, risk guardian, auditor, system) may revoke: it only removes authority. Serialised with
        `execute`, so it takes effect before any later decision commits."""
        with self.sf.begin() as s:
            lock(s, LOCK)
            self._append(s, "revoke", str(actor)[:32], str(actor)[:128], {}, "", None, reason)
        return self.status_report()

    # ---- status ----------------------------------------------------------------------------------
    def _status(self, s: Session) -> tuple[Status, str, AutonomyEventRow | None]:
        try:
            cfg = self.config()
        except (ValueError, OSError) as exc:
            return Status.INVALIDATED, str(exc), None
        if cfg.full_autonomy_mode != "enabled":
            return Status.DISABLED, "disabled in config/autonomy.yaml (default)", None
        evs = self._events(s)
        if not evs:
            return Status.DISABLED, "no owner authorisation recorded", None
        if not self._verify(evs):
            return Status.INVALIDATED, "authorisation log integrity check failed", None
        last = evs[-1]
        if last.event == "revoke":
            return Status.REVOKED, f"revoked by {last.actor}: {last.reason}", last
        try:
            binding = self.binding_hash(cfg)
        except OSError as exc:
            return Status.INVALIDATED, f"risk limits unreadable: {exc}", last
        if last.binding_hash != binding:
            return Status.INVALIDATED, "mandate or risk limits changed since the owner's authorisation", last
        exp = _utc(last.expires_at)
        if exp is None or exp <= datetime.now(UTC):
            return Status.EXPIRED, f"authorisation expired at {_iso(exp)}", last
        try:
            ks = self.kill_switch_mode() if self.kill_switch_mode else None
        except Exception as exc:   # noqa: BLE001 - any failure to read the kill switch fails closed
            return Status.SUSPENDED, f"kill switch state unavailable: {exc}", last
        if ks is None:
            return Status.SUSPENDED, "kill switch state unverified", last
        if ks != "NORMAL":
            return Status.SUSPENDED, f"kill switch engaged ({ks})", last
        return Status.ACTIVE, f"authorised by key {last.authorized_by} until {_iso(exp)}", last

    def status(self) -> tuple[Status, str]:
        with self.sf() as s:
            st, why, _ = self._status(s)
        return st, why

    def status_report(self) -> dict:
        st, why = self.status()
        raw = self.raw_config()
        return {"status": st.value, "reason": why, "config_mode": raw.get("full_autonomy_mode"),
                "live_venue_available": bool(raw.get("live_venue_available")), "mandate": raw.get("mandate"),
                "log_events": len(self.events()), "log_verified": self.verify_log()}

    # ---- trusted evidence ----------------------------------------------------------------------------
    def _allocations(self, s: Session) -> dict[str, float]:
        rows = s.execute(select(AutonomyAllocationRow.strategy_id, func.sum(AutonomyAllocationRow.amount_usd))
                         .group_by(AutonomyAllocationRow.strategy_id)).all()
        return {sid: float(v or 0.0) for sid, v in rows}

    def _stage(self, s: Session, strategy_id: str) -> int:
        v = s.scalar(select(func.max(AutonomyAllocationRow.stage))
                     .where(AutonomyAllocationRow.strategy_id == strategy_id, AutonomyAllocationRow.amount_usd > 0))
        return -1 if v is None else int(v)

    def _evidence(self, s: Session, cfg: AutonomyConfig, strategy_id: str, version_id: int,
                  reasons: list[str]) -> dict:
        from ..execution.paper_engine import PaperEnrollmentRow, forward_period, pending_reinstatement
        ev: dict = {"strategy_id": strategy_id, "version_id": version_id}
        row = s.get(StrategyRow, strategy_id)
        ver = s.get(StrategyVersionRow, version_id)
        if row is None or ver is None or ver.strategy_id != strategy_id:
            reasons.append("unknown strategy or version (no trusted registry record)")
            return ev
        ev.update(state=row.state, config_hash=ver.config_hash, code_hash=ver.code_hash)
        validated = s.scalars(select(TransitionRow).where(
            TransitionRow.strategy_id == strategy_id, TransitionRow.to_state == State.VALIDATED.value,
            TransitionRow.actor == Actor.CRITIC.value, TransitionRow.version_id == version_id)
            .order_by(TransitionRow.id.desc())).first()
        if validated is None:
            reasons.append("no independent Critic validation recorded for this exact version")
        else:
            ev["validated_at"] = _iso(validated.ts)
        ok, n = Registry(self.sf).verify_ledger(session=s)
        ev["ledger"] = {"verified": ok, "records": n}
        if not ok:
            reasons.append("experiment ledger integrity check failed")
        enr = s.get(PaperEnrollmentRow, strategy_id)
        if enr is None or enr.config_hash != ver.config_hash:
            reasons.append("no paper enrolment of this exact frozen configuration")
            return ev
        if pending_reinstatement(s, strategy_id) is not None:
            reasons.append("owner reinstatement pending: the new forward period has not started")
        _, fstart, _ = forward_period(s, enr)      # a reinstated strategy starts from zero
        ev.update(symbol=enr.symbol, forward_start=_iso(fstart))
        if enr.symbol not in cfg.mandate.symbols:
            reasons.append(f"symbol {enr.symbol} outside the mandate")
        if validated is not None and _utc(fstart) <= _utc(validated.ts):
            reasons.append("forward period is not prospective (starts before the validation decision)")
        fe = s.scalars(select(ForwardEvidenceRow).where(
            ForwardEvidenceRow.strategy_id == strategy_id, ForwardEvidenceRow.config_hash == ver.config_hash,
            ForwardEvidenceRow.source == "paper_auditor").order_by(ForwardEvidenceRow.id.desc())).first()
        if fe is None:
            reasons.append("no forward evidence recorded by the performance auditor")
            return ev
        ev["forward_evidence_id"] = fe.id
        ev["forward_days"] = fe.forward_days
        if _utc(fe.forward_start) != _utc(fstart):
            reasons.append("forward evidence does not match the enrolment's forward start")
        if fe.forward_days < cfg.mandate.min_forward_days_per_stage:
            reasons.append(f"forward evidence {fe.forward_days} d < {cfg.mandate.min_forward_days_per_stage} d")
        if not fe.eligible or fe.status != "PASS":
            reasons.append(f"performance auditor has not confirmed forward performance (status {fe.status})")
        if datetime.now(UTC) - _utc(fe.ts) > timedelta(hours=cfg.mandate.max_forward_evidence_age_hours):
            reasons.append("forward evidence is stale")
        return ev

    # ---- decisions -------------------------------------------------------------------------------
    def _decide(self, s: Session, action: str, strategy_id: str | None, version_id: int | None,
                allocation_usd: float) -> Decision:
        st, why, last = self._status(s)
        if action in ALWAYS_ALLOWED:
            return Decision(True, action, st, ["safety action: always allowed"])
        if action in NEVER_AUTONOMOUS:
            return Decision(False, action, st, ["owner-only: never autonomous (§26)"])
        if action not in GATED:
            return Decision(False, action, st, [f"unknown action {action!r}: denied (fail closed)"])
        reasons: list[str] = []
        if st is not Status.ACTIVE:
            reasons.append(f"autonomy {st.value}: {why}")
        try:
            cfg = self.config()
        except ValueError as exc:
            return Decision(False, action, st, reasons + [str(exc)])
        m = cfg.mandate
        if not cfg.live_venue_available:
            reasons.append("no live execution path is available (Phase 7)")
        try:
            amt = _finite_nonneg(allocation_usd)
        except ValueError:
            return Decision(False, action, st, reasons + ["allocation must be a finite, non-negative number"])
        if amt <= 0:
            reasons.append("allocation must be positive")
        if not strategy_id or version_id is None:
            return Decision(False, action, st, reasons + ["strategy id and exact version are required"])
        ev = self._evidence(s, cfg, strategy_id, int(version_id), reasons)
        allocs = self._allocations(s)
        current = allocs.get(strategy_id, 0.0)
        cur_stage = self._stage(s, strategy_id)
        stage = 0 if action == "promote_to_live" else cur_stage + 1
        if action == "promote_to_live":
            if current > 0:
                reasons.append("strategy already holds a live allocation")
            if ev.get("state") != State.LIVE_CANDIDATE.value:
                reasons.append(f"strategy state {ev.get('state')} is not LIVE_CANDIDATE")
            live = sum(1 for v in allocs.values() if v > 0)
            if live >= m.max_live_strategies:
                reasons.append("maximum number of live strategies reached")
        elif current <= 0:
            reasons.append("stage_up needs an existing live allocation")
        if not 0 <= stage < len(m.stages):
            reasons.append(f"stage {stage} outside the mandate's {len(m.stages)} stages")
        else:
            cap = m.stages[stage] * m.max_capital_usd
            if current + amt > cap:
                reasons.append(f"allocation {current + amt} > stage {stage} cap {cap}")
        if sum(allocs.values()) + amt > m.max_capital_usd:
            reasons.append("total live allocation would exceed the authorised capital")
        _, limits_version = self._limits(cfg)
        ev.update(stage=stage, allocation_usd=amt, authorization_hash=last.record_hash if last else None,
                  binding_hash=last.binding_hash if last else None, risk_limits_version=limits_version,
                  config_version=cfg.version)
        return Decision(not reasons, action, st, reasons or ["within the authorised mandate"], ev)

    def check(self, action: str, strategy_id: str | None = None, version_id: int | None = None,
              allocation_usd: float = 0.0) -> Decision:
        """Read-only evaluation. Evidence comes from trusted records only; there are no evidence parameters."""
        with self.sf() as s:
            return self._decide(s, action, strategy_id, version_id, allocation_usd)

    def execute(self, action: str, strategy_id: str, version_id: int, allocation_usd: float) -> Decision:
        """Atomic decision + allocation record under the mandate lock (serialised with authorize / revoke)."""
        with self.sf.begin() as s:
            lock(s, LOCK)
            d = self._decide(s, action, strategy_id, version_id, allocation_usd)
            if d.allowed and action in GATED:
                e = d.evidence
                s.add(AutonomyAllocationRow(action=action, strategy_id=strategy_id, version_id=int(version_id),
                                            config_hash=e["config_hash"], stage=e["stage"],
                                            amount_usd=e["allocation_usd"], authorization_hash=e["authorization_hash"],
                                            binding_hash=e["binding_hash"],
                                            risk_limits_version=e["risk_limits_version"], evidence=e))
            elif d.allowed and action == "reduce_allocation":
                cur = self._allocations(s).get(strategy_id, 0.0)
                amt = min(_finite_nonneg(allocation_usd), cur)
                if amt > 0:
                    s.add(AutonomyAllocationRow(action=action, strategy_id=strategy_id, version_id=int(version_id),
                                                config_hash="", stage=self._stage(s, strategy_id), amount_usd=-amt,
                                                authorization_hash="", binding_hash="", risk_limits_version="",
                                                evidence={"reduced_usd": amt}))
            return d

    def permits_live(self, strategy_id: str) -> bool:
        """Must be re-checked by any live consumer before EACH risk-increasing order: False as soon as the mode is
        revoked, expired, invalidated or suspended, or the strategy holds no allocation."""
        with self.sf() as s:
            st, _, _ = self._status(s)
            return st is Status.ACTIVE and self._allocations(s).get(strategy_id, 0.0) > 0
