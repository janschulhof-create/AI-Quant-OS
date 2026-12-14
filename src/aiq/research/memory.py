"""Persistent research memory: what has been investigated, why it failed, what looked promising, where it came from
and what remains unexplored. Updated deterministically after every cycle; read by the planner and by AI agents.

Kinds:
  hypothesis   one tested idea (structure or AI strategy) and its outcome
  failure      a validation gate and how often / where it fails
  weakness     an aggregated weakness of a strategy family (entry type, AI family)
  observation  a promising statistical observation (near miss), never a claim of edge
  regime       regime dependency of a family (bull/bear trend, high/low volatility) on DEVELOPMENT data
  source       a literature / code item with provenance (provider, query, URL, retrieval time)
  opportunity  an unexplored direction with a priority and its justification
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

import numpy as np
from sqlalchemy import JSON, DateTime, Float, Integer, String, Text, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, _clean, utcnow

KINDS = ("direction", "hypothesis", "failure", "weakness", "observation", "regime", "source", "opportunity")


LLM_TEXT_KINDS = ("observation", "opportunity")


def _utc(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=UTC)


class ResearchMemoryRow(Base):
    __tablename__ = "research_memory"
    __table_args__ = (UniqueConstraint("kind", "key", name="uq_memory_kind_key"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    key: Mapped[str] = mapped_column(String(300))
    title: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="OPEN")  # OPEN | REFUTED | SUPPORTED | USED | CLOSED
    priority: Mapped[float] = mapped_column(Float, default=0.0)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    provenance: Mapped[list] = mapped_column(JSON, default=list)
    times_seen: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ResearchMemory:
    def __init__(self, sf: sessionmaker[Session], clock=lambda: datetime.now(UTC), lane: str = "historical"):
        Base.metadata.create_all(sf.kw["bind"])
        self.sf, self.clock = sf, clock
        self.lane = lane            # research lane namespace (data contamination policy): historical | prospective

    def _key(self, key: str) -> str:
        """Prospective-lane entries live under their own keys, so they never update a historical-lane entry."""
        return key[:300] if self.lane == "historical" else f"{self.lane}:{key}"[:300]

    def in_lane(self, row: dict) -> bool:
        return ((row.get("evidence") or {}).get("lane") or "historical") == self.lane

    def remember(self, kind: str, key: str, title: str, body: str = "", *, status: str | None = None,
                 priority: float | None = None, evidence: dict | None = None, provenance: list | None = None) -> None:
        if kind not in KINDS:
            raise ValueError(kind)
        key = self._key(key)
        evidence = {**(evidence or {}), "lane": self.lane}
        with self.sf.begin() as s:
            row = s.scalar(select(ResearchMemoryRow).where(ResearchMemoryRow.kind == kind,
                                                            ResearchMemoryRow.key == key))
            if row is None:
                row = ResearchMemoryRow(kind=kind, key=key, title=title[:2000], body=body[:8000],
                                        status=status or "OPEN", priority=priority or 0.0,
                                        evidence=_clean(evidence or {}), provenance=_clean(provenance or []),
                                        times_seen=1, created_at=self.clock(), updated_at=self.clock())
                s.add(row)
                return
            row.title, row.body = title[:2000], (body or row.body)[:8000]
            if status:
                row.status = status
            if priority is not None:
                row.priority = priority
            if evidence:
                row.evidence = _clean({**(row.evidence or {}), **evidence})
            if provenance:
                seen = {json.dumps(p, sort_keys=True, default=str) for p in row.provenance or []}
                row.provenance = _clean(list(row.provenance or []) +
                                        [p for p in provenance if json.dumps(p, sort_keys=True, default=str) not in seen])
            row.times_seen = (row.times_seen or 0) + 1
            row.updated_at = self.clock()

    def items(self, kind: str | None = None, status: str | None = None, limit: int | None = None) -> list[dict]:
        with self.sf() as s:
            q = select(ResearchMemoryRow)
            if kind:
                q = q.where(ResearchMemoryRow.kind == kind)
            if status:
                q = q.where(ResearchMemoryRow.status == status)
            q = q.order_by(ResearchMemoryRow.priority.desc(), ResearchMemoryRow.updated_at.desc())
            if limit:
                q = q.limit(limit)
            return [{c.name: getattr(r, c.name) for c in ResearchMemoryRow.__table__.columns} for r in s.scalars(q)]

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.items():
            out[r["kind"]] = out.get(r["kind"], 0) + 1
        return out

    def is_known_failure(self, key: str) -> bool:
        """True if this exact hypothesis was already refuted (do not repeat without new evidence)."""
        with self.sf() as s:
            r = s.scalar(select(ResearchMemoryRow).where(ResearchMemoryRow.kind == "hypothesis",
                                                         ResearchMemoryRow.key == key[:300]))
        return r is not None and r.status == "REFUTED"

    # ---------------------------------------------------------------------------------------- curation
    def curate(self, candidates: list[dict], verdicts: list[dict], analysis: dict, untested_components: list[str],
               ai_strategies: list[dict] | None = None) -> dict:
        """Rebuild the derived memory from the current registry state (idempotent)."""
        for c in candidates:
            sp, m = c["spec"], c.get("metrics") or {}
            st = {"EVALUATED": "REFUTED" if c.get("verdict") == "REJECTED" else "SUPPORTED",
                  "DUPLICATE_BEHAVIOUR": "CLOSED", "FAILED": "CLOSED"}.get(c["status"], "OPEN")
            self.remember("hypothesis", c["fingerprint"], f"{c['strategy_id']}: {_desc(sp)}",
                          f"origin={c['origin']}; reason={c.get('reason', '')}", status=st,
                          evidence={"verdict": c.get("verdict"), "failed_hard": c.get("failed_hard"),
                                    "pass_fraction": c.get("pass_fraction"), "oos_sharpe": m.get("oos_sharpe"),
                                    "dsr": m.get("dsr"), "cycle": c.get("cycle")})
        for g, rate in (analysis.get("gate_failure_rate") or {}).items():
            by_tf = {tf: d.get(g) for tf, d in (analysis.get("by_timeframe") or {}).items()}
            self.remember("failure", g, f"gate {g} fails in {rate:.0%} of rejections",
                          f"by timeframe: {by_tf}", priority=rate, evidence={"rate": rate, "by_timeframe": by_tf})
        fam: dict[str, list[dict]] = {}
        for c in candidates:
            if c.get("pass_fraction") is not None:
                fam.setdefault(f"entry:{c['spec']['entry']}", []).append(c)
        for a in ai_strategies or []:
            if a.get("pass_fraction") is not None:
                fam.setdefault(f"ai_family:{a['family']}", []).append(a)
        for f, rows in fam.items():
            pf = [r["pass_fraction"] for r in rows]
            fails: dict[str, int] = {}
            for r in rows:
                for g in r.get("failed_hard") or []:
                    fails[g] = fails.get(g, 0) + 1
            top = sorted(fails.items(), key=lambda kv: -kv[1])[:3]
            weak = len(rows) >= 6 and float(np.mean(pf)) < 0.35 and max(pf) < 0.6
            self.remember("weakness", f, f"{f}: {len(rows)} tested, mean gates passed {np.mean(pf):.2f}, best {max(pf):.2f}",
                          f"most frequent failures: {top}", status="CLOSED" if weak else "OPEN",
                          priority=1.0 - float(np.mean(pf)),
                          evidence={"n": len(rows), "mean_pass": float(np.mean(pf)), "best_pass": max(pf),
                                    "top_failures": top, "exhausted": weak})
            regimes = [r["metrics"]["regime"] for r in rows if (r.get("metrics") or {}).get("regime")]
            if regimes:
                keys = sorted({k for g in regimes for k in g})
                agg = {k: round(float(np.nanmean([g.get(k, np.nan) for g in regimes])), 3) for k in keys}
                self.remember("regime", f, f"{f}: development Sharpe by regime {agg}",
                              "regimes: trend = close vs 200-bar SMA; vol = realised vol above/below its median "
                              "(both causal). Development data only.", evidence={"mean_sharpe_by_regime": agg,
                                                                                  "n": len(regimes)})
        for v in sorted(verdicts, key=lambda v: -v["pass_fraction"])[:10]:
            if v["pass_fraction"] >= 0.8:
                self.remember("observation", v["strategy_id"],
                              f"{v['strategy_id']} passed {v['pass_fraction']:.0%} of hard gates "
                              f"(OOS Sharpe {v.get('oos_sharpe')}) but failed {v['failed_hard']}",
                              "Near miss. Not evidence of edge: selected among many trials.",
                              priority=v["pass_fraction"], evidence=v)
        for comp in untested_components:
            self.remember("opportunity", f"untested:{comp}", f"grammar component {comp} not yet tested",
                          "deterministic engine", priority=0.5, status="OPEN")
        return self.counts()

    def add_sources(self, items: list[dict], cycle: int) -> int:
        n = 0
        for it in items:
            with self.sf() as s:
                exists = s.scalar(select(ResearchMemoryRow.id).where(ResearchMemoryRow.kind == "source",
                                                                     ResearchMemoryRow.key == it["url"][:300]))
            prov = {k: str(it.get(k)) for k in ("provider", "query", "retrieved_at", "url", "published_at")}
            self.remember("source", it["url"], it["title"], it["summary"][:2000], provenance=[prov],
                          evidence={"cycle": cycle, "provider": it.get("provider")})
            n += exists is None
        return n

    def context(self, max_chars: int = 6000, *, llm_text_not_before: datetime | None = None) -> str:
        """Compact memory summary for agent prompts (our own data, not untrusted text).

        `llm_text_not_before` (data contamination policy): observations and opportunities can be free LLM text
        (critic lessons, follow-up ideas); those created before the policy took effect may derive from unscreened
        post-holdout literature, so they are left out of prompts (kept in the table, never deleted)."""
        parts = [f"Research memory ({self.lane} lane, system-generated summary):"]
        cutoff = llm_text_not_before
        if cutoff is not None and cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=UTC)
        for kind, lim in (("failure", 6), ("weakness", 12), ("regime", 8), ("observation", 5), ("hypothesis", 0),
                          ("opportunity", 8)):
            lane_rows = [r for r in self.items(kind) if self.in_lane(r)]     # one lane's namespace only
            if cutoff is not None and kind in LLM_TEXT_KINDS and lim:
                rows = [r for r in lane_rows if _utc(r["created_at"]) >= cutoff][:lim]
            else:
                rows = lane_rows[:lim] if lim else []
            if kind == "hypothesis":
                parts.append(f"- hypotheses tested so far: {len(lane_rows)}")
                continue
            for r in rows:
                parts.append(f"- [{kind}/{r['status']}] {r['title']}")
        return "\n".join(parts)[:max_chars]


def _desc(sp: dict) -> str:
    return " ".join(f"{k}={v}" for k, v in sp.items())


def regime_sharpes(close, returns, ppy: int) -> dict:
    """Annualised Sharpe of strategy returns in causal regimes (labels use data up to the previous bar)."""
    import pandas as pd
    sma = close.rolling(200, min_periods=200).mean()
    vol = close.pct_change().rolling(30, min_periods=30).std()
    med = vol.expanding(min_periods=60).median()
    lab = pd.DataFrame({"trend": np.where(close > sma, "bull", "bear"), "vol": np.where(vol > med, "high_vol", "low_vol")},
                       index=close.index).shift(1).where(sma.shift(1).notna() & med.shift(1).notna())
    r = returns.reindex(close.index)
    out = {}
    for col in ("trend", "vol"):
        for lv in lab[col].dropna().unique():
            x = r[lab[col] == lv].dropna()
            out[lv] = float(x.mean() / x.std(ddof=1) * np.sqrt(ppy)) if len(x) > 20 and x.std() > 0 else float("nan")
    return out
