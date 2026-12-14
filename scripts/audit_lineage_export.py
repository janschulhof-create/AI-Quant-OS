"""Contamination lineage audit of a committed database EXPORT (docs/evidence/real_llm/db_export.json, 2026-12-12 runs).

The original database of those runs no longer exists; the export is the only record. It is loaded into a temporary
SQLite database with the columns the audit reads, and `aiq.research.lineage.LineageAudit` runs unchanged. Fields the
export lacks are filled conservatively (candidate creation time = the export's last run, i.e. before the policy).
Research memory and the LLM cache were exported as counts only; they are reported as counts, all conservatively
potentially contaminated. Read-only with respect to the export.

    uv run python scripts/audit_lineage_export.py docs/evidence/real_llm/db_export.json
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from sqlalchemy import text

from aiq.config import REPO_ROOT
from aiq.registry.db import make_session_factory
from aiq.research.information_policy import InformationPolicy
from aiq.research.lineage import LineageAudit

DDL = [
    "CREATE TABLE research_material (url TEXT, source TEXT, published_at TEXT, cycle INTEGER, status TEXT)",
    "CREATE TABLE ai_research_runs (n INTEGER, started_at TEXT, sources TEXT, hypotheses TEXT)",
    "CREATE TABLE ai_strategies (id TEXT, run INTEGER, hypothesis_id TEXT, code_hash TEXT, strategy_id TEXT, "
    "created_at TEXT)",
    "CREATE TABLE grammar_extensions (id TEXT, ai_strategy_id TEXT, code_hash TEXT)",
    "CREATE TABLE research_candidates (fingerprint TEXT, strategy_id TEXT, origin TEXT, spec TEXT, created_at TEXT)",
]


def main(path: str) -> dict:
    exp = json.loads(Path(path).read_text())
    runs = exp["ai_research_runs"]
    last = max(r["started_at"] for r in runs)
    with tempfile.TemporaryDirectory() as d:
        sf = make_session_factory(f"sqlite:///{Path(d) / 'export.db'}")
        with sf.begin() as s:
            for q in DDL:
                s.execute(text(q))
            seen = set()
            for r in runs:
                s.execute(text("INSERT INTO ai_research_runs VALUES (:n, :t, :src, :h)"),
                          {"n": r["n"], "t": r["started_at"], "src": json.dumps(r.get("sources") or []),
                           "h": json.dumps(r.get("hypotheses") or {})})
                for x in r.get("sources") or []:
                    if isinstance(x, dict) and x.get("url") and x["url"] not in seen:
                        seen.add(x["url"])
                        s.execute(text("INSERT INTO research_material VALUES (:u, :p, :d, :c, 'SENT_TO_LLM')"),
                                  {"u": x["url"], "p": x.get("provider"), "d": x.get("published_at"),
                                   "c": -r["n"]})
            for a in exp["ai_strategies"]:
                s.execute(text("INSERT INTO ai_strategies VALUES (:i, :r, :h, :c, :s, :t)"),
                          {"i": a["id"], "r": a["run"], "h": a["hypothesis_id"], "c": a.get("code_hash"),
                           "s": a.get("strategy_id"), "t": a.get("created_at")})
            for g in exp["grammar_extensions"]:
                s.execute(text("INSERT INTO grammar_extensions VALUES (:i, :a, :c)"),
                          {"i": g["id"], "a": g["ai_strategy_id"], "c": g["code_hash"]})
            for c in exp["llm_candidates"]:
                s.execute(text("INSERT INTO research_candidates VALUES (:f, :s, :o, :p, :t)"),
                          {"f": c["fingerprint"], "s": c["strategy_id"], "o": c["origin"],
                           "p": json.dumps(c.get("spec")), "t": last})
        rep = LineageAudit(sf, InformationPolicy.load(REPO_ROOT / "config")).run()
    rep["not_reconstructable_counts"] = {
        "research_memory_by_kind_status": exp["memory_by_kind_status"],
        "llm_usage_calls": len(exp["llm_usage"]),
        "note": "memory and cache were exported as counts only: all pre-policy, potentially contaminated"}
    rep["export_holdout_access_count"] = exp["holdout_access_count"]
    return rep


if __name__ == "__main__":
    out = main(sys.argv[1])
    if "--details" not in sys.argv:
        out.pop("artefacts")
    print(json.dumps(out, indent=2, default=str))
