"""AI research engine end-to-end with a SIMULATED LLM provider and FIXTURE literature (software test only).

The scripted responses below stand in for Claude so that the pipeline mechanics can be tested deterministically and
for free: directions -> real MultiSourceSearch code path (fixture fetcher) -> hypothesis -> design -> code with a
deliberate look-ahead bug (must be caught by the sandbox check) -> fixed code -> dev-only optimization -> shared
validation -> Critic -> memory. Real-API evidence is produced separately (tests/real, docs/evidence)."""
from __future__ import annotations

import hashlib
import subprocess
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from aiq.agents.llm import ProviderResponse
from aiq.agents.runtime import build_runtime
from aiq.config import Settings
from aiq.registry.db import ExperimentRow, HoldoutAccessRow
from aiq.research.ai_engine import AIRunRow, AIStrategyRow
from aiq.research.loop import CandidateRow
from aiq.research.memory import ResearchMemoryRow
from aiq.research.sources import MultiSourceSearch, SourceCallRow
from tests.conftest import REPO
from tests.integration.test_research_loop import Clock, _drain, env  # noqa: F401  (fixture)

FIXTURE_URL = "https://example.org/fixture-paper-1"   # TEST FIXTURE, not a real source
LEAKY = '''import pandas as pd
PARAMS = {"n": [20, 40]}
def signal(df, n):
    return (df["close"].shift(-1) > df["close"]).astype(float)
'''
CLEAN = '''import numpy as np
import pandas as pd
PARAMS = {"n": [20, 40], "k": [1.0, 2.0]}
def signal(df, n, k):
    c = df["close"]
    z = (c - c.rolling(int(n)).mean()) / (c.rolling(int(n)).std() + 1e-12)
    return (z < -0.5 * k).astype(float)
'''

SCRIPT = {
    "ResearchDirections": [{"directions": [{
        "title": "Volatility-scaled mean reversion after large drops", "kind": "new_feature",
        "rationale": "Memory shows trend rules failing out of sample; test short-horizon reversal after shocks.",
        "search_queries": ["bitcoin short-term reversal after large price drops"],
        "builds_on_memory_keys": [], "why_not_a_repeat": "z-score entry with volatility scaling is not in the grammar"}],
        "idle_reason": ""}],
    "DiscoveryOutput": [{"hypotheses": [{
        "title": "Z-score dip buying in BTC", "family": "mean_reversion", "source_citation": FIXTURE_URL,
        "economic_rationale": "Liquidity-driven overshoots after sharp selloffs partially revert within days.",
        "expected_market_conditions": "range-bound and high-volatility regimes", "entry_rule": "z-score < -k/2",
        "exit_rule": "z-score back above -k/2", "symbols": ["BTCUSDT"], "timeframes": ["1d"],
        "required_data": ["ohlcv"], "long_only": True, "uses_leverage": False,
        "known_weaknesses": ["catches falling knives in crashes"], "validation_method": "walk-forward + OOS + DSR",
        "grammar": None}], "possible_prompt_injection": False, "notes": ""}],
    "StrategyDesign": [{
        "approach": "code", "reject_reason": "", "symbol": "BTCUSDT", "timeframe": "1d",
        "features": [{"name": "z", "definition": "(close - SMA_n) / std_n over the last n bars"}],
        "entry_logic": "long when z < -k/2", "exit_logic": "flat otherwise", "sizing_logic": "binary",
        "parameters": [{"name": "n", "values": [20, 40]}, {"name": "k", "values": [1.0, 2.0]}],
        "failure_modes": ["trend crashes"], "expected_time_in_market": "10-30%",
        "novelty_vs_memory": "not expressible in the grammar"}],
    "StrategyCode": [
        {"code": LEAKY, "causality_argument": "deliberately wrong in this test (uses the next bar)", "notes": ""},
        {"code": CLEAN, "causality_argument": "rolling windows end at the current bar", "notes": ""}],
    "OptimizationProposal": [{"keep_original_grid": False, "rationale": "broader plateau",
                              "parameters": [{"name": "n", "values": [20, 30, 40]}, {"name": "k", "values": [1.0, 2.0]}]}],
    "CriticReview": [{"concerns": ["selected among many trials"], "data_snooping_risk": "medium",
                      "implementation_matches_hypothesis": True, "veto": False, "veto_reason": "",
                      "follow_up_ideas": ["condition on realised volatility regime"],
                      "lessons_for_memory": ["dip buying needs a crash filter"]}],
}


