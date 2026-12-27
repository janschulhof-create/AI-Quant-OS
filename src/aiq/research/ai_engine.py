"""AI-driven, open-ended research engine (runs next to the deterministic grammar engine).

Pipeline (each stage is persisted before the next one starts, so an interrupted task resumes where it stopped):

  ai_research_cycle  1. availability check (credential, kill switch, budget, API health) -> PAUSED if not available
                     2. research memory refresh + Research Orchestrator agent -> directions (or IDLE with reason)
                     3. multi-source literature search (real connectors, provenance stored)
                     4. Alpha Discovery agent -> hypotheses (scope-checked, registered via the tool gateway;
                        grammar-expressible ones are queued for the deterministic engine)
                     5. Quant Research agent -> strategy design per hypothesis (grammar | code | reject)
  ai_develop         6. Strategy Development agent -> code; static contract check, isolated sandbox, look-ahead check;
                        bounded retries with the error fed back
                     7. Optimization agent: sees DEVELOPMENT results only; may refine the grid (all trials ledgered)
  ai_evaluate        8. shared validation pipeline (evaluate_strategy + judge_and_record, same gates, cross-run DSR
                        incl. validation-reuse context), behavioural de-duplication
                     9. Independent Critic agent (can only add a veto) + research memory update

Never touched: the holdout split (the sandbox only receives data up to the end of validation), validation
thresholds, risk limits, live trading.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, DateTime, Float, Integer, String, Text, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from ..backtesting.costs import CostModel
from ..backtesting.metrics import compute_metrics
from ..config import Settings, load_yaml
from ..market_data.models import BARS_PER_YEAR
from ..market_data.store import load_dataset
from ..orchestration.orchestrator import HandlerResult, PermanentError
from ..orchestration.research_pipeline import _bt, evaluate_strategy, judge_and_record, validation_selection_context
from ..orchestration.task_store import TaskRow, TaskStore
from ..registry.db import Base, Registry, _clean, utcnow
from ..registry.lifecycle import Actor, State
from ..validation.lookahead import check_lookahead
from ..validation.splits import ResearchSplits
from .loop import CandidateRow, HistoricalSearch, ResearchMaterialRow, _signature_dup, analyze_failures, read_verdicts
from .memory import ResearchMemory, regime_sharpes
from .sandbox import (
    SandboxedStrategy,
    SandboxError,
    SandboxUnavailable,
    SandboxViolation,
    SandboxWorker,
    check_code,
    grid_combos,
    verify_isolation,
)

log = logging.getLogger("aiq.ai_engine")
AI_KINDS = ("ai_research_cycle", "ai_develop", "ai_evaluate")


class AIEngineConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    max_runs_per_day: int = Field(default=6, ge=1, le=48)
    max_queries_per_run: int = Field(default=4, ge=1, le=10)
    results_per_query: int = Field(default=4, ge=1, le=10)
    max_material_items: int = Field(default=8, ge=1, le=20)
    max_hypotheses_per_run: int = Field(default=2, ge=1, le=5)
    max_code_strategies_per_day: int = Field(default=4, ge=1, le=20)
    max_code_attempts: int = Field(default=3, ge=1, le=5)
    sandbox_cpu_seconds: int = Field(default=600, ge=10)
    sandbox_memory_mb: int = Field(default=3072, ge=256)
    providers: list[str] = Field(default_factory=lambda: ["openalex", "crossref", "arxiv", "semantic_scholar",
                                                          "github"])
    grammar_extension_min_pass: float = Field(default=0.5, ge=0.0, le=1.0)  # propose as a reusable component
    # research lanes (data contamination policy): runs alternate over this schedule; the lane is stored per run
    lane_schedule: list[Literal["historical", "prospective"]] = Field(default_factory=lambda: ["historical"],
                                                                     min_length=1)


# ---------------------------------------------------------------------------------------------- persistence
class AIRunRow(Base):
    __tablename__ = "ai_research_runs"
    n: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[str] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(24))  # RUNNING | PAUSED | IDLE | DONE | FAILED
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    availability: Mapped[dict] = mapped_column(JSON, default=dict)
    directions: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    sources: Mapped[list | None] = mapped_column(JSON, nullable=True)
    hypotheses: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class AIStrategyRow(Base):
    __tablename__ = "ai_strategies"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run: Mapped[int] = mapped_column(Integer, index=True)
    hypothesis_id: Mapped[str] = mapped_column(String(64))
    family: Mapped[str] = mapped_column(String(32))
    hypothesis: Mapped[dict] = mapped_column(JSON)
    design: Mapped[dict] = mapped_column(JSON)
    # DESIGNED | CODE_READY | CODE_FAILED | EVALUATED | DUPLICATE_BEHAVIOUR | CRITIC_VETO | FAILED
    status: Mapped[str] = mapped_column(String(24))
    code: Mapped[str] = mapped_column(Text, default="")
    code_hash: Mapped[str] = mapped_column(String(64), default="")
    attempts: Mapped[list] = mapped_column(JSON, default=list)
    isolation: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    optimization: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    strategy_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verdict: Mapped[str | None] = mapped_column(String(24), nullable=True)
    pass_fraction: Mapped[float | None] = mapped_column(Float, nullable=True)
    failed_hard: Mapped[list | None] = mapped_column(JSON, nullable=True)
    metrics: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    critic: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    sources: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GrammarExtensionRow(Base):
    """Versioned, reviewed extension of the strategy space: a sandboxed signal component that passed the static
    contract, isolation, look-ahead check and the shared validation with at least `grammar_extension_min_pass` of the
    hard gates. PROPOSED automatically; ADOPTED automatically into the experimental RESEARCH registry when every
    check in `research/adoption.py` passes (owner instruction 2026-12-13), otherwise left to the owner; REJECTED /
    RETIRED by the owner. Adoption launches generalisation runs of the component on every other symbol x timeframe
    (all counted as trials) and grants no paper, live or deployment permission."""
    __tablename__ = "grammar_extensions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)          # ext:<code hash 16>
    version: Mapped[int] = mapped_column(Integer, default=1)
    ai_strategy_id: Mapped[str] = mapped_column(String(64))
    family: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(Text)
    code: Mapped[str] = mapped_column(Text)
    code_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))  # PROPOSED | ADOPTED | REJECTED
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    proposed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(32), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")


def _row_dict(r) -> dict:
    return {c.name: getattr(r, c.name) for c in r.__table__.columns}


def _params_literal(params: list[dict]) -> dict[str, list]:
    out = {}
    for p in params:
        vals = [int(v) if float(v).is_integer() else float(v) for v in p["values"]]
        out[p["name"]] = sorted(set(vals))
    return out


def with_params(code: str, params: dict[str, list]) -> str:
    """Return code whose (last) PARAMS assignment is `params`. Later assignments win in both checker and runner."""
    return code.rstrip() + f"\n\nPARAMS = {json.dumps(params)}  # refined by the optimization agent (dev split only)\n"


# ---------------------------------------------------------------------------------------------- engine
class AIResearchEngine:
    def __init__(self, settings: Settings, registry: Registry, store: TaskStore, llm, tools, search=None,
                 agents=None, clock=lambda: datetime.now(UTC)):
        from ..agents.research_agents import ResearchAgents
        self.settings, self.reg, self.store, self.sf = settings, registry, store, registry.sf
        self.llm, self.tools, self.search, self.clock = llm, tools, search, clock
        self.agents = agents or (ResearchAgents(llm) if llm is not None else None)
        Base.metadata.create_all(self.sf.kw["bind"])
        self.rcfg = load_yaml(settings.config_dir / "research.yaml")
        self.gates = load_yaml(settings.config_dir / "validation.yaml")
        from .information_policy import InformationPolicy
        from .provenance import ExposureLedger
        self.info_policy = InformationPolicy.load(settings.config_dir)
        self.exposures = ExposureLedger(self.sf, self.info_policy.version)
        lcfg = load_yaml(settings.config_dir / "research_loop.yaml")
        self.cfg = AIEngineConfig(**lcfg.get("ai_engine", {}))
        self.historical_search = HistoricalSearch(**lcfg.get("historical_search", {}))
        self.symbols = lcfg.get("symbols") or self.rcfg["universe"]["symbols"]
        self.timeframes = lcfg.get("timeframes") or self.rcfg["universe"]["timeframes"]
        self.memory = ResearchMemory(self.sf, clock)
        from .adoption import AdoptionConfig, ResearchAdoption
        self.adoption = ResearchAdoption(self.sf, self.reg, AdoptionConfig(**lcfg.get("research_adoption", {})),
                                         self.cfg.grammar_extension_min_pass, clock)

    def handlers(self) -> dict:
        return {"ai_research_cycle": self.ai_research_cycle, "ai_develop": self.ai_develop,
                "ai_evaluate": self.ai_evaluate}

    # ---- helpers
    def _run(self, n: int) -> AIRunRow | None:
        with self.sf() as s:
            return s.get(AIRunRow, n)

    def _set_run(self, n: int, **fields) -> None:
        with self.sf.begin() as s:
            row = s.get(AIRunRow, n)
            for k, v in fields.items():
                setattr(row, k, _clean(v) if isinstance(v, (dict, list)) else v)

    def _strat(self, sid: str) -> AIStrategyRow | None:
        with self.sf() as s:
            return s.get(AIStrategyRow, sid)

    def _set_strat(self, sid: str, **fields) -> None:
        with self.sf.begin() as s:
            row = s.get(AIStrategyRow, sid)
            for k, v in fields.items():
                setattr(row, k, _clean(v) if isinstance(v, (dict, list)) else v)
            row.updated_at = self.clock()

    def ai_strategies(self, **where) -> list[dict]:
        with self.sf() as s:
            q = select(AIStrategyRow)
            for k, v in where.items():
                q = q.where(getattr(AIStrategyRow, k) == v)
            return [_row_dict(r) for r in s.scalars(q)]

    def code_strategies_today(self, now: datetime) -> int:
        """Budget of CODE strategies per rolling day. Grammar / reject designs cost no sandbox work and do not count
        (real run 2026-12-12: four grammar designs exhausted the code budget and blocked AI run 6)."""
        return len([a for a in self.ai_strategies() if (a["created_at"].replace(tzinfo=UTC)
                    if a["created_at"].tzinfo is None else a["created_at"]) > now - timedelta(days=1)
                    and (a.get("design") or {}).get("approach") == "code"])

    def refresh_memory(self) -> dict:
        from .loop import COMPONENTS
        from .spec import all_structures
        with self.sf() as s:
            cands = [_row_dict(r) for r in s.scalars(select(CandidateRow))]
        strategies = self.ai_strategies()
        if self.memory.lane == "historical":      # prospective-lane artefacts never flow into the historical lane
            pros = {a["id"] for a in strategies if self.run_lane(a["run"]) == "prospective"}
            pros_reg = {a.get("strategy_id") for a in strategies if a["id"] in pros} | self.prospective_ids()
            strategies = [a for a in strategies if a["id"] not in pros]
            cands = [c for c in cands if c["strategy_id"] not in pros_reg]
        else:
            pros_reg = set()
        tested = {f"{c}:{cand['spec'][c]}" for cand in cands for c in COMPONENTS}
        universe = {f"{c}:{getattr(sp, c).value if hasattr(getattr(sp, c), 'value') else getattr(sp, c)}"
                    for sp in all_structures(self.rcfg["universe"]["symbols"], self.rcfg["universe"]["timeframes"])
                    for c in COMPONENTS}
        verdicts = [v for v in read_verdicts(self.sf) if v.get("strategy_id") not in pros_reg]
        analysis = analyze_failures(verdicts, cands)
        counts = self.memory.curate(cands, verdicts, analysis, sorted(universe - tested), strategies)
        return {"analysis": analysis, "memory_counts": counts}

    # ---- stage 1-5 ------------------------------------------------------------------------------------
    def _label_lane_artefacts(self, n: int, lane: str) -> None:
        """Prospective lane: the hypotheses and grammar candidates the discovery agent queued (shared tables) are
        labelled, so the historical lane never curates, analyses or compares against them."""
        if lane != "prospective":
            return
        for res in ((self._run(n).hypotheses or {}).get("submitted") or []):
            for aid in [res.get("strategy_id"), *(res.get("queued_candidates") or [])]:
                if aid:
                    self.exposures.record("candidate", aid, "research_publications", "holdout_sealed", None,
                                          lane="prospective", validation_eligibility="prospective_only", run=n)

    def prospective_ids(self) -> set[str]:
        """Artefact ids labelled as prospective-lane (excluded from everything the historical lane learns from)."""
        from .provenance import ExposureRow
        with self.sf() as s:
            rows = s.scalars(select(ExposureRow).where(ExposureRow.channel == "research_publications",
                                                       ExposureRow.artefact_kind == "candidate"))
            return {r.artefact_id for r in rows if (r.detail or {}).get("lane") == "prospective"}

    def run_lane(self, n: int) -> str:
        run = self._run(n)
        return ((run.availability or {}).get("lane") if run is not None else None) or "historical"

    def _memory_context(self, max_chars: int = 6000) -> str:
        return self.memory.context(max_chars, llm_text_not_before=self.info_policy.effective_from)

    def _record_exposures(self, n: int, material: list, ctx: str) -> None:
        """Information exposure of AI run n (data contamination policy): what reached the LLM prompts."""
        from .provenance import digest
        aid, pol, lane = f"ai_run:{n}", self.info_policy, self.run_lane(n)
        pubs = [{"published_at": m.published_at} for m in material]
        horizon = pol.information_horizon(pubs)
        self.exposures.record("ai_run", aid, "llm_model_knowledge", "potentially_contaminated",
                              note="LLM training data may cover the holdout period; not detectable or removable")
        self.exposures.record("ai_run", aid, "research_publications", pol.information_class(horizon), horizon,
                              items=len(material), screened=lane == "historical", lane=lane,
                              validation_eligibility=pol.lane(lane).get("validation_eligibility"))
        self.exposures.record("ai_run", aid, "agent_memory", "validation", None, context_digest=digest(ctx),
                              note="prompt memory: development/validation outcomes and LLM text written under this policy only")
        self.exposures.record("ai_run", aid, "strategy_generation_prompts", pol.information_class(horizon), horizon,
                              prompt_context_digest=digest(ctx), material=[m.source for m in material][:50])
        self.exposures.record("ai_run", aid, "cached_llm_outputs", pol.information_class(horizon), horizon,
                              note="cache keys hash the full screened prompt; no cross-prompt reuse")

    def ai_research_cycle(self, task: TaskRow) -> HandlerResult:
        now = self.clock()
        if not self.cfg.enabled:
            return HandlerResult({"action": "noop", "reason": "ai_engine.enabled=false"})
        if self.historical_search.paused:          # checked before any paid call
            return HandlerResult({"action": "noop", "reason": f"search paused: {self.historical_search.reason}"})
        with self.sf() as s:
            own = s.scalar(select(AIRunRow).where(AIRunRow.task_id == task.id))
            last_n = s.scalar(select(AIRunRow.n).order_by(AIRunRow.n.desc()).limit(1)) or 0
            running = s.scalar(select(AIRunRow).where(AIRunRow.status == "RUNNING"))
            today = len(list(s.scalars(select(AIRunRow.n).where(
                AIRunRow.started_at > now - timedelta(days=1), AIRunRow.status.in_(["DONE", "IDLE", "RUNNING"])))))
        if own is None:
            if running is not None and self.store.active(list(AI_KINDS), prefix=f"ai:{running.n}:"):
                return HandlerResult({"action": "noop", "reason": f"AI run {running.n} still has work in progress"})
            if running is not None:  # crashed before finishing and nothing is left in flight: close it visibly
                self._set_run(running.n, status="FAILED", finished_at=now,
                              summary={"reason": "interrupted; no task left in flight"})
            if today >= self.cfg.max_runs_per_day:
                return HandlerResult({"action": "noop", "reason": "daily AI run budget reached"})
            avail = self.llm.availability() if self.llm is not None else {"available": False, "status": "NO_LLM",
                                                                             "reason": "no gateway"}
            n = last_n + 1
            lane = self.cfg.lane_schedule[(n - 1) % len(self.cfg.lane_schedule)]
            try:
                with self.sf.begin() as s:
                    s.add(AIRunRow(n=n, task_id=task.id, status="RUNNING" if avail["available"] else "PAUSED",
                                   started_at=now, availability=_clean({**avail, "lane": lane}),
                                   finished_at=None if avail["available"] else now))
            except IntegrityError:
                return HandlerResult({"action": "noop", "reason": f"AI run {n} claimed by another task"})
            if not avail["available"]:
                log.warning("AI run %d PAUSED (%s): %s. Deterministic research continues; retried at next tick.",
                            n, avail["status"], avail["reason"])
                return HandlerResult({"action": "paused", "run": n, "status": avail["status"],
                                      "reason": avail["reason"]})
        else:
            n = own.n
            if own.status != "RUNNING":
                return HandlerResult({"action": "noop", "reason": f"AI run {n} already {own.status}"})
        run = self._run(n)
        lane = self.run_lane(n)
        self.memory.lane = lane                           # separate memory namespace per research lane

        # 2. memory + directions
        if run.directions is None:
            mem = self.refresh_memory()
            a = mem["analysis"]
            brief = json.dumps({k: a[k] for k in ("n_verdicts", "n_rejected", "n_approved", "dominant_causes",
                                                  "lost_to_buy_and_hold_share", "near_misses")}, default=str)
            dirs = self.agents.orchestrate(self._memory_context(), brief)
            self._set_run(n, directions=dirs.model_dump(mode="json"))
            run = self._run(n)
            for d in dirs.directions:
                self.memory.remember("direction", hashlib.sha256(d.title.lower().encode()).hexdigest()[:16],
                                     d.title, d.rationale, status="OPEN", priority=0.6,
                                     evidence={"kind": d.kind.value, "queries": d.search_queries, "run": n})
        directions = run.directions.get("directions", [])
        if not directions:
            self._set_run(n, status="IDLE", finished_at=self.clock(),
                          summary={"reason": run.directions.get("idle_reason") or "no justified direction"})
            log.info("AI run %d IDLE: %s", n, run.directions.get("idle_reason"))
            return HandlerResult({"action": "idle", "run": n, "reason": run.directions.get("idle_reason", "")[:300]})

        # 3. literature (real connectors)
        if run.sources is None:
            items, errors = [], []
            queries = [q for d in directions for q in d["search_queries"]][: self.cfg.max_queries_per_run]
            for qi, q in enumerate(queries):
                if self.search is None:
                    errors.append("no search connector configured")
                    break
                got, errs = self.search.search(q, n=self.cfg.results_per_query, rotate=n + qi)
                items += got
                errors += errs
            seen, uniq = set(), []
            for it in items:
                if it["url"] not in seen:
                    seen.add(it["url"])
                    uniq.append(it)
            # information isolation: historical lane admits only literature published before the sealed holdout;
            # the prospective lane admits contemporary literature (its results are prospective-only)
            uniq, excluded = self.info_policy.screen_literature(uniq, lane=lane)
            self.memory.add_sources(uniq, n)
            sent = "SENT_TO_LLM" if lane == "historical" else "PROSPECTIVE_LANE"
            with self.sf.begin() as s:
                for it, status in [(i, sent) for i in uniq] + [(i, "EXCLUDED_HORIZON") for i in excluded]:
                    if s.get(ResearchMaterialRow, it["url"][:500]) is None:
                        s.add(ResearchMaterialRow(url=it["url"][:500], source=it["provider"], query=it["query"][:300],
                                                  title=it["title"], summary=it["summary"],
                                                  published_at=it.get("published_at"), cycle=-n, status=status))
            self._set_run(n, sources=[{k: it.get(k) for k in ("provider", "query", "url", "title", "retrieved_at",
                                                              "published_at")} for it in uniq] +
                          [{"excluded": it["url"], "reason": it["excluded_reason"]} for it in excluded] +
                          [{"information_horizon": self.info_policy.information_horizon(uniq), "lane": lane}] +
                          [{"error": e} for e in errors])
            run = self._run(n)
        material_items = [s for s in run.sources if "url" in s][: self.cfg.max_material_items]

        # 4. hypotheses
        if run.hypotheses is None:
            from ..agents.alpha_discovery import AlphaDiscoveryAgent
            from ..agents.untrusted import UntrustedContent
            with self.sf() as s:
                q = select(ResearchMaterialRow).where(
                    ResearchMaterialRow.url.in_([m["url"][:500] for m in material_items]))
                if lane == "historical":
                    q = q.where(ResearchMaterialRow.status.notin_(["EXCLUDED_HORIZON", "PROSPECTIVE_LANE"]))
                rows = {r.url: r for r in s.scalars(q)}
            admitted, _ = self.info_policy.screen_literature(
                [{"provider": r.source, "published_at": r.published_at, "url": u} for u, r in rows.items()], lane=lane)
            rows = {a["url"]: rows[a["url"]] for a in admitted}   # re-checked: older rows predate this policy
            material = [UntrustedContent(source=u, published_at=r.published_at, retrieved_at=r.retrieved_at,
                                         text=f"{r.title}\n\n{r.summary}") for u, r in rows.items()]
            if not material:
                self._set_run(n, hypotheses={"submitted": [], "note": "no literature retrieved"})
            else:
                ctx = json.dumps(run.directions, default=str) + "\n" + self._memory_context(3000)
                self._record_exposures(n, material, ctx)
                agent = AlphaDiscoveryAgent(self.llm, self.tools, set(self.rcfg["universe"]["symbols"]),
                                            set(self.rcfg["universe"]["timeframes"]))
                self._set_run(n, hypotheses=agent.run(material, context=ctx))
                self._label_lane_artefacts(n, lane)
            run = self._run(n)

        # 5. designs (one per new hypothesis, bounded per run and per day)
        made_today = self.code_strategies_today(now)
        designs = []
        screened_run = any("information_horizon" in src for src in (run.sources or []))
        hyps = (run.hypotheses or {}).get("hypotheses", [])
        if hyps and not screened_run:      # run started before the contamination policy: literature was unscreened
            designs.append({"skipped": "hypotheses from unscreened literature (pre-policy run) are not developed"})
            hyps = []
        for i, entry in enumerate(hyps[: self.cfg.max_hypotheses_per_run]):
            res, h = entry["result"], entry["hypothesis"]
            sid = f"ai:{n}:{i}"
            if self._strat(sid) is not None:
                designs.append({"id": sid, "note": "already designed"})
                continue
            if res.get("status") == "DUPLICATE":
                designs.append({"id": sid, "skipped": "duplicate hypothesis"})
                continue
            if made_today >= self.cfg.max_code_strategies_per_day:
                designs.append({"id": sid, "skipped": "daily AI strategy budget reached"})
                continue
            d = self.agents.design(h, self._memory_context(3000))
            used = [m for m in material_items if m["url"] in (h.get("source_citation") or "")]
            with self.sf.begin() as s:
                s.add(AIStrategyRow(id=sid, run=n, hypothesis_id=res["strategy_id"], family=h["family"],
                                    hypothesis=_clean(h), design=_clean(d.model_dump(mode="json")),
                                    status="DESIGNED" if d.approach.value == "code" else d.approach.value.upper(),
                                    sources=_clean(used), created_at=self.clock(), updated_at=self.clock()))
            if d.approach.value == "code":
                self.store.enqueue("ai_develop", {"id": sid}, f"ai:{n}:develop:{i}", parent=task, max_attempts=2)
                made_today += 1
            elif d.approach.value == "reject":
                self.memory.remember("hypothesis", res["strategy_id"], h["title"], d.reject_reason, status="CLOSED",
                                     provenance=used, evidence={"rejected_by": "quant_research"})
            designs.append({"id": sid, "approach": d.approach.value})
        summary = {"directions": len(directions), "sources": len(material_items),
                   "source_errors": len([s for s in run.sources if "error" in s]),
                   "hypotheses": len((run.hypotheses or {}).get("submitted", [])), "designs": designs}
        self._set_run(n, summary=summary,
                      status="DONE" if not any(d.get("approach") == "code" for d in designs) else "RUNNING",
                      finished_at=self.clock() if not any(d.get("approach") == "code" for d in designs) else None)
        log.info("AI run %d: %s", n, summary)
        return HandlerResult({"action": "started", "run": n, "summary": json.dumps(summary, default=str)[:1500]})

    # ---- stage 6-7 ------------------------------------------------------------------------------------
    def _data(self, design: dict):
        df, ds_id = load_dataset(self.settings.data_dir, design["symbol"], design["timeframe"])
        splits = ResearchSplits(self.rcfg)
        val_df, _ = splits.history_until(df, "validation")   # the sandbox never receives holdout bars
        dev_df, dev_w = splits.history_until(df, "development")
        return val_df, dev_df, dev_w, ds_id

    @staticmethod
    def _require_sandbox() -> None:
        """Before any paid call: a host that cannot isolate AI code waits instead of burning repair attempts."""
        try:
            verify_isolation()
        except SandboxUnavailable as exc:
            from ..orchestration.orchestrator import Defer
            log.error("AI code cannot run on this host: %s", exc)
            raise Defer(1800, str(exc)[:300]) from exc

    def ai_develop(self, task: TaskRow) -> HandlerResult:
        sid = task.payload["id"]
        row = self._strat(sid)
        if row is None:
            raise PermanentError(f"unknown AI strategy {sid}")
        self.memory.lane = self.run_lane(row.run)
        if row.status != "DESIGNED":
            return HandlerResult({"id": sid, "status": row.status, "note": "already done"})
        avail = self.llm.availability()
        if not avail["available"]:
            from ..orchestration.orchestrator import Defer
            raise Defer(1800, f"AI paused: {avail['reason']}")
        self._require_sandbox()
        val_df, dev_df, dev_w, ds_id = self._data(row.design)
        attempts = list(row.attempts or [])
        code, err = (attempts[-1]["code"], attempts[-1]["error"]) if attempts else ("", "")
        # resume after an interruption: a stored passing attempt is not developed again
        done = bool(attempts) and not err
        while not done and len(attempts) < self.cfg.max_code_attempts:
            out = self.agents.develop(row.design, code, err, escalate=bool(attempts))
            code, err, iso = out.code.strip().removeprefix("```python").removesuffix("```").strip(), "", None
            try:
                check_code(code)
                w = SandboxWorker(code, val_df, cpu_seconds=self.cfg.sandbox_cpu_seconds,
                                  memory_mb=self.cfg.sandbox_memory_mb)
                try:
                    iso = {**w.isolation, "net_probe": w.net_probe}
                    s = SandboxedStrategy(w)
                    la = check_lookahead(s, dev_df)
                    if not la["passed"]:
                        raise SandboxError(f"look-ahead check failed: {la['violations'][:2]}")
                    e = s.target_exposure(dev_df).loc[dev_w.start:]
                    tim = float((e > 0).mean())
                    if tim < 0.01 or tim > 0.99:
                        raise SandboxError(f"degenerate signal: time in market {tim:.1%} on development data")
                finally:
                    w.close()
            except (SandboxViolation, SandboxError) as exc:
                err = f"{type(exc).__name__}: {exc}"[:1500]
            attempts.append({"attempt": len(attempts) + 1, "code": code, "error": err,
                             "code_hash": hashlib.sha256(code.encode()).hexdigest()[:16], "isolation": iso,
                             "causality_argument": out.causality_argument[:1500], "ts": self.clock().isoformat()})
            self._set_strat(sid, attempts=attempts)
            log.info("AI strategy %s attempt %d: %s", sid, len(attempts), err or "passed sandbox + look-ahead")
            done = not err
        if err:
            self._set_strat(sid, status="CODE_FAILED")
            self.memory.remember("failure", f"code:{sid}", f"AI code for {sid} failed {len(attempts)} attempts",
                                 err, evidence={"attempts": len(attempts)}, status="OPEN")
            return HandlerResult({"id": sid, "status": "CODE_FAILED", "error": err[:300]})

        # 7. optimization on development data only (all these trials are ledgered -> count in the DSR)
        grid = check_code(code)
        costs, cash, ppy = CostModel(**self.rcfg["costs"]), self.rcfg["initial_cash"], BARS_PER_YEAR[row.design["timeframe"]]
        w = SandboxWorker(code, val_df, cpu_seconds=self.cfg.sandbox_cpu_seconds, memory_mb=self.cfg.sandbox_memory_mb)
        try:
            table = []
            for p in grid_combos(grid):
                st = SandboxedStrategy(w, **p)
                m = compute_metrics(_bt(dev_df, st, dev_w, costs, cash), ppy)
                table.append({"params": p, "sharpe": round(m["sharpe"], 3), "net_return": round(m["net_return"], 3),
                              "trades": m["n_trades"], "max_dd": round(m["max_drawdown"], 3)})
                self.reg.record_experiment(f"aiopt:{sid}", st.config_hash(), ds_id, "development", "grid_dev",
                                           {"kind": "grid_dev", "params": p, "status": "ok", "sharpe_ann": m["sharpe"],
                                            "stage": "ai_optimization_probe"})
        finally:
            w.close()
        prop = self.agents.optimize(grid, json.dumps(table))
        opt = {"dev_table": table, "proposal": prop.model_dump(mode="json"), "applied": False}
        if not prop.keep_original_grid and prop.parameters:
            new = _params_literal([p.model_dump() for p in prop.parameters])
            if set(new) == set(grid):
                try:
                    check_code(with_params(code, new))
                    code = with_params(code, new)
                    opt["applied"] = True
                except SandboxViolation as exc:
                    opt["rejected"] = str(exc)
            else:
                opt["rejected"] = "parameter names changed"
        self._set_strat(sid, status="CODE_READY", code=code, code_hash=hashlib.sha256(code.encode()).hexdigest(),
                        isolation=attempts[-1]["isolation"], optimization=opt)
        self.store.enqueue("ai_evaluate", {"id": sid}, f"ai:{row.run}:evaluate:{sid}", parent=task, max_attempts=2)
        return HandlerResult({"id": sid, "status": "CODE_READY", "attempts": len(attempts),
                              "optimization_applied": opt["applied"]})

    # ---- stage 8-9 ------------------------------------------------------------------------------------
    def ai_evaluate(self, task: TaskRow) -> HandlerResult:
        sid = task.payload["id"]
        row = self._strat(sid)
        if row is None:
            raise PermanentError(f"unknown AI strategy {sid}")
        self.memory.lane = self.run_lane(row.run)
        if row.status != "CODE_READY":
            return HandlerResult({"id": sid, "status": row.status, "note": "already done"})
        d = row.design
        self._require_sandbox()
        val_df, dev_df, dev_w, ds_id = self._data(d)
        reg_id = f"ai_{row.code_hash[:10]}:{d['symbol']}:{d['timeframe']}"
        fp = hashlib.sha256(f"ai|{row.code_hash}|{d['symbol']}|{d['timeframe']}".encode()).hexdigest()
        w = SandboxWorker(row.code, val_df, cpu_seconds=self.cfg.sandbox_cpu_seconds, memory_mb=self.cfg.sandbox_memory_mb)
        try:
            sig = SandboxedStrategy(w).target_exposure(dev_df).loc[dev_w.start:].resample("7D").mean().round(4).tolist()
            with self.sf() as s:
                others = [(c.strategy_id, c.signature) for c in s.scalars(select(CandidateRow).where(
                    CandidateRow.status == "EVALUATED")) if c.signature]
            if self.run_lane(row.run) == "historical":    # never a duplicate of a prospective-lane artefact
                pros = self.prospective_ids()
                others = [o for o in others if o[0] not in pros]
            dup = _signature_dup(sig, others, 0.95)
            spec_view = {"entry": f"ai:{row.family}", "exit": "ai", "filter": "ai", "sizing": "ai",
                         "symbol": d["symbol"], "timeframe": d["timeframe"], "ai_id": sid, "code_hash": row.code_hash}
            if dup is not None:
                self.reg.record_experiment(reg_id, "novelty", ds_id, "development", "novelty_reject",
                                           {"ai_id": sid, "duplicate_of": dup[0], "corr": dup[1]})
                self._set_strat(sid, status="DUPLICATE_BEHAVIOUR", strategy_id=reg_id,
                                metrics={"duplicate_of": dup[0], "corr": round(dup[1], 4)})
                self._candidate(fp, reg_id, row, spec_view, "DUPLICATE_BEHAVIOUR", sig=sig)
                return HandlerResult({"id": sid, "status": "DUPLICATE_BEHAVIOUR", "duplicate_of": dup[0]})
            h = row.hypothesis
            meta = {"family": f"ai:{row.family}", "source": f"AI engine run {row.run}: {h.get('source_citation', '')}"[:500],
                    "rationale": h.get("economic_rationale", "")[:2000],
                    "weaknesses": (h.get("known_weaknesses") or []) + ["AI-generated code; selected among many trials"],
                    "code_hash": row.code_hash[:16]}
            r = evaluate_strategy(lambda **p: SandboxedStrategy(w, **p), check_code(row.code),
                                  {"strategy": reg_id.split(":")[0], "symbol": d["symbol"], "timeframe": d["timeframe"]},
                                  str(self.settings.data_dir), self.rcfg, meta)
            # regime breakdown of the selected configuration on DEVELOPMENT data (causal labels)
            st = SandboxedStrategy(w, **r["selected_params"])
            costs, cash, ppy = CostModel(**self.rcfg["costs"]), self.rcfg["initial_cash"], BARS_PER_YEAR[d["timeframe"]]
            dev_ret = _bt(dev_df, st, dev_w, costs, cash).returns
            regime = regime_sharpes(dev_df["close"].loc[dev_ret.index], dev_ret, ppy)
        finally:
            w.close()
        from .loop import ResearchLoop  # noqa: F401  (tables)
        dev_sr = self._dev_trial_sharpes() + r["dev_trial_sharpes_ann"]
        arr = np.array(dev_sr)
        n_val, var_val = validation_selection_context(self.reg)
        rule = f"AI code {row.code_hash[:16]} {d['symbol']} {d['timeframe']} | {h.get('entry_rule', '')}"[:900]
        jr = judge_and_record(self.reg, r, self.gates, len(arr), float(arr.var(ddof=1)) if len(arr) > 1 else 0.0,
                              strategy_id=reg_id, rule=rule,
                              extra_contexts=[("validation_reuse", n_val, var_val)])
        if jr["verdict"] == "SKIPPED":
            self._set_strat(sid, status="FAILED", strategy_id=reg_id, metrics={"skipped": jr["reason"]})
            return HandlerResult({"id": sid, "status": "SKIPPED", "reason": jr["reason"]})
        hg = jr["hard_gates"]
        pf = sum(map(bool, hg.values())) / len(hg)
        keep = ("oos_sharpe", "oos_net_return", "oos_max_dd", "oos_pf", "oos_trades", "dsr", "dsr_contexts",
                "wf_sharpe", "param_stability", "cost_2x_net_return", "bh_sharpe", "config_hash", "params")
        metrics = {**{k: jr.get(k) for k in keep}, "regime": regime, "n_trials_context": len(arr)}
        critic = self._critic(row, jr, metrics)
        status = "EVALUATED"
        if critic.get("veto"):
            status = "CRITIC_VETO"
            if self.reg.get(reg_id).state == State.VALIDATED.value:
                self.reg.transition(reg_id, State.REJECTED, Actor.CRITIC, f"critic veto: {critic.get('veto_reason')}"[:500])
        self.reg.record_experiment(reg_id, jr["config_hash"], ds_id, "validation", "ai_critic_review",
                                   {"ai_id": sid, "review": critic})
        self._set_strat(sid, status=status, strategy_id=reg_id, verdict=jr["verdict"], pass_fraction=pf,
                        failed_hard=jr["failed_hard"], metrics=metrics, critic=critic)
        self._candidate(fp, reg_id, row, spec_view, "EVALUATED", sig=sig, verdict=jr["verdict"], pf=pf,
                        failed=jr["failed_hard"], metrics=metrics)
        self.memory.remember("hypothesis", row.hypothesis_id, h.get("title", sid),
                             f"AI strategy {sid} ({reg_id}): verdict {jr['verdict']}; failed {jr['failed_hard']}",
                             status="REFUTED" if jr["verdict"] == "REJECTED" or critic.get("veto") else "SUPPORTED",
                             provenance=row.sources, evidence={"oos_sharpe": jr["oos_sharpe"], "dsr": jr["dsr"],
                                                               "pass_fraction": pf, "regime": regime})
        for i, lesson in enumerate(critic.get("lessons_for_memory") or []):
            self.memory.remember("observation", f"critic:{sid}:{i}", lesson[:200], lesson, priority=0.5)
        for i, idea in enumerate(critic.get("follow_up_ideas") or []):
            self.memory.remember("opportunity", f"critic_idea:{sid}:{i}", idea[:200], idea, priority=0.55, status="OPEN")
        if status == "EVALUATED" and pf >= self.cfg.grammar_extension_min_pass and ":gen:" not in sid:
            ext_id = self._propose_extension(row, jr, pf, metrics)
            if ext_id:
                res = self.adoption.consider(ext_id, self.decide_extension)
                log.info("research adoption of %s: %s", ext_id, "ADOPTED (experimental research scope)"
                         if res.get("adopted") else f"stays PROPOSED ({res.get('failed_checks') or res.get('reason')})")
        self._finish_run_if_done(row.run)
        log.info("AI strategy %s -> %s (OOS SR %.2f, DSR %.3f, failed %s, critic veto %s)", sid, jr["verdict"],
                 jr["oos_sharpe"], jr["dsr"], ",".join(jr["failed_hard"]) or "-", critic.get("veto"))
        return HandlerResult({"id": sid, "strategy_id": reg_id, "verdict": jr["verdict"], "status": status,
                              "oos_sharpe": jr["oos_sharpe"], "dsr": jr["dsr"],
                              "failed_hard": ",".join(jr["failed_hard"])})

    # ---- grammar extensions ---------------------------------------------------------------------------
    def _propose_extension(self, row: AIStrategyRow, jr: dict, pf: float, metrics: dict) -> str | None:
        ext_id = f"ext:{row.code_hash[:16]}"
        with self.sf.begin() as s:
            if s.get(GrammarExtensionRow, ext_id) is not None:
                return None
            prev = s.scalar(select(func.max(GrammarExtensionRow.version))) or 0
            s.add(GrammarExtensionRow(
                id=ext_id, version=prev + 1, ai_strategy_id=row.id, family=row.family,
                title=row.hypothesis.get("title", row.id)[:500], code=row.code, code_hash=row.code_hash,
                status="PROPOSED", proposed_at=self.clock(),
                evidence=_clean({"verdict": jr["verdict"], "pass_fraction": pf, "failed_hard": jr["failed_hard"],
                                 "oos_sharpe": jr["oos_sharpe"], "dsr": jr["dsr"], "lookahead_passed": True,
                                 "static_contract": True, "isolation": row.isolation, "sources": row.sources})))
        self.memory.remember("opportunity", ext_id, f"grammar extension proposed: {row.hypothesis.get('title', '')}",
                             "automatic research adoption checks run next; failures stay with the owner "
                             "(aiq grammar adopt|reject)", priority=0.7, status="OPEN")
        log.info("grammar extension %s proposed from %s (pass %.2f)", ext_id, row.id, pf)
        return ext_id

    def decide_extension(self, ext_id: str, adopt: bool, actor: str = "owner", note: str = "") -> dict:
        """Owner decision. Adoption is ledgered and generalises the component to the whole universe."""
        with self.sf.begin() as s:
            ext = s.get(GrammarExtensionRow, ext_id)
            if ext is None:
                raise KeyError(ext_id)
            if ext.status != "PROPOSED":
                return {"id": ext_id, "status": ext.status, "note": "already decided"}
            ext.status, ext.decided_at, ext.decided_by, ext.note = ("ADOPTED" if adopt else "REJECTED"), self.clock(), \
                actor, note[:2000]
            src_id, code_hash = ext.ai_strategy_id, ext.code_hash
        self.reg.record_experiment(f"grammar:{ext_id}", code_hash[:16], "-", "development", "grammar_extension_decision",
                                   {"extension": ext_id, "adopted": adopt, "actor": actor, "note": note[:500]})
        queued = []
        if adopt:
            src = self._strat(src_id)
            for sym in self.symbols:
                for tf in self.timeframes:
                    if (sym, tf) == (src.design["symbol"], src.design["timeframe"]):
                        continue
                    gid = f"{src_id}:gen:{sym}:{tf}"
                    if self._strat(gid) is not None:
                        continue
                    with self.sf.begin() as s:
                        s.add(AIStrategyRow(id=gid, run=src.run, hypothesis_id=src.hypothesis_id, family=src.family,
                                            hypothesis=src.hypothesis, design={**src.design, "symbol": sym, "timeframe": tf},
                                            status="CODE_READY", code=src.code, code_hash=src.code_hash,
                                            attempts=[], isolation=src.isolation, sources=src.sources,
                                            optimization={"note": f"generalisation of adopted {ext_id}"},
                                            created_at=self.clock(), updated_at=self.clock()))
                    self.store.enqueue("ai_evaluate", {"id": gid}, f"ai:{src.run}:evaluate:{gid}", max_attempts=2)
                    queued.append(gid)
        return {"id": ext_id, "status": "ADOPTED" if adopt else "REJECTED", "generalisation_runs": queued}

    def extensions(self) -> list[dict]:
        with self.sf() as s:
            return [{k: v for k, v in _row_dict(r).items() if k != "code"}
                    for r in s.scalars(select(GrammarExtensionRow).order_by(GrammarExtensionRow.version))]

    def _critic(self, row: AIStrategyRow, jr: dict, metrics: dict) -> dict:
        try:
            if not self.llm.availability(probe=False)["available"]:
                return {"status": "skipped", "reason": "AI paused; deterministic verdict stands"}
            rv = self.agents.critique(row.hypothesis, row.code, {"verdict": jr["verdict"], "failed_hard": jr["failed_hard"],
                                                                 **{k: v for k, v in metrics.items() if k != "dsr_contexts"}})
            return {"status": "ok", **rv.model_dump(mode="json")}
        except Exception as exc:  # noqa: BLE001 - the Critic LLM is advisory; failure never upgrades a verdict
            return {"status": "error", "reason": f"{type(exc).__name__}: {str(exc)[:300]}"}

    def _dev_trial_sharpes(self) -> list[float]:
        from ..registry.db import ExperimentRow
        with self.sf() as s:
            rows = s.scalars(select(ExperimentRow.payload).where(ExperimentRow.kind == "grid_dev"))
            return [p["sharpe_ann"] for p in map(json.loads, rows) if p.get("status") == "ok" and "sharpe_ann" in p]

    def _candidate(self, fp, reg_id, row, spec_view, status, *, sig=None, verdict=None, pf=None, failed=None,
                   metrics=None) -> None:
        with self.sf() as s:
            new_candidate = s.get(CandidateRow, fp) is None
        if new_candidate:                                    # lineage: inherits the run's exposure, LLM-written code
            self.exposures.record("candidate", reg_id, "llm_model_knowledge", "potentially_contaminated",
                                  origin="ai", run=row.run)
            base = row.id.split(":gen:")[0]                  # generalisations inherit from their source strategy
            self.exposures.inherit("candidate", reg_id, f"ai_strategy:{row.id}", f"ai_strategy:{base}",
                                   f"ai_run:{row.run}")
            if self.run_lane(row.run) == "prospective":     # contemporary information: prospective evidence only
                self.exposures.record("candidate", reg_id, "research_publications", "holdout_sealed", None,
                                      lane="prospective", validation_eligibility="prospective_only", run=row.run)
        with self.sf.begin() as s:
            if s.get(CandidateRow, fp) is None:
                s.add(CandidateRow(fingerprint=fp, strategy_id=reg_id, cycle=None, origin="ai",
                                   reason=f"AI run {row.run}: {row.hypothesis.get('title', '')}"[:2000],
                                   spec=_clean(spec_view), status=status, verdict=verdict, pass_fraction=pf,
                                   failed_hard=_clean(failed), metrics=_clean(metrics), signature=_clean(sig)))

    def _finish_run_if_done(self, n: int) -> None:
        left = [a for a in self.ai_strategies(run=n) if a["status"] in ("DESIGNED", "CODE_READY")]
        if not left and self._run(n) and self._run(n).status == "RUNNING":
            self._set_run(n, status="DONE", finished_at=self.clock())

    def status(self) -> dict:
        with self.sf() as s:
            runs = [{"n": r.n, "status": r.status, "started": r.started_at, "summary": r.summary,
                     "availability": (r.availability or {}).get("status")}
                    for r in s.scalars(select(AIRunRow).order_by(AIRunRow.n.desc()).limit(20))]
        strats = [{k: a[k] for k in ("id", "status", "verdict", "strategy_id", "family", "pass_fraction")}
                  for a in self.ai_strategies()]
        return {"runs": runs, "strategies": strats, "grammar_extensions": self.extensions()}
