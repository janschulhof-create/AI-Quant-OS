"""Collection of external information with provenance, duplicate detection and point-in-time status."""
from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..agents.untrusted import INJECTION_PATTERNS
from ..config import load_yaml
from ..registry.db import Base
from ..research.sources import MultiSourceSearch, SourceError
from .models import IntelItemRow
from .sources import fetch


def canonical_url(u: str) -> str:
    if not u:
        return ""
    p = urlsplit(u)
    return urlunsplit(("https", p.netloc.lower().removeprefix("www."), p.path.rstrip("/"), "", ""))


def normalise_title(t: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", t.lower()).split())


def fingerprint(title: str, url: str) -> str:
    return hashlib.sha256(f"{normalise_title(title)}|{canonical_url(url)}".encode()).hexdigest()


def _tokens(t: str) -> set[str]:
    return {w for w in normalise_title(t).split() if len(w) > 2}


def jaccard(a: str, b: str) -> float:
    x, y = _tokens(a), _tokens(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def instruments_for(text: str, category: str, cfg: dict) -> list[str]:
    if category in cfg.get("market_wide_categories", []):
        return sorted(cfg["instruments"])
    low = text.lower()
    return sorted(sym for sym, kws in cfg["instruments"].items()
                  if any(re.search(rf"\b{re.escape(k)}\b", low) for k in kws))


class IntelCollector:
    def __init__(self, sf: sessionmaker[Session], config_dir, *, clock=lambda: datetime.now(UTC),
                 fetcher=fetch, conditions=None):
        Base.metadata.create_all(sf.kw["bind"], tables=[IntelItemRow.__table__])
        self.sf, self.clock, self.fetcher = sf, clock, fetcher
        self.cfg = load_yaml(config_dir / "intelligence" / "sources.yaml")
        self.conditions = conditions            # callable -> {symbol: regime} recorded as ingestion context
        fetchers = {s["id"]: self._fetcher(s) for s in self.cfg["sources"]}
        self.search = MultiSourceSearch(sf, list(fetchers), fetchers=fetchers, clock=clock,
                                        sleep=lambda _s: None, cooldown_seconds=1800)

    def _fetcher(self, source: dict):
        def f(_query: str, n: int, client: httpx.Client) -> list[dict]:
            return self.fetcher(source, client, self.clock(), int(self.cfg["max_response_bytes"]))[:n]
        return f

    def collect(self, only: list[str] | None = None) -> dict:
        report: dict = {"sources": {}, "new": 0, "duplicates": 0, "near_duplicates": 0}
        regimes = {}
        if self.conditions is not None:
            try:
                regimes = self.conditions()
            except Exception:  # noqa: BLE001 - context is optional
                regimes = {}
        for src in self.cfg["sources"]:
            if only and src["id"] not in only:
                continue
            if not self.search.available(src["id"]):
                report["sources"][src["id"]] = "cool-down after failures"
                continue
            try:
                items = self.search.call(src["id"], src.get("query", src["id"]), int(self.cfg["max_items_per_source"]))
            except SourceError as exc:
                report["sources"][src["id"]] = f"error: {str(exc)[:160]}"
                continue
            n = self._store(src, items, regimes, report)
            report["sources"][src["id"]] = f"ok: {len(items)} fetched, {n} new"
        return report

    def _store(self, src: dict, items: list[dict], regimes: dict, report: dict) -> int:
        now = self.clock()
        lag = timedelta(hours=float(self.cfg["pit_max_lag_hours"]))
        win = timedelta(hours=float(self.cfg["near_duplicate_window_hours"]))
        thr = float(self.cfg["near_duplicate_jaccard"])
        new = 0
        with self.sf.begin() as s:
            recent = s.execute(select(IntelItemRow.id, IntelItemRow.title, IntelItemRow.fingerprint)
                               .where(IntelItemRow.available_at >= now - win,
                                      IntelItemRow.duplicate_status == "unique")).all()
            seen = {fp for _, _, fp in recent}
            for it in items:
                fp = fingerprint(it["title"], it.get("url", ""))
                if fp in seen or s.scalar(select(IntelItemRow.id).where(IntelItemRow.fingerprint == fp).limit(1)):
                    report["duplicates"] += 1               # exact duplicates are counted, not stored again
                    continue
                dup_of = next((i for i, t, _ in recent if jaccard(t, it["title"]) >= thr), None)
                text = f"{it['title']}\n{it.get('summary', '')}"
                pub = it.get("published_at")
                pit = "point_in_time" if pub is not None and timedelta(0) <= now - pub <= lag else "prospective_only"
                if it.get("event_at") is not None:          # scheduled event: the schedule itself is what we know now
                    pit = "point_in_time"
                row = IntelItemRow(
                    source=src["id"], source_kind=src["kind"], category=src["category"], url=it.get("url", ""),
                    title=it["title"], summary=it.get("summary", ""), published_at=pub, ingested_at=now,
                    available_at=now, event_at=it.get("event_at"),
                    instruments=instruments_for(text, src["category"], self.cfg),
                    reliability=float(src["reliability"]), reliability_tier=src["tier"],
                    context={"values": it.get("values") or {}, "regimes_at_ingestion": regimes,
                             "request": {"source_url": src["url"], "kind": src["kind"]},
                             "publisher_timestamp_claimed": pub.isoformat() if pub else None},
                    fingerprint=fp, content_hash=hashlib.sha256(text.encode()).hexdigest(),
                    duplicate_status="near_duplicate" if dup_of else "unique", duplicate_of=dup_of,
                    pit_status=pit, injection_flags=[p.pattern for p in INJECTION_PATTERNS if p.search(text)])
                s.add(row)
                s.flush()
                seen.add(fp)
                if dup_of:
                    report["near_duplicates"] += 1
                else:
                    recent.append((row.id, row.title, fp))
                new += 1
        report["new"] += new
        return new


def items_available_at(sf: sessionmaker[Session], t: datetime, *, purpose: str, policy=None,
                       since: datetime | None = None, point_in_time_only: bool = True,
                       limit: int = 200) -> list[IntelItemRow]:
    """The ONLY point-in-time accessor for research: items this system held at time `t` (available_at <= t),
    excluding duplicates, and by default excluding prospective-only items. `purpose` must be one the information
    policy allows for Market Intelligence (operational monitoring or prospective research), never historical
    strategy development (config/information_policy.yaml)."""
    if policy is None:
        from ..config import REPO_ROOT
        from ..research.information_policy import InformationPolicy
        policy = InformationPolicy.load(REPO_ROOT / "config")
    policy.require_intel_purpose(purpose)
    q = select(IntelItemRow).where(IntelItemRow.available_at <= t, IntelItemRow.duplicate_status != "duplicate")
    if since is not None:
        q = q.where(IntelItemRow.available_at >= since)
    if point_in_time_only:
        q = q.where(IntelItemRow.pit_status == "point_in_time")
    with sf() as s:
        return list(s.scalars(q.order_by(IntelItemRow.available_at.desc()).limit(limit)))


def export_items(sf: sessionmaker[Session]) -> list[dict]:
    """Every stored item with all provenance columns (for evidence and transfer between environments)."""
    cols = [c.name for c in IntelItemRow.__table__.columns]
    with sf() as s:
        return [{c: getattr(r, c) for c in cols} for r in s.scalars(select(IntelItemRow).order_by(IntelItemRow.id))]
