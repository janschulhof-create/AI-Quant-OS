"""Automatic adoption of validated research components into an ISOLATED EXPERIMENTAL research registry.

Owner instruction (2026-12-13): routine owner approval is no longer required to reuse a research component. A
grammar extension (a sandboxed signal component written by the AI developer) is adopted automatically when every
deterministic check below passes. Adoption is research-only:

* it lets the research engine reuse the component (generalisation runs on the other symbols / timeframes, each one a
  new trial in the ledger that must pass the full validation independently);
* it does NOT change any lifecycle state, paper enrolment, ML model, kill switch, risk limit, validation threshold,
  autonomy mandate or deployment permission, and it never grants permission to execute orders. A strategy built
  from an adopted component reaches paper trading only through the unchanged validation + Critic path, and live
  trading only through the owner-signed path (`docs/SECURITY.md`).

Checks (fail closed; any failure leaves the extension PROPOSED for the owner and records the reasons):
 1. the extension is PROPOSED (an owner REJECTED or RETIRED component is never adopted automatically);
 2. sha256(code) equals the stored hash of the extension AND of its source AI strategy (no substitution);
 3. the CURRENT static sandbox contract accepts the code (`check_code`); a component that needs anything beyond
    the contract is a security-sensitive change and stays with the owner;
 4. recorded evidence: look-ahead check and static contract passed, process isolation recorded;
 5. the source strategy completed the full pipeline (status EVALUATED, verdict recorded, no Critic veto) with a hard
    gate pass fraction >= `grammar_extension_min_pass`, and its Critic review is in the experiment ledger;
 6. the experiment ledger verifies (recomputed hash chain);
 7. the holdout was never accessed for the source strategy;
 8. at most `max_per_day` automatic adoptions per UTC day (bounds the growth of the search space / trials).

Every decision (ADOPTED, REFUSED, RETIRED) is appended to the hash-chained, append-only `research_adoptions` log
under a database lock, and also ledgered as an experiment.
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field
from sqlalchemy import JSON, DateTime, Index, Integer, String, Text, event, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, ExperimentRow, HoldoutAccessRow, Registry, install_append_only

GENESIS = "0" * 64
SCOPE = "experimental_research"          # the only scope this registry can ever grant
ACTOR = "auto_adoption"


class AdoptionConfig(BaseModel):
    model_config = {"extra": "forbid"}
    enabled: bool = True
    max_per_day: int = Field(default=2, ge=0, le=20)
    min_pass_fraction: float | None = Field(default=None, ge=0.0, le=1.0)   # None: grammar_extension_min_pass


class ResearchAdoptionRow(Base):
    __tablename__ = "research_adoptions"
    __table_args__ = (Index("uq_research_adoptions_prev_hash", "prev_hash", unique=True),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    component_id: Mapped[str] = mapped_column(String(64), index=True)
    event: Mapped[str] = mapped_column(String(16))           # ADOPTED | REFUSED | RETIRED
    scope: Mapped[str] = mapped_column(String(32))           # always SCOPE
    code_hash: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(String(32))
    checks: Mapped[dict] = mapped_column(JSON)
    reason: Mapped[str] = mapped_column(Text, default="")
    prev_hash: Mapped[str] = mapped_column(String(64))
    record_hash: Mapped[str] = mapped_column(String(64))


@event.listens_for(ResearchAdoptionRow, "before_update")
@event.listens_for(ResearchAdoptionRow, "before_delete")
def _append_only(*_):
    raise PermissionError("research adoption records are append-only")


def _iso(dt: datetime) -> str:
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(UTC).isoformat(timespec="microseconds")


def record_hash(prev: str, ts: datetime, component_id: str, ev: str, scope: str, code_hash: str, actor: str,
                checks: dict, reason: str) -> str:
    body = json.dumps({"ts": _iso(ts), "component": component_id, "event": ev, "scope": scope, "code": code_hash,
                       "actor": actor, "checks": checks, "reason": reason}, sort_keys=True, separators=(",", ":"),
                      default=str)
    return hashlib.sha256((prev + body).encode()).hexdigest()


class ResearchAdoption:
    def __init__(self, sf: sessionmaker[Session], registry: Registry, cfg: AdoptionConfig, min_pass_default: float,
                 clock=lambda: datetime.now(UTC)):
        self.sf, self.reg, self.cfg, self.clock = sf, registry, cfg, clock
        self.min_pass = cfg.min_pass_fraction if cfg.min_pass_fraction is not None else min_pass_default
        bind = sf.kw["bind"]
        Base.metadata.create_all(bind, tables=[ResearchAdoptionRow.__table__])
        install_append_only(bind, ["research_adoptions"])

    # ---- log ---------------------------------------------------------------------------------------
    def events(self, component_id: str | None = None) -> list[ResearchAdoptionRow]:
        with self.sf() as s:
            q = select(ResearchAdoptionRow).order_by(ResearchAdoptionRow.id)
            rows = list(s.scalars(q))
        return [r for r in rows if component_id is None or r.component_id == component_id]

    def verify_log(self) -> bool:
        prev = GENESIS
        for e in self.events():
            if e.prev_hash != prev or e.scope != SCOPE or e.record_hash != record_hash(
                    prev, e.ts, e.component_id, e.event, e.scope, e.code_hash, e.actor, e.checks, e.reason):
                return False
            prev = e.record_hash
        return True

    def _append(self, s: Session, component_id: str, ev: str, code_hash: str, actor: str, checks: dict,
                reason: str) -> ResearchAdoptionRow:
        last = s.scalar(select(ResearchAdoptionRow).order_by(ResearchAdoptionRow.id.desc()).limit(1))
        prev = last.record_hash if last else GENESIS
        ts = self.clock()
        row = ResearchAdoptionRow(ts=ts, component_id=component_id, event=ev, scope=SCOPE, code_hash=code_hash,
                                  actor=actor, checks=checks, reason=reason[:2000], prev_hash=prev,
                                  record_hash=record_hash(prev, ts, component_id, ev, SCOPE, code_hash, actor, checks,
                                                          reason[:2000]))
        s.add(row)
        s.flush()
        return row

    # ---- policy ------------------------------------------------------------------------------------
    def assess(self, s: Session, ext, strat) -> dict[str, bool | str]:
        """Pure checks against stored, trusted records (never against caller-supplied evidence)."""
        from .sandbox import check_code
        checks: dict[str, bool | str] = {"proposed": ext.status == "PROPOSED"}
        digest = hashlib.sha256(ext.code.encode()).hexdigest()
        checks["code_hash"] = (strat is not None and digest == ext.code_hash == strat.code_hash
                               and ext.code == strat.code)
        try:
            check_code(ext.code)
            checks["sandbox_contract"] = True
        except Exception as exc:  # noqa: BLE001 - any contract violation refuses (security-sensitive)
            checks["sandbox_contract"] = False
            checks["sandbox_error"] = str(exc)[:300]
        ev = ext.evidence or {}
        checks["lookahead_and_isolation"] = bool(ev.get("lookahead_passed") and ev.get("static_contract")
                                                 and (strat is not None and strat.isolation))
        critic = (strat.critic or {}) if strat is not None else {}
        checks["full_pipeline"] = bool(strat is not None and strat.status == "EVALUATED" and strat.verdict
                                       and not critic.get("veto"))
        checks["pass_fraction"] = bool(strat is not None and strat.pass_fraction is not None
                                       and strat.pass_fraction >= self.min_pass)
        reg_id = strat.strategy_id if strat is not None else None
        checks["critic_review_ledgered"] = bool(reg_id) and bool(s.scalar(
            select(func.count()).select_from(ExperimentRow).where(ExperimentRow.strategy_id == reg_id,
                                                                  ExperimentRow.kind == "ai_critic_review")))
        checks["ledger_verified"] = self.reg.verify_ledger(session=s)[0]
        checks["holdout_untouched"] = bool(reg_id) and not s.scalar(
            select(func.count()).select_from(HoldoutAccessRow).where(HoldoutAccessRow.strategy_id == reg_id))
        day = self.clock().replace(hour=0, minute=0, second=0, microsecond=0)
        today = s.scalar(select(func.count()).select_from(ResearchAdoptionRow).where(
            ResearchAdoptionRow.event == "ADOPTED", ResearchAdoptionRow.actor == ACTOR,
            ResearchAdoptionRow.ts >= day, ResearchAdoptionRow.ts < day + timedelta(days=1)))
        checks["daily_budget"] = today < self.cfg.max_per_day
        return checks

    def consider(self, ext_id: str, decide) -> dict:
        """Assess one PROPOSED extension and adopt it automatically if every check passes. `decide(ext_id, adopt,
        actor, note)` is the engine's extension decision (sets ADOPTED, ledgers, queues generalisation runs)."""
        from ..execution.locks import lock
        from .ai_engine import AIStrategyRow, GrammarExtensionRow
        if not self.cfg.enabled:
            return {"id": ext_id, "adopted": False, "reason": "automatic adoption disabled"}
        with self.sf.begin() as s:
            lock(s, "research:adoption")
            ext = s.get(GrammarExtensionRow, ext_id)
            if ext is None:
                raise KeyError(ext_id)
            if ext.status != "PROPOSED":
                return {"id": ext_id, "adopted": False, "reason": f"status {ext.status}"}
            strat = s.get(AIStrategyRow, ext.ai_strategy_id)
            checks = self.assess(s, ext, strat)
            failed = sorted(k for k, v in checks.items() if v is False)
            if failed:
                prev = [e for e in self.events(ext_id) if e.event == "REFUSED"]
                if not prev or prev[-1].checks != checks:          # don't spam identical refusals
                    self._append(s, ext_id, "REFUSED", ext.code_hash, ACTOR, checks, "failed: " + ",".join(failed))
                return {"id": ext_id, "adopted": False, "failed_checks": failed, "checks": checks}
            self._append(s, ext_id, "ADOPTED", ext.code_hash, ACTOR, checks,
                         f"all checks passed; scope {SCOPE}; no lifecycle, paper, risk or deployment effect")
        out = decide(ext_id, True, ACTOR, f"automatic adoption into the {SCOPE} registry (checks: all passed)")
        return {"id": ext_id, "adopted": True, "scope": SCOPE, "checks": checks, **out}

    def retire(self, ext_id: str, actor: str, reason: str) -> dict:
        """Stop reusing an adopted component (research-only; the owner or the Critic). Already-queued generalisation
        runs keep their ledger records; no new ones are created."""
        from ..execution.locks import lock
        from .ai_engine import GrammarExtensionRow
        with self.sf.begin() as s:
            lock(s, "research:adoption")
            ext = s.get(GrammarExtensionRow, ext_id)
            if ext is None:
                raise KeyError(ext_id)
            ext.status, ext.decided_by, ext.note = "RETIRED", actor, reason[:2000]
            self._append(s, ext_id, "RETIRED", ext.code_hash, actor, {}, reason)
        self.reg.record_experiment(f"grammar:{ext_id}", ext.code_hash[:16], "-", "development",
                                   "grammar_extension_retired", {"extension": ext_id, "actor": actor,
                                                                 "reason": reason[:500]})
        return {"id": ext_id, "status": "RETIRED"}

    def registry(self) -> list[dict]:
        """The experimental research registry: currently adopted components (research scope only)."""
        latest: dict[str, ResearchAdoptionRow] = {}
        for e in self.events():
            if e.event in ("ADOPTED", "RETIRED"):
                latest[e.component_id] = e
        return [{"component": k, "scope": SCOPE, "code_hash": v.code_hash, "adopted_at": _iso(v.ts),
                 "actor": v.actor} for k, v in latest.items() if v.event == "ADOPTED"]