class SimulatedProvider:
    """SIMULATED Claude: returns scripted, schema-valid outputs. Not AI output; used only for software tests."""

    def __init__(self, script, fail=None):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list[tuple[str, str]] = []
        self.fail = fail or {}

    def probe(self, model):
        return model

    def complete(self, *, model, system, user, schema, max_tokens, effort):
        name = schema.__name__
        self.calls.append((name, model))
        if self.fail.get(name):
            self.fail[name] -= 1
            raise RuntimeError(f"simulated worker crash during {name}")
        data = self.script[name].pop(0) if len(self.script[name]) > 1 else self.script[name][0]
        return ProviderResponse(schema.model_validate(data), 1500, 400, model)


def fixture_search(sf):
    def openalex(q, n, client):   # TEST FIXTURE fetcher (no network)
        return [{"url": FIXTURE_URL, "title": "Fixture: short-term reversal in crypto", "summary": "fixture abstract",
                 "published_at": datetime(2021, 1, 15, tzinfo=UTC)}]  # pre-holdout (information policy)
    return MultiSourceSearch(sf, ["openalex"], fetchers={"openalex": openalex}, sleep=lambda s: None)


def _rt(provider, clock):
    from aiq.registry.db import make_session_factory
    sf = make_session_factory(Settings().database_url)
    rt = build_runtime(Settings(), provider=provider, search=fixture_search(sf), worker_id="w1", lease_seconds=60,
                       fetcher=lambda q, k: [])
    for k in ("store", "loop", "ai"):
        rt[k].clock = clock
    rt["llm"].clock = clock
    return rt


def _rows(rt, model):
    with rt["store"].sf() as s:
        return list(s.scalars(select(model)))


def test_ai_pipeline_end_to_end_simulated(env):  # noqa: F811
    clock = Clock()
    prov = SimulatedProvider(SCRIPT)
    rt = _rt(prov, clock)
    rt["store"].enqueue("ai_research_cycle", {}, "ai-test-1")
    _drain(rt, clock)
    [strat] = _rows(rt, AIStrategyRow)
    assert strat.status == "EVALUATED", strat.status
    assert len(strat.attempts) == 2 and "look-ahead" in strat.attempts[0]["error"] and strat.attempts[1]["error"] == ""
    assert strat.isolation["process"] and strat.isolation["empty_env"]
    assert strat.optimization["applied"] and "PARAMS = " in strat.code.splitlines()[-1]
    assert strat.verdict in ("REJECTED", "APPROVED_FOR_PAPER") and strat.critic["status"] == "ok"
    # every agent ran, through the gateway, with its configured model tier
    used = {n for n, _ in prov.calls}
    assert used == set(SCRIPT)
    code_models = [m for n, m in prov.calls if n == "StrategyCode"]
    assert code_models == ["claude-sonnet-5-5", "claude-opus-5-5"]        # escalation after the failed attempt
    assert ("ResearchDirections", "claude-haiku-5-5") in prov.calls
    agents = {r["agent"] for r in rt["llm"].usage_by_agent()}
    assert {"research_orchestrator", "alpha_discovery", "quant_research", "strategy_developer", "optimization",
            "critic"} <= agents
    # same validation + ledger as deterministic candidates, DSR with validation-reuse context, holdout untouched
    with rt["store"].sf() as s:
        kinds = {r.kind for r in s.scalars(select(ExperimentRow).where(ExperimentRow.strategy_id == strat.strategy_id))}
        assert {"critic_verdict", "oos_validation", "grid_dev", "ai_critic_review"} <= kinds
        assert s.scalars(select(HoldoutAccessRow)).first() is None
        calls = list(s.scalars(select(SourceCallRow)))
        mem = list(s.scalars(select(ResearchMemoryRow)))
    assert strat.metrics["dsr_contexts"]["validation_reuse"]["n"] >= 1
    assert calls and calls[0].provider == "openalex" and calls[0].status == "ok"
    src = [m for m in mem if m.kind == "source"]
    assert src and src[0].provenance[0]["url"] == FIXTURE_URL
    assert any(m.kind == "hypothesis" and m.provenance for m in mem)
    assert rt["registry"].verify_ledger()[0]
    [run] = _rows(rt, AIRunRow)
    assert run.status == "DONE"
    # data contamination policy: the run's information exposure is recorded (LLM knowledge never "clean")
    ex = {e["channel"]: e for e in rt["ai"].exposures.exposures(f"ai_run:{run.n}")}
    assert ex["llm_model_knowledge"]["class"] == "potentially_contaminated"
    assert ex["research_publications"]["class"] == "development" and ex["research_publications"]["horizon"]
    assert {"agent_memory", "strategy_generation_prompts", "cached_llm_outputs"} <= set(ex)
    cands = [c.strategy_id for c in _rows(rt, CandidateRow)]
    assert all(rt["ai"].exposures.holdout_evidence_status(c).endswith("direct_llm_exposure") for c in cands)


