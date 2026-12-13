"""Trusted, append-only forward-validation evidence written by the deterministic Paper Performance Auditor.

Consumers that gate capital or promotion (§26 Full Autonomy Mode) read forward evidence ONLY from this table, never
from caller-supplied values. A row is bound to the exact strategy, frozen configuration hash and forward start; it
records whether the auditor found the strategy eligible (forward PASS, no suspension reasons)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, event
from sqlalchemy.orm import Mapped, mapped_column

from ..registry.db import Base, utcnow


class ForwardEvidenceRow(Base):
    __tablename__ = "forward_evidence"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    strategy_id: Mapped[str] = mapped_column(String(64), index=True)
    config_hash: Mapped[str] = mapped_column(String(64))
    forward_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    forward_days: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(32))           # PASS | FAIL | INSUFFICIENT_DATA | DATA_* ...
    eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    kind: Mapped[str] = mapped_column(String(48), default="paper_forward")
    source: Mapped[str] = mapped_column(String(64), default="paper_auditor")
    report: Mapped[dict] = mapped_column(JSON, default=dict)


@event.listens_for(ForwardEvidenceRow, "before_update")
@event.listens_for(ForwardEvidenceRow, "before_delete")
def _append_only(*_):
    raise PermissionError("forward evidence is append-only")
