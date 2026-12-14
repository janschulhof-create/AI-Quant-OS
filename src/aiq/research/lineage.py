"""Contamination lineage audit (data contamination policy v1, owner instruction 2026-12-14 08:57 local, item 2).

Before policy v1 the research agents were sent literature published during the sealed holdout period. This module
reconstructs, from the platform's own records, every research artefact downstream of that exposure and records it in
the append-only exposure ledger (`information_exposures`, channel `contamination_lineage`). Nothing is deleted or
changed: the audit only ADDS records.

Lineage statuses
- `contaminated_holdout_literature`: a reconstructable path from post-holdout, undated or repository material that
  was sent to an LLM (research_material status SENT_TO_LLM) to the artefact;
- `potentially_contaminated_unreconstructable`: an LLM-derived artefact created before the policy took effect whose
  inputs cannot be reconstructed reliably (conservative classification).
Every LLM-assisted artefact also carries the unremovable `llm_model_knowledge` exposure.

Consequence: these artefacts are never independent historical validation evidence (the exposure ledger makes
`holdout_evidence_status` return the direct-exposure label); they stay usable in the research lane and must pass
prospective validation like everything else.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from .information_policy import InformationPolicy
from .provenance import ExposureLedger, ExposureRow

CHANNEL = "contamination_lineage"
DIRECT = "contaminated_holdout_literature"
CONSERVATIVE = "potentially_contaminated_unreconstructable"
PRODUCTION_STATES = {"PAPER_TRADING", "LIVE_CANDIDATE", "LIVE_APPROVED", "ACTIVE"}


def _j(v):
    if v is None or isinstance(v, dict | list):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return v


def _t(v) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, str):
        v = datetime.fromisoformat(v)
    return v if v.tzinfo else v.replace(tzinfo=UTC)


class LineageAudit:
    def __init__(self, sf: sessionmaker[Session], policy: InformationPolicy):
        self.sf, self.pol = sf, policy
        self.tables = set(sa_inspect(sf.kw["bind"]).get_table_names())

    def _has(self, s: Session, table: str, col: str) -> bool:
        return table in self.tables and col in {c["name"] for c in sa_inspect(self.sf.kw["bind"]).get_columns(table)}

    def _rows(self, s: Session, table: str, cols: str) -> list[dict]:
        if table not in self.tables:
            return []
        return [dict(r._mapping) for r in s.execute(text(f"SELECT {cols} FROM {table}"))]  # noqa: S608  # nosec B608 - fixed internal names

    def run(self) -> dict:
        """Reconstruct the lineage. Returns {artefacts: {id: {...}}, summary, promotion_check}. Read-only."""
        eff = self.pol.effective_from
        art: dict[str, dict] = {}

        def mark(kind: str, aid: str, status: str, reason: str, parents: list[str] | None = None, **extra):
            key = f"{kind}:{aid}"
            prev = art.get(key)
            if prev is None or (prev["lineage_status"] == CONSERVATIVE and status == DIRECT):
                art[key] = {"kind": kind, "id": str(aid), "lineage_status": status, "reason": reason,
                            "parents": sorted(set(parents or [])), **extra}

        with self.sf() as s:
            material = self._rows(s, "research_material", "url, source, published_at, cycle, status")
            sent = [m for m in material if m["status"] == "SENT_TO_LLM"]
            _, excluded = self.pol.screen_literature([{"url": m["url"], "provider": m["source"],
                                                       "published_at": m["published_at"]} for m in sent])
            bad = {e["url"]: e["excluded_reason"] for e in excluded}
            bad_ai_runs, bad_loop_cycles = set(), set()
            for m in sent:
                if m["url"] in bad:
                    mark("material", m["url"], DIRECT, bad[m["url"]], provider=m["source"],
                         published_at=str(m["published_at"]))
                    (bad_ai_runs if (m["cycle"] or 0) < 0 else bad_loop_cycles).add(abs(m["cycle"] or 0))

            # AI research runs and their hypotheses
            cols = "n, started_at, sources, hypotheses" + (", availability" if self._has(s, "ai_research_runs",
                                                                                      "availability") else "")
            runs = self._rows(s, "ai_research_runs", cols)
            queued_by: dict[str, str] = {}
            for r in runs:
                n, started = r["n"], _t(r["started_at"])
                if ((_j(r.get("availability")) or {}).get("lane") or "historical") == "prospective":
                    continue                    # intended contemporary research: labelled by the lane, not here
                urls = {x.get("url") for x in (_j(r["sources"]) or []) if isinstance(x, dict)}
                hit = sorted(u for u in urls if u in bad)
                if n in bad_ai_runs or hit:
                    mark("ai_run", n, DIRECT, f"{len(hit)} post-holdout/undated/repository item(s) sent to the LLM",
                         [f"material:{u}" for u in hit])
                elif started is not None and started < eff:
                    mark("ai_run", n, CONSERVATIVE, "pre-policy AI run; literature unscreened")
                else:
                    continue
                st = art[f"ai_run:{n}"]["lineage_status"]
                hyps = _j(r["hypotheses"]) or {}
                results = [h.get("result") or {} for h in (hyps.get("hypotheses") or [])] + \
                    list(hyps.get("submitted") or [])
                for res in results:
                    hid = res.get("strategy_id")
                    if hid:
                        mark("hypothesis", hid, st, "hypothesis of an affected AI run", [f"ai_run:{n}"])
                    for q in res.get("queued_candidates") or []:     # grammar candidates the hypothesis queued
                        queued_by[q] = f"hypothesis:{hid}" if hid else f"ai_run:{n}"

            # AI strategies (designs, generated code, generalisations)
            for a in self._rows(s, "ai_strategies", "id, run, hypothesis_id, code_hash, strategy_id, created_at"):
                parent = f"ai_run:{a['run']}"
                if parent in art:
                    mark("ai_strategy", a["id"], art[parent]["lineage_status"], "designed/coded in an affected run",
                         [parent, f"hypothesis:{a['hypothesis_id']}"], code_hash=a["code_hash"],
                         registry_strategy_id=a["strategy_id"])
                elif _t(a["created_at"]) and _t(a["created_at"]) < eff:
                    mark("ai_strategy", a["id"], CONSERVATIVE, "pre-policy AI strategy")

            # grammar extensions (derived signal features) and their adoptions
            for g in self._rows(s, "grammar_extensions", "id, ai_strategy_id, code_hash"):
                p = f"ai_strategy:{g['ai_strategy_id']}"
                if p in art:
                    mark("grammar_extension", g["id"], art[p]["lineage_status"], "derived feature from an affected "
                         "AI strategy", [p], code_hash=g["code_hash"])
            for ad in self._rows(s, "research_adoptions", "id, component_id, event"):
                p = f"grammar_extension:{ad['component_id']}"
                if p in art:
                    mark("adoption", ad["id"], art[p]["lineage_status"], f"adoption event {ad['event']} of an "
                         "affected component", [p])

            # candidates and registry strategies
            ext_ids = [a["id"] for a in art.values() if a["kind"] == "grammar_extension"]
            ai_reg = {a["registry_strategy_id"]: k for k, a in art.items()
                      if a["kind"] == "ai_strategy" and a.get("registry_strategy_id")}
            for c in self._rows(s, "research_candidates", "fingerprint, strategy_id, origin, spec, created_at"):
                spec = json.dumps(_j(c["spec"]), default=str)
                uses = [e for e in ext_ids if e in spec]
                created = _t(c["created_at"])
                if c["strategy_id"] in queued_by and queued_by[c["strategy_id"]] in art:
                    p = queued_by[c["strategy_id"]]
                    mark("candidate", c["strategy_id"], art[p]["lineage_status"], "grammar candidate queued by an "
                         "affected hypothesis", [p])
                elif c["strategy_id"] in ai_reg:
                    p = ai_reg[c["strategy_id"]]
                    mark("candidate", c["strategy_id"], art[p]["lineage_status"], "AI candidate of an affected "
                         "strategy", [p])
                elif uses:
                    st = DIRECT if any(art[f"grammar_extension:{e}"]["lineage_status"] == DIRECT for e in uses) \
                        else CONSERVATIVE
                    mark("candidate", c["strategy_id"], st, "uses an affected derived feature",
                         [f"grammar_extension:{e}" for e in uses])
                elif self.pol.lineage(c["origin"]) != "historical" and created is not None and created < eff:
                    mark("candidate", c["strategy_id"], CONSERVATIVE,
                         "pre-policy LLM-proposed candidate; source hypothesis not reconstructable per item",
                         loop_cycles_with_holdout_literature=sorted(bad_loop_cycles))
            cand_ids = {a["id"] for a in art.values() if a["kind"] == "candidate"}
            states = {r["id"]: r["state"] for r in self._rows(s, "strategies", "id, state")}
            for sid in sorted(cand_ids):
                if sid in states:
                    mark("strategy", sid, art[f"candidate:{sid}"]["lineage_status"], "registry entry of an affected "
                         "candidate", [f"candidate:{sid}"], state=states[sid])

            # optimisation / evaluation decisions in the experiment ledger
            exps: dict[str, list[int]] = {}
            for e in self._rows(s, "experiments", "seq, strategy_id, kind"):
                if e["strategy_id"] in cand_ids:
                    exps.setdefault(e["strategy_id"], []).append(e["seq"])
            for sid, seqs in exps.items():
                mark("experiments", sid, art[f"candidate:{sid}"]["lineage_status"], "ledgered optimisation/"
                     "validation decisions of an affected strategy", [f"candidate:{sid}"], seqs=seqs)

            # research memory and cached LLM outputs written before the policy took effect
            bad_keys = {u[:300] for u in bad}             # memory keys are truncated to 300 characters
            for m in self._rows(s, "research_memory", "id, kind, key, created_at"):
                created = _t(m["created_at"])
                if m["kind"] == "source" and m["key"] in bad_keys:
                    mark("memory", m["id"], DIRECT, "stored post-holdout/undated/repository source",
                         [f"material:{m['key']}"], memory_kind=m["kind"])
                elif m["kind"] in ("direction", "hypothesis", "observation", "opportunity") and created and \
                        created < eff:
                    mark("memory", m["id"], CONSERVATIVE, f"pre-policy LLM-derived {m['kind']}",
                         memory_kind=m["kind"])
            for c in self._rows(s, "llm_cache", "request_hash, created_at"):
                if _t(c["created_at"]) and _t(c["created_at"]) < eff:
                    mark("llm_cache", c["request_hash"], CONSERVATIVE, "pre-policy cached LLM output (prompt may "
                         "contain unscreened literature)")

            holdout = int(s.execute(text("SELECT count(*) FROM holdout_access_ledger")).scalar() or 0) \
                if "holdout_access_ledger" in self.tables else 0
        bypass = [a for a in art.values() if a["kind"] == "strategy" and a.get("state") in PRODUCTION_STATES]
        summary: dict[str, dict[str, int]] = {}
        for a in art.values():
            summary.setdefault(a["kind"], {}).setdefault(a["lineage_status"], 0)
            summary[a["kind"]][a["lineage_status"]] += 1
        return {"policy_version": self.pol.version, "effective_from": self.pol.effective_from.isoformat(),
                "artefacts": art, "summary": summary,
                "promotion_check": {"affected_strategies_in_production_states": bypass,
                                    "holdout_accesses": holdout, "ok": not bypass}}

    def record(self, report: dict) -> int:
        """Append the audit to the exposure ledger (idempotent: an artefact already recorded is skipped)."""
        ledger = ExposureLedger(self.sf, self.pol.version)
        with self.sf() as s:
            have: dict[str, set] = {}
            for r in s.scalars(select(ExposureRow).where(ExposureRow.channel == CHANNEL)):
                have.setdefault(r.artefact_id, set()).add((r.detail or {}).get("lineage_status"))
        n = 0
        for a in report["artefacts"].values():
            aid = a["id"] if a["kind"] == "candidate" else f"{a['kind']}:{a['id']}"   # candidates: bare strategy id
            if a["lineage_status"] in have.get(aid, set()) or DIRECT in have.get(aid, set()):
                continue                         # already recorded (a later upgrade to DIRECT is appended)
            ledger.record(a["kind"], aid, CHANNEL, "potentially_contaminated", None,
                          **{k: v for k, v in a.items() if k not in ("kind", "id")})
            have.setdefault(aid, set()).add(a["lineage_status"])
            n += 1
        return n