def test_ai_paused_while_api_unavailable_and_resumes_automatically(env):  # noqa: F811
    clock = Clock()
    prov = SimulatedProvider(SCRIPT)
    rt = _rt(prov, clock)
    rt["llm"].enabled = False                                  # e.g. no credential / kill switch
    rt["store"].enqueue("ai_research_cycle", {}, "ai-tick-1")
    rt["store"].enqueue("research_cycle", {}, "det-1")        # deterministic engine keeps working
    _drain(rt, clock)
    runs = _rows(rt, AIRunRow)
    assert [r.status for r in runs] == ["PAUSED"] and prov.calls == []
    from aiq.research.loop import ResearchCycleRow
    assert _rows(rt, ResearchCycleRow), "deterministic research must continue while AI is paused"
    rt["llm"].enabled = True                                   # API back
    clock.now += timedelta(hours=3)
    rt["store"].enqueue("ai_research_cycle", {}, "ai-tick-2")
    _drain(rt, clock)
    statuses = [r.status for r in sorted(_rows(rt, AIRunRow), key=lambda r: r.n)]
    assert statuses[0] == "PAUSED" and statuses[1] == "DONE"
    assert [e["status"] for e in reversed(rt["llm"].recent_events())][:2] == ["PAUSED_DISABLED", "ACTIVE"]


def test_no_paid_code_generation_while_the_sandbox_cannot_isolate(env, monkeypatch):  # noqa: F811
    from aiq.research import ai_engine
    from aiq.research.sandbox import SandboxUnavailable
    clock, prov = Clock(), SimulatedProvider(SCRIPT)
    rt = _rt(prov, clock)

    def unavailable():
        raise SandboxUnavailable("no kernel filter")
    with monkeypatch.context() as m:
        m.setattr(ai_engine, "verify_isolation", unavailable)
        rt["store"].enqueue("ai_research_cycle", {}, "ai-test-1")
        _drain(rt, clock)
        [strat] = _rows(rt, AIStrategyRow)
        assert strat.status == "DESIGNED" and not strat.attempts
        assert "StrategyCode" not in {n for n, _ in prov.calls}
    clock.now += timedelta(hours=1)
    _drain(rt, clock)
    assert _rows(rt, AIStrategyRow)[0].status == "EVALUATED"      # continues by itself once the host is fixed


def test_interrupted_ai_task_resumes_without_redoing_paid_work(env):  # noqa: F811
    clock = Clock()
    prov = SimulatedProvider(SCRIPT, fail={"OptimizationProposal": 1})   # crash after code passed the sandbox
    rt = _rt(prov, clock)
    rt["store"].enqueue("ai_research_cycle", {}, "ai-crash")
    _drain(rt, clock)
    [strat] = _rows(rt, AIStrategyRow)
    assert strat.status == "EVALUATED"
    assert [n for n, _ in prov.calls].count("StrategyCode") == 2     # not developed again after the crash
    assert [n for n, _ in prov.calls].count("OptimizationProposal") == 2


def test_grammar_extension_is_proposed_reviewed_and_generalised(env):  # noqa: F811
    import yaml
    cfg = env / "config" / "research_loop.yaml"
    loop = yaml.safe_load(cfg.read_text())
    loop["ai_engine"]["grammar_extension_min_pass"] = 0.0   # test only: propose whatever was evaluated
    loop["research_adoption"] = {"enabled": False}           # manual owner path
    cfg.write_text(yaml.safe_dump(loop))
    clock = Clock()
    rt = _rt(SimulatedProvider(SCRIPT), clock)
    rt["store"].enqueue("ai_research_cycle", {}, "ai-ext")
    _drain(rt, clock)
    [ext] = rt["ai"].extensions()
    assert ext["status"] == "PROPOSED" and ext["version"] == 1 and ext["evidence"]["lookahead_passed"]
    out = rt["ai"].decide_extension(ext["id"], adopt=True, note="test review")
    assert out["status"] == "ADOPTED" and out["generalisation_runs"] == ["ai:1:0:gen:ETHUSDT:1d"]
    _drain(rt, clock)
    gen = [a for a in rt["ai"].ai_strategies() if ":gen:" in a["id"]]
    assert gen and gen[0]["status"] in ("EVALUATED", "DUPLICATE_BEHAVIOUR", "CRITIC_VETO")
    with rt["store"].sf() as s:
        assert s.scalars(select(ExperimentRow).where(ExperimentRow.kind == "grammar_extension_decision")).first()


