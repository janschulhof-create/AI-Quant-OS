"""Contamination lineage audit (owner instruction 2026-12-14, item 2). All records here are SYNTHETIC test rows in a
minimal schema with the columns the audit reads."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from aiq.config import REPO_ROOT
from aiq.research.information_policy import InformationPolicy
from aiq.research.lineage import CONSERVATIVE, DIRECT, LineageAudit
from aiq.research.provenance import DIRECT as HOLDOUT_DIRECT
from aiq.research.provenance import ExposureLedger

PRE = "2026-12-12T20:00:00+00:00"     # before policy v1 took effect
POST = "2026-12-20T10:00:00+00:00"
BAD = "https://openalex.org/W-2025"   # SYNTHETIC
OK = "https://openalex.org/W-2021"

DDL = [
    "CREATE TABLE research_material (url TEXT, source TEXT, published_at TEXT, cycle INTEGER, status TEXT)",
    "CREATE TABLE ai_research_runs (n INTEGER, started_at TEXT, sources TEXT, hypotheses TEXT)",
    "CREATE TABLE ai_strategies (id TEXT, run INTEGER, hypothesis_id TEXT, code_hash TEXT, strategy_id TEXT, "
    "created_at TEXT)",
    "CREATE TABLE grammar_extensions (id TEXT, ai_strategy_id TEXT, code_hash TEXT)",
    "CREATE TABLE research_adoptions (id INTEGER, component_id TEXT, event TEXT)",
    "CREATE TABLE research_candidates (fingerprint TEXT, strategy_id TEXT, origin TEXT, spec TEXT, created_at TEXT)",
    "CREATE TABLE strategies (id TEXT, state TEXT)",
    "CREATE TABLE experiments (seq INTEGER, strategy_id TEXT, kind TEXT)",
    "CREATE TABLE research_memory (id INTEGER, kind TEXT, key TEXT, created_at TEXT)",
    "CREATE TABLE llm_cache (request_hash TEXT, created_at TEXT)",
    "CREATE TABLE holdout_access_ledger (id INTEGER)",
]


@pytest.fixture
def db(tmp_path):
    sf = sessionmaker(bind=create_engine(f"sqlite:///{tmp_path / 'l.db'}"))   # minimal schema, no ORM tables
    rows = {
        "research_material": [(BAD, "openalex", "2025-03-01", -2, "SENT_TO_LLM"),
                              (OK, "openalex", "2021-01-01", -1, "SENT_TO_LLM"),
                              ("https://github.com/x/y", "github", "2020-01-01", -1, "SENT_TO_LLM"),
                              ("https://openalex.org/W-2026", "openalex", "2026-06-01", -5, "PROSPECTIVE_LANE")],
        "ai_research_runs": [(1, PRE, json.dumps([{"url": OK}]), json.dumps({})),
                             (2, PRE, json.dumps([{"url": BAD}]),
                              json.dumps({"hypotheses": [{"result": {"strategy_id": "hyp:a", "queued_candidates": ["llm:q"]}}]})),
                             (3, POST, json.dumps([{"url": OK}]), json.dumps({}))],
        "ai_strategies": [("ai:2:0", 2, "hyp:a", "c" * 64, "ai_ccc:BTCUSDT:1d", PRE)],
        "grammar_extensions": [("ext:abc", "ai:2:0", "c" * 64)],
        "research_adoptions": [(1, "ext:abc", "ADOPTED")],
        "research_candidates": [("f1", "ai_ccc:BTCUSDT:1d", "ai", "{}", PRE),
                                ("f2", "gen:uses-ext", "generator", json.dumps({"entry": "ext:abc"}), POST),
                                ("f3", "llm:old", "llm", "{}", PRE),
                                ("f4", "gen:clean", "generator", "{}", PRE),
                                ("f5", "llm:new", "llm", "{}", POST),
                                ("f6", "llm:q", "llm", "{}", PRE)],
        "strategies": [("ai_ccc:BTCUSDT:1d", "REJECTED"), ("gen:uses-ext", "DISCOVERED"), ("gen:clean", "REJECTED")],
        "experiments": [(1, "ai_ccc:BTCUSDT:1d", "grid_dev"), (2, "ai_ccc:BTCUSDT:1d", "critic_verdict"),
                        (3, "gen:clean", "grid_dev")],
        "research_memory": [(1, "source", BAD, PRE), (2, "opportunity", "critic_idea:x", PRE),
                            (3, "failure", "f", PRE), (4, "opportunity", "critic_idea:y", POST)],
        "llm_cache": [("h1", PRE), ("h2", POST)],
    }
    with sf.begin() as s:
        for q in DDL:
            s.execute(text(q))
        for t, rs in rows.items():
            for r in rs:
                s.execute(text(f"INSERT INTO {t} VALUES ({', '.join(f':p{i}' for i in range(len(r)))})"),
                          {f"p{i}": v for i, v in enumerate(r)})
    return sf


def _audit(sf):
    return LineageAudit(sf, InformationPolicy.load(REPO_ROOT / "config"))


def test_contamination_propagates_downstream_and_is_classified_conservatively(db):
    rep = _audit(db).run()
    a = rep["artefacts"]
    assert a[f"material:{BAD}"]["lineage_status"] == DIRECT
    assert a["material:https://github.com/x/y"]["lineage_status"] == DIRECT        # repositories: content undated
    assert "material:https://openalex.org/W-2026" not in a                        # intended prospective-lane use
    assert a["ai_run:2"]["lineage_status"] == DIRECT
    assert a["ai_run:1"]["lineage_status"] == DIRECT                              # the repository item
    assert "ai_run:3" not in a                                                    # post-policy, clean material
    for key in ("hypothesis:hyp:a", "ai_strategy:ai:2:0", "grammar_extension:ext:abc", "adoption:1",
                "candidate:ai_ccc:BTCUSDT:1d", "strategy:ai_ccc:BTCUSDT:1d", "experiments:ai_ccc:BTCUSDT:1d",
                "candidate:gen:uses-ext", "memory:1"):
        assert a[key]["lineage_status"] == DIRECT, key
    assert a["experiments:ai_ccc:BTCUSDT:1d"]["seqs"] == [1, 2]
    assert a["candidate:llm:old"]["lineage_status"] == CONSERVATIVE               # not reconstructable per item
    assert a["candidate:llm:q"]["lineage_status"] == DIRECT                       # queued by an affected hypothesis
    assert a["candidate:llm:q"]["parents"] == ["hypothesis:hyp:a"]
    assert a["memory:2"]["lineage_status"] == CONSERVATIVE and a["llm_cache:h1"]["lineage_status"] == CONSERVATIVE
    for clean in ("candidate:gen:clean", "candidate:llm:new", "memory:3", "memory:4", "llm_cache:h2"):
        assert clean not in a, clean
    assert rep["promotion_check"]["ok"] and rep["promotion_check"]["holdout_accesses"] == 0


def test_recorded_lineage_blocks_independent_holdout_evidence_and_is_idempotent(db):
    audit = _audit(db)
    rep = audit.run()
    n = audit.record(rep)
    assert n == len(rep["artefacts"]) and audit.record(rep) == 0                 # append-only, no duplicates
    led = ExposureLedger(db, 1)
    assert led.holdout_evidence_status("ai_ccc:BTCUSDT:1d") == HOLDOUT_DIRECT
    assert led.holdout_evidence_status("gen:uses-ext") == HOLDOUT_DIRECT         # deterministic, but derived
    # a new artefact derived later inherits the contamination
    assert led.inherit("candidate", "ai_ccc:ETHUSDT:1d", "ai_strategy:ai:2:0")
    assert led.lineage_parents("ai_ccc:ETHUSDT:1d")[0]["lineage_status"] == DIRECT
    assert not led.inherit("candidate", "fresh", "ai_strategy:does-not-exist")


def test_a_contaminated_strategy_in_a_production_state_is_reported(db):
    with db.begin() as s:
        s.execute(text("UPDATE strategies SET state='PAPER_TRADING' WHERE id='gen:uses-ext'"))
    rep = _audit(db).run()
    assert not rep["promotion_check"]["ok"]
    assert [x["id"] for x in rep["promotion_check"]["affected_strategies_in_production_states"]] == ["gen:uses-ext"]


def test_audit_never_changes_or_deletes_records(db):
    def snap():
        with db() as s:
            return {t: s.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in
                    ("research_material", "ai_strategies", "research_candidates", "research_memory", "experiments")}
    before = snap()
    audit = _audit(db)
    audit.record(audit.run())
    assert snap() == before


def test_a_later_upgrade_to_reconstructed_contamination_is_appended(db):
    audit = _audit(db)
    rep = audit.run()
    rep["artefacts"]["candidate:llm:q"]["lineage_status"] = CONSERVATIVE   # as an older audit would have seen it
    audit.record(rep)
    assert audit.record(audit.run()) == 1                                  # only the upgrade is appended
    statuses = {p["lineage_status"] for p in ExposureLedger(db, 1).lineage_parents("llm:q")}
    assert statuses == {CONSERVATIVE, DIRECT}
