"""§26 Full Autonomy Mode: disabled by default, owner-authorised, bounded by a mandate. Deterministic, no LLM.

What the mode can ever unlock (only while ACTIVE): promotion of a strategy that passed every deterministic gate and
independent forward testing, and stage-ups of its capital inside the authorised mandate.
What it can NEVER do, authorised or not: raise the authorised capital, change hard risk limits, enable leverage or
short selling, expand financial permissions or change the deployment policy. Those stay owner-only.
Safety actions (suspend, retire, roll back, reduce allocation, engage the kill switch) are always allowed.

Status is recomputed from (config, append-only hash-chained authorisation log, kill switch) on every check, so an
edit of the mandate or of the risk-limits file, an expiry, a revocation or an engaged kill switch takes effect at
once (fail closed)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from sqlalchemy import JSON, DateTime, Integer, String, Text, event, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, utcnow
from ..registry.lifecycle import Actor

GENESIS = "0" * 64


class Status(StrEnum):
    DISABLED = "DISABLED"
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"
    INVALIDATED = "INVALIDATED"      # mandate or risk limits changed after the authorisation
    SUSPENDED = "SUSPENDED"          # kill switch engaged


NEVER_AUTONOMOUS = frozenset({"increase_capital", "change_risk_limits", "enable_leverage", "enable_short",
                              "expand_permissions", "change_deployment_policy", "withdraw_funds"})
ALWAYS_ALLOWED = frozenset({"suspend_strategy", "retire_strategy", "rollback", "reduce_allocation",
                            "engage_kill_switch", "paper_reallocate"})
GATED = frozenset({"promote_to_live", "stage_up"})


class AutonomyEventRow(Base):
    __tablename__ = "autonomy_authorizations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    event: Mapped[str] = mapped_column(String(16))              # authorize | revoke
    actor: Mapped[str] = mapped_column(String(32))
    authorized_by: Mapped[str] = mapped_column(String(128))
    mandate: Mapped[dict] = mapped_column(JSON)
    binding_hash: Mapped[str] = mapped_column(String(64))       # mandate + risk-limits content
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    prev_hash: Mapped[str] = mapped_column(String(64))
    record_hash: Mapped[str] = mapped_column(String(64), unique=True)


@event.listens_for(AutonomyEventRow, "before_update")
@event.listens_for(AutonomyEventRow, "before_delete")
def _append_only(*_):
    raise PermissionError("autonomy authorisation log is append-only")


@dataclass
class Decision:
    allowed: bool
    action: str
    status: Status
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"allowed": self.allowed, "action": self.action, "status": self.status.value, "reasons": self.reasons}


def _canonical(o) -> str:
    return json.dumps(o, sort_keys=True, separators=(",", ":"), default=str)


class AutonomyMode:
    def __init__(self, sf: sessionmaker[Session], config_dir: Path, kill_switch_mode=None):
        self.sf, self.config_dir = sf, Path(config_dir)
        self.kill_switch_mode = kill_switch_mode          # callable -> current kill-switch mode name, optional
        Base.metadata.create_all(sf.kw["bind"], tables=[AutonomyEventRow.__table__])

    # ---- configuration -----------------------------------------------------------------------
    def config(self) -> dict:
        import yaml
        return yaml.safe_load((self.config_dir / "autonomy.yaml").read_text())

    def binding_hash(self, cfg: dict | None = None) -> str:
        cfg = cfg or self.config()
        limits = (self.config_dir / "risk" / cfg["mandate"]["risk_limits_file"]).read_bytes()
        return hashlib.sha256((_canonical(cfg["mandate"]) + hashlib.sha256(limits).hexdigest()).encode()).hexdigest()

    # ---- authorisation log ---------------------------------------------------------------------
    def events(self) -> list[AutonomyEventRow]:
        with self.sf() as s:
            return list(s.scalars(select(AutonomyEventRow).order_by(AutonomyEventRow.id)))

    def _append(self, ev: str, actor: str, authorized_by: str, mandate: dict, binding: str,
                expires_at: datetime | None, reason: str) -> None:
        with self.sf.begin() as s:
            last = s.scalar(select(AutonomyEventRow).order_by(AutonomyEventRow.id.desc()).limit(1))
            prev = last.record_hash if last else GENESIS
            ts = utcnow()
            body = _canonical({"ts": ts, "event": ev, "actor": actor, "by": authorized_by, "mandate": mandate,
                               "binding": binding, "expires": expires_at, "reason": reason})
            h = hashlib.sha256((prev + body).encode()).hexdigest()
            s.add(AutonomyEventRow(ts=ts, event=ev, actor=actor, authorized_by=authorized_by, mandate=mandate,
                                   binding_hash=binding, expires_at=expires_at, reason=reason, prev_hash=prev,
                                   record_hash=h))

    def verify_log(self) -> bool:
        prev = GENESIS
        for e in self.events():
            if e.prev_hash != prev:
                return False
            prev = e.record_hash
        return True

    def authorize(self, actor: Actor, authorized_by: str, days: int | None = None, reason: str = "") -> dict:
        """Owner-only. Binds the authorisation to the CURRENT mandate and risk-limits file."""
        if actor is not Actor.OWNER:
            raise PermissionError("only the owner can authorise Full Autonomy Mode")
        cfg = self.config()
        if cfg.get("full_autonomy_mode") != "enabled":
            raise PermissionError("config/autonomy.yaml has full_autonomy_mode: disabled; enable it first")
        cap = int(cfg["mandate"]["max_authorisation_days"])
        days = min(days or cap, cap)
        self._append("authorize", actor.value, authorized_by, cfg["mandate"], self.binding_hash(cfg),
                     datetime.now(UTC) + timedelta(days=days), reason)
        return self.status_report()

    def revoke(self, actor: str, reason: str) -> dict:
        """Anyone (owner, risk guardian, auditor, system) may revoke: it only removes authority."""
        self._append("revoke", actor, actor, {}, "", None, reason)
        return self.status_report()

    # ---- status ----------------------------------------------------------------------------------
    def status(self) -> tuple[Status, str]:
        cfg = self.config()
        if cfg.get("full_autonomy_mode") != "enabled":
            return Status.DISABLED, "disabled in config/autonomy.yaml (default)"
        evs = self.events()
        if not evs:
            return Status.DISABLED, "no owner authorisation recorded"
        if not self.verify_log():
            return Status.INVALIDATED, "authorisation log hash chain broken"
        last = evs[-1]
        if last.event == "revoke":
            return Status.REVOKED, f"revoked by {last.actor}: {last.reason}"
        if last.binding_hash != self.binding_hash(cfg):
            return Status.INVALIDATED, "mandate or risk limits changed since the owner's authorisation"
        exp = last.expires_at if last.expires_at.tzinfo else last.expires_at.replace(tzinfo=UTC)
        if exp <= datetime.now(UTC):
            return Status.EXPIRED, f"authorisation expired at {exp.isoformat()}"
        ks = self.kill_switch_mode() if self.kill_switch_mode else None
        if ks not in (None, "NORMAL"):
            return Status.SUSPENDED, f"kill switch engaged ({ks})"
        return Status.ACTIVE, f"authorised by {last.authorized_by} until {exp.isoformat()}"

    def status_report(self) -> dict:
        st, why = self.status()
        cfg = self.config()
        return {"status": st.value, "reason": why, "config_mode": cfg.get("full_autonomy_mode"),
                "live_venue_available": bool(cfg.get("live_venue_available")), "mandate": cfg["mandate"],
                "log_events": len(self.events()), "log_verified": self.verify_log()}

    # ---- decisions -------------------------------------------------------------------------------
    def check(self, action: str, **ctx) -> Decision:
        st, why = self.status()
        if action in ALWAYS_ALLOWED:
            return Decision(True, action, st, ["safety action: always allowed"])
        if action in NEVER_AUTONOMOUS:
            return Decision(False, action, st, ["owner-only: never autonomous (§26)"])
        if action not in GATED:
            return Decision(False, action, st, [f"unknown action {action!r}: denied (fail closed)"])
        cfg = self.config()
        m = cfg["mandate"]
        reasons = []
        if st is not Status.ACTIVE:
            reasons.append(f"autonomy {st.value}: {why}")
        if not cfg.get("live_venue_available"):
            reasons.append("no live execution path is available (Phase 7)")
        if not ctx.get("validation_passed"):
            reasons.append("deterministic validation gates not passed")
        if ctx.get("forward_days", 0) < m["min_forward_days_per_stage"]:
            reasons.append(f"forward evidence {ctx.get('forward_days', 0)} d < {m['min_forward_days_per_stage']} d")
        if ctx.get("auditor_ok") is not True:
            reasons.append("performance auditor has not confirmed forward performance")
        if ctx.get("symbol") not in m["symbols"]:
            reasons.append(f"symbol {ctx.get('symbol')} outside the mandate")
        stage = 0 if action == "promote_to_live" else int(ctx.get("current_stage", -1)) + 1
        if not 0 <= stage < len(m["stages"]):
            reasons.append(f"stage {stage} outside the mandate's {len(m['stages'])} stages")
        else:
            cap = m["stages"][stage] * m["max_capital_usd"]
            if ctx.get("allocation_usd", float("inf")) > cap:
                reasons.append(f"allocation {ctx.get('allocation_usd')} > stage {stage} cap {cap}")
        if ctx.get("total_live_allocation_usd", 0) + ctx.get("allocation_usd", 0) > m["max_capital_usd"]:
            reasons.append("total live allocation would exceed the authorised capital")
        if action == "promote_to_live":
            if ctx.get("live_strategies", 0) >= m["max_live_strategies"]:
                reasons.append("maximum number of live strategies reached")
            if ctx.get("is_challenger") and not ctx.get("beat_champion"):
                reasons.append("challenger has not beaten the champion in independent forward testing")
        return Decision(not reasons, action, st, reasons or ["within the authorised mandate"])