def test_repeated_hypothesis_is_not_developed_again(env):  # noqa: F811
    clock = Clock()
    prov = SimulatedProvider(SCRIPT)
    rt = _rt(prov, clock)
    rt["store"].enqueue("ai_research_cycle", {}, "ai-a")
    _drain(rt, clock)
    clock.now += timedelta(days=1)
    rt["store"].enqueue("ai_research_cycle", {}, "ai-b")          # the "model" proposes the same idea again
    _drain(rt, clock)
    runs = sorted(_rows(rt, AIRunRow), key=lambda r: r.n)
    assert len(runs) == 2 and runs[1].summary["designs"] == [{"id": "ai:2:0", "skipped": "duplicate hypothesis"}]
    assert len(_rows(rt, AIStrategyRow)) == 1
    assert [n for n, _ in prov.calls].count("StrategyDesign") == 1


def test_thresholds_and_risk_limits_unchanged():
    out = subprocess.run(["git", "diff", "--stat", "origin/main", "--", "config/validation.yaml", "config/risk"],
                         cwd=REPO, capture_output=True, text=True)
    if out.returncode != 0:
        pytest.skip("git history unavailable")
    assert out.stdout.strip() == ""
    h = hashlib.sha256((REPO / "config" / "validation.yaml").read_bytes()).hexdigest()
    assert len(h) == 64


def test_grammar_designs_do_not_consume_the_daily_code_budget(env):  # noqa: F811
    # Regression (real run 2026-12-12): grammar designs counted against max_code_strategies_per_day.
    clock = Clock()
    rt = _rt(SimulatedProvider({}), clock)
    with rt["store"].sf.begin() as s:
        for i, approach in enumerate(["grammar", "grammar", "reject", "code"]):
            s.add(AIStrategyRow(id=f"ai:1:{i}", run=1, hypothesis_id=f"h{i}", family="momentum", hypothesis={},
                                design={"approach": approach}, status="X", created_at=clock(), updated_at=clock()))
    assert rt["ai"].code_strategies_today(clock()) == 1
    assert rt["ai"].code_strategies_today(clock() + timedelta(days=2)) == 0


# ---- automatic adoption into the experimental research registry (owner instruction 2026-12-13) -----------------
def _ext_env(env, **adoption):  # noqa: F811
    import yaml
    cfg = env / "config" / "research_loop.yaml"
    loop = yaml.safe_load(cfg.read_text())
    loop["ai_engine"]["grammar_extension_min_pass"] = 0.0   # test only: propose whatever was evaluated
    loop["research_adoption"] = {"enabled": True, "max_per_day": 2, **adoption}
    cfg.write_text(yaml.safe_dump(loop))


def _state_snapshot(rt):
    from aiq.registry.db import StrategyRow, TransitionRow
    tables = {}
    with rt["store"].sf() as s:
        tables["strategies"] = sorted((r.id, r.state) for r in s.scalars(select(StrategyRow)) if ":gen:" not in r.id)
        tables["transitions"] = s.query(TransitionRow).count()
    return tables


