"""Market Intelligence tables.

intel_items       OBSERVED external information with full provenance (append-only). Point-in-time rule: research
                  may only use an item at time t if `available_at <= t`; `available_at` is the moment this system
                  first held the item (ingestion), never the publisher's claimed timestamp, which can be revised or
                  back-dated. Items ingested long after publication are `prospective_only` for their history.
intel_analyses    AI INTERPRETATION (append-only), always labelled as such, citing the item ids it used.
intel_conditions  DETERMINISTIC market measurements from verified market data (volatility, volume, liquidity,
                  regime), with the bar time they describe.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, Index, Integer, String, Text, event
from sqlalchemy.orm import Mapped, mapped_column

from ..registry.db import Base, utcnow


class IntelItemRow(Base):
    __tablename__ = "intel_items"
    __table_args__ = (Index("ix_intel_items_available_at", "available_at"),
                      Index("ix_intel_items_fingerprint", "fingerprint"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(64))              # configured source id
    source_kind: Mapped[str] = mapped_column(String(32))         # rss | gdelt | fear_greed | statuspage | ical
    category: Mapped[str] = mapped_column(String(32))            # news | macro | calendar | regulatory | ...
    url: Mapped[str] = mapped_column(String(500))
    title: Mapped[str] = mapped_column(String(500))
    summary: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # as claimed
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))   # earliest provable availability here
    event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # scheduled events
    instruments: Mapped[list] = mapped_column(JSON)
    reliability: Mapped[float] = mapped_column(Float)            # 0..1 from the source register
    reliability_tier: Mapped[str] = mapped_column(String(16))    # official | established | aggregator | community
    context: Mapped[dict] = mapped_column(JSON)                  # observed values, regime at ingestion, request
    fingerprint: Mapped[str] = mapped_column(String(64))         # sha256 of normalised title + canonical url
    content_hash: Mapped[str] = mapped_column(String(64))        # sha256 of the stored text
    duplicate_status: Mapped[str] = mapped_column(String(16))    # unique | duplicate | near_duplicate
    duplicate_of: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pit_status: Mapped[str] = mapped_column(String(24))          # point_in_time | prospective_only
    injection_flags: Mapped[list] = mapped_column(JSON)


class IntelAnalysisRow(Base):
    __tablename__ = "intel_analyses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    kind: Mapped[str] = mapped_column(String(32))                # ai_interpretation (never observed data)
    model: Mapped[str] = mapped_column(String(64))
    item_ids: Mapped[list] = mapped_column(JSON)                 # items the analysis was allowed to see
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sentiment: Mapped[float | None] = mapped_column(Float, nullable=True)       # -1..1
    uncertainty: Mapped[float | None] = mapped_column(Float, nullable=True)     # 0..1
    assessment: Mapped[dict] = mapped_column(JSON)               # validated structured output
    status: Mapped[str] = mapped_column(String(16))              # ok | skipped | failed


class IntelConditionRow(Base):
    __tablename__ = "intel_conditions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)   # computed at
    symbol: Mapped[str] = mapped_column(String(20), index=True)
    timeframe: Mapped[str] = mapped_column(String(8))
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))            # last bar used (bar close)
    dataset_id: Mapped[str] = mapped_column(String(64))
    metrics: Mapped[dict] = mapped_column(JSON)
    regime: Mapped[str] = mapped_column(String(32))
    regime_changed: Mapped[bool] = mapped_column(default=False)
    warnings: Mapped[list] = mapped_column(JSON)


@event.listens_for(IntelItemRow, "before_update")
@event.listens_for(IntelItemRow, "before_delete")
@event.listens_for(IntelAnalysisRow, "before_update")
@event.listens_for(IntelAnalysisRow, "before_delete")
@event.listens_for(IntelConditionRow, "before_update")
@event.listens_for(IntelConditionRow, "before_delete")
def _append_only(*_):
    raise PermissionError("market intelligence records are append-only")


APPEND_ONLY = ["intel_items", "intel_analyses", "intel_conditions"]
