"""Information-exposure ledger (data contamination policy v1, docs/DATA_CONTAMINATION_POLICY.md).

Every research artefact (AI research run, candidate, strategy version) records which information channels it was
exposed to, with the information class and horizon of that exposure. The ledger is append-only. It records what
the platform can know; it cannot detect what an LLM knows internally, so `llm_model_knowledge` exposures are recorded
as `potentially_contaminated` whenever an LLM took part, never as clean.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime

from sqlalchemy import JSON, DateTime, Integer, String, event, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, utcnow

CHANNELS = ("llm_model_knowledge", "agent_memory", "research_publications", "market_intelligence", "news",
            "connector_responses", "derived_features", "cached_llm_outputs", "research_conversations",
            "strategy_generation_prompts", "market_data")
CLASSES = ("development", "validation", "holdout_sealed", "potentially_contaminated", "operational_monitoring",
           "prospective")
DIRECT = "supplementary_robustness_only:direct_llm_exposure"
INDIRECT = "supplementary_robustness_only:indirect_design_exposure"


class ExposureRow(Base):
    __tablename__ = "information_exposures"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    artefact_kind: Mapped[str] = mapped_column(String(32))          # ai_run | candidate | strategy_version
    artefact_id: Mapped[str] = mapped_column(String(128), index=True)
    channel: Mapped[str] = mapped_column(String(40))
    information_class: Mapped[str] = mapped_column(String(32))
    horizon: Mapped[str | None] = mapped_column(String(40), nullable=True)   # latest information time, if known
    policy_version: Mapped[int] = mapped_column(Integer)
    detail: Mapped[dict] = mapped_column(JSON)


@event.listens_for(ExposureRow, "before_update")
@event.listens_for(ExposureRow, "before_delete")
def _append_only(*_):
    raise PermissionError("information exposure records are append-only")


def digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


class ExposureLedger:
    def __init__(self, sf: sessionmaker[Session], policy_version: int):
        Base.metadata.create_all(sf.kw["bind"], tables=[ExposureRow.__table__])
        self.sf, self.version = sf, policy_version

    def record(self, artefact_kind: str, artefact_id: str, channel: str, information_class: str,
               horizon: str | None = None, **detail) -> None:
        if channel not in CHANNELS or information_class not in CLASSES:
            raise ValueError(f"unknown channel/class {channel}/{information_class}")
        with self.sf.begin() as s:
            s.add(ExposureRow(artefact_kind=artefact_kind, artefact_id=str(artefact_id)[:128], channel=channel,
                              information_class=information_class, horizon=horizon, policy_version=self.version,
                              detail=json.loads(json.dumps(detail, default=str))))

    def exposures(self, artefact_id: str) -> list[dict]:
        with self.sf() as s:
            rows = s.scalars(select(ExposureRow).where(ExposureRow.artefact_id == str(artefact_id))
                             .order_by(ExposureRow.id)).all()
        return [{"channel": r.channel, "class": r.information_class, "horizon": r.horizon, "kind": r.artefact_kind,
                 "policy_version": r.policy_version, "detail": r.detail} for r in rows]

    def holdout_evidence_status(self, *artefact_ids: str) -> str:
        """How a holdout result for these artefacts may be presented. The platform itself (grammar, baselines,
        code) was designed in 2026 with LLM assistance, so no historical holdout result is presented as definitive
        independent evidence; direct LLM exposure is named explicitly."""
        classes = {e["class"] for a in artefact_ids for e in self.exposures(a)}
        if "potentially_contaminated" in classes:
            return DIRECT
        return INDIRECT