def test_validated_component_is_adopted_automatically_into_research_scope_only(env):  # noqa: F811
    from sqlalchemy import inspect as sa_inspect

    from aiq.research.adoption import SCOPE, ResearchAdoptionRow
    _ext_env(env)
    clock = Clock()
    rt = _rt(SimulatedProvider(SCRIPT), clock)
    rt["store"].enqueue("ai_research_cycle", {}, "ai-auto")
    _drain(rt, clock)
    [ext] = rt["ai"].extensions()
    assert ext["status"] == "ADOPTED" and ext["decided_by"] == "auto_adoption"        # no owner step
    reg = rt["ai"].adoption.registry()
    assert [c["component"] for c in reg] == [ext["id"]] and reg[0]["scope"] == SCOPE
    assert rt["ai"].adoption.verify_log()
    with rt["store"].sf() as s:
        [ev] = s.scalars(select(ResearchAdoptionRow)).all()
        assert ev.event == "ADOPTED" and all(v is True for k, v in ev.checks.items() if isinstance(v, bool))
    gen = [a for a in rt["ai"].ai_strategies() if ":gen:" in a["id"]]
    assert gen                                                           # reuse = new trials, full validation
    # isolation: adoption grants nothing outside research
    tables = set(sa_inspect(rt["store"].sf.kw["bind"]).get_table_names())
    with rt["store"].sf() as s:
        from aiq.registry.db import StrategyRow
        states = {r.state for r in s.scalars(select(StrategyRow))}
        assert not states & {"PAPER_TRADING", "LIVE_CANDIDATE", "LIVE_APPROVED", "ACTIVE"}
        for t in ("paper_enrollments", "exec_orders", "autonomy_authorizations", "autonomy_allocations"):
            if t in tables:
                assert s.execute(text_(f"SELECT count(*) FROM {t}")).scalar() == 0, t


def text_(sql):
    from sqlalchemy import text
    return text(sql)


@pytest.mark.parametrize("tamper", ["code_substituted", "critic_veto", "owner_rejected", "sandbox_contract",
                                    "holdout_touched", "budget_exhausted", "ledger_broken"])
def test_automatic_adoption_fails_closed(env, tamper):  # noqa: F811
    from sqlalchemy import update

    from aiq.research.ai_engine import GrammarExtensionRow
    _ext_env(env, enabled=False)                       # propose only; adoption is triggered explicitly below
    clock = Clock()
    rt = _rt(SimulatedProvider(SCRIPT), clock)
    rt["store"].enqueue("ai_research_cycle", {}, "ai-tamper")
    _drain(rt, clock)
    ai = rt["ai"]
    [ext] = ai.extensions()
    assert ext["status"] == "PROPOSED"
    ai.adoption.cfg.enabled = True
    sf = rt["store"].sf
    strat_id = ext["ai_strategy_id"]
    reg_id = ai._strat(strat_id).strategy_id
    with sf.begin() as s:
        if tamper == "code_substituted":
            s.execute(update(GrammarExtensionRow).values(code=CLEAN + "\n# changed after review\n"))
        elif tamper == "critic_veto":
            s.execute(update(AIStrategyRow).where(AIStrategyRow.id == strat_id).values(critic={"veto": True}))
        elif tamper == "owner_rejected":
            s.execute(update(GrammarExtensionRow).values(status="REJECTED"))
        elif tamper == "sandbox_contract":
            bad = "import os\n" + CLEAN
            h = hashlib.sha256(bad.encode()).hexdigest()
            s.execute(update(GrammarExtensionRow).values(code=bad, code_hash=h))
            s.execute(update(AIStrategyRow).where(AIStrategyRow.id == strat_id).values(code=bad, code_hash=h))
        elif tamper == "holdout_touched":
            s.add(HoldoutAccessRow(dataset_key="x", strategy_id=reg_id, config_hash="c", actor="critic", purpose="t"))
        elif tamper == "budget_exhausted":
            ai.adoption.cfg.max_per_day = 0
    if tamper == "ledger_broken":
        with sf.kw["bind"].begin() as c:
            c.exec_driver_sql("UPDATE experiments SET payload = '{}' WHERE seq = 1")
    out = ai.adoption.consider(ext["id"], ai.decide_extension)
    assert out["adopted"] is False
    with sf() as s:
        status = s.get(GrammarExtensionRow, ext["id"]).status
    assert status in ("PROPOSED", "REJECTED")                           # left to the owner
    assert not [a for a in ai.ai_strategies() if ":gen:" in a["id"]]  # nothing reused
    assert ai.adoption.registry() == []


