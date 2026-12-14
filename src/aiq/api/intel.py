"""Dashboard read model for Market Intelligence: observed data and AI interpretation kept apart."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, sessionmaker

from ..config import load_yaml
from .data import _jsonable, row_dict


def intelligence_view(sf: sessionmaker[Session], config_dir, *, limit: int = 200, category: str | None = None,
                      clock=lambda: datetime.now(UTC)) -> dict:
    from ..intelligence.models import IntelAnalysisRow, IntelConditionRow, IntelItemRow
    from ..research.sources import ConnectorHealthRow
    cfg = load_yaml(config_dir / "intelligence" / "sources.yaml")
    ids = [x["id"] for x in cfg["sources"]]
    now = clock()
    with sf() as s:
        q = select(IntelItemRow).where(IntelItemRow.duplicate_status != "duplicate")
        if category:
            q = q.where(IntelItemRow.category == category)
        items = [row_dict(r) for r in s.scalars(q.order_by(  # newest first by the EARLIER of claimed publication and ingestion,
                     case((IntelItemRow.published_at < IntelItemRow.available_at, IntelItemRow.published_at),
                          else_=IntelItemRow.available_at).desc(),  # so future-dated claims cannot pin items on top
                     IntelItemRow.id.desc()).limit(limit))]
        latest: dict = {}
        for r in s.scalars(select(IntelConditionRow).order_by(IntelConditionRow.id.desc()).limit(60)):
            latest.setdefault((r.symbol, r.timeframe), row_dict(r))
        history = [row_dict(r) for r in s.scalars(select(IntelConditionRow).where(IntelConditionRow.regime_changed)
                                                  .order_by(IntelConditionRow.id.desc()).limit(50))]
        analyses = [row_dict(r) for r in s.scalars(select(IntelAnalysisRow).order_by(IntelAnalysisRow.id.desc())
                                                   .limit(10))]
        health = {r.provider: row_dict(r) for r in s.scalars(select(ConnectorHealthRow)
                                                             .where(ConnectorHealthRow.provider.in_(ids)))}
        counts = dict(s.execute(select(IntelItemRow.source, func.count()).group_by(IntelItemRow.source)).all())
        last = dict(s.execute(select(IntelItemRow.source, func.max(IntelItemRow.available_at))
                              .group_by(IntelItemRow.source)).all())
        sentiment_obs = [row_dict(r) for r in s.scalars(select(IntelItemRow).where(IntelItemRow.category == "sentiment")
                                                        .order_by(IntelItemRow.available_at.desc()).limit(30))]
        upcoming = [row_dict(r) for r in s.scalars(select(IntelItemRow).where(IntelItemRow.event_at >= now,
                                                                              IntelItemRow.event_at <= now + timedelta(days=14))
                                                   .order_by(IntelItemRow.event_at).limit(30))]
    sources = []
    for x in cfg["sources"]:
        t = last.get(x["id"])
        t = t if t is None or t.tzinfo else t.replace(tzinfo=UTC)
        sources.append({"id": x["id"], "kind": x["kind"], "category": x["category"], "tier": x["tier"],
                        "reliability": x["reliability"], "url": x["url"], "items": counts.get(x["id"], 0),
                        "last_item_at": _jsonable(t), "age_hours": round((now - t).total_seconds() / 3600, 1) if t else None,
                        "health": health.get(x["id"])})
    return {"generated_at": _jsonable(now),
            "observed": {"label": "observed data from external sources and verified market data",
                         "conditions": sorted(latest.values(), key=lambda r: (r["symbol"], r["timeframe"])),
                         "regime_changes": history, "items": items, "sentiment_observations": sentiment_obs,
                         "upcoming_events": upcoming},
            "ai": {"label": "AI interpretation (Market Intelligence Agent); not observed data, not a trading signal",
                   "analyses": analyses},
            "sources": sources,
            "policy": {"point_in_time": "research may use an item only when available_at <= decision time; "
                                        "conditions describe holdout-period bars and are monitoring-only",
                       "trading": "no output of this module can place or size orders"}}