def test_adopted_component_can_be_retired_and_log_tamper_is_detected(env):  # noqa: F811
    _ext_env(env)
    clock = Clock()
    rt = _rt(SimulatedProvider(SCRIPT), clock)
    rt["store"].enqueue("ai_research_cycle", {}, "ai-retire")
    _drain(rt, clock)
    ai = rt["ai"]
    [ext] = ai.extensions()
    assert ai.adoption.retire(ext["id"], "owner", "not useful")["status"] == "RETIRED"
    assert ai.adoption.registry() == [] and ai.adoption.verify_log()
    with pytest.raises(PermissionError):
        from aiq.research.adoption import ResearchAdoptionRow
        with rt["store"].sf.begin() as s:
            s.scalars(select(ResearchAdoptionRow)).first().scope = "production"
    with rt["store"].sf.kw["bind"].begin() as c:                       # raw SQL bypasses the ORM guard (SQLite)
        c.exec_driver_sql("UPDATE research_adoptions SET scope = 'production' WHERE id = 1")
    assert ai.adoption.verify_log() is False


def test_prospective_lane_uses_contemporary_research_but_never_claims_holdout_independence(env):  # noqa: F811
    """Research lanes (contamination policy): a prospective-lane run may use a paper published in 2026, keeps its
    memory in its own namespace, and its candidates are prospective-only. FIXTURE literature, SIMULATED LLM."""
    import yaml
    cfg = env / "config" / "research_loop.yaml"
    loop = yaml.safe_load(cfg.read_text())
    loop.setdefault("ai_engine", {})["lane_schedule"] = ["prospective"]
    cfg.write_text(yaml.safe_dump(loop))
    clock = Clock()
    import copy
    script = copy.deepcopy(SCRIPT)   # the hypothesis also carries a grammar spec -> a queued LLM candidate
    script["DiscoveryOutput"][0]["hypotheses"][0]["grammar"] = {"entry": "tsmom", "exit": "signal_off"}
    prov = SimulatedProvider(script)
    from aiq.registry.db import make_session_factory
    sf = make_session_factory(Settings().database_url)

    def openalex(q, n, client):   # TEST FIXTURE: contemporary paper (would be excluded in the historical lane)
        return [{"url": FIXTURE_URL, "title": "Fixture: 2026 crypto reversal study", "summary": "fixture abstract",
                 "published_at": datetime(2026, 6, 1, tzinfo=UTC)}]
    search = MultiSourceSearch(sf, ["openalex"], fetchers={"openalex": openalex}, sleep=lambda s: None)
    rt = build_runtime(Settings(), provider=prov, search=search, worker_id="w1", lease_seconds=60,
                       fetcher=lambda q, k: [])
    for k in ("store", "loop", "ai"):
        rt[k].clock = clock
    rt["llm"].clock = clock
    rt["store"].enqueue("ai_research_cycle", {}, "ai-prospective-1")
    _drain(rt, clock)
    [run] = _rows(rt, AIRunRow)
    assert run.availability["lane"] == "prospective"
    assert "DiscoveryOutput" in {n for n, _ in prov.calls}           # contemporary research stayed functional
    from aiq.research.loop import ResearchMaterialRow
    [mat] = _rows(rt, ResearchMaterialRow)
    assert mat.status == "PROSPECTIVE_LANE"
    mem = _rows(rt, ResearchMemoryRow)
    assert mem and all((m.evidence or {}).get("lane") == "prospective" for m in mem if m.kind in
                       ("source", "direction", "observation", "opportunity"))
    from aiq.research.memory import ResearchMemory
    hist = ResearchMemory(sf)                                         # historical namespace sees none of it
    assert "dip buying needs a crash filter" not in hist.context()
    cands = {c.strategy_id: c.origin for c in _rows(rt, CandidateRow)}
    assert {"ai", "llm"} <= set(cands.values())                       # AI code candidate + queued grammar candidate
    assert all(rt["ai"].exposures.holdout_evidence_status(c) == "not_independent:prospective_lane" for c in cands)
    rt["ai"].memory.lane = "historical"                               # historical curation ignores all of them
    rt["ai"].refresh_memory()
    assert "hypotheses tested so far: 0" in rt["ai"]._memory_context()
    ex = {e["channel"]: e for e in rt["ai"].exposures.exposures(f"ai_run:{run.n}")}
    assert ex["research_publications"]["class"] == "holdout_sealed"
    assert ex["research_publications"]["detail"]["validation_eligibility"] == "prospective_only"
    # the lineage audit does not treat intended prospective-lane material as contamination
    from aiq.research.information_policy import InformationPolicy
    from aiq.research.lineage import LineageAudit
    rep = LineageAudit(sf, InformationPolicy.load(env / "config")).run()
    assert not [a for a in rep["artefacts"].values() if a["kind"] == "material"]
