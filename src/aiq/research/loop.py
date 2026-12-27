"""Continuous Autonomous Research Loop (CARL).

A research cycle never ends the research process, whatever its outcome (NO TRADE included):

  research_cycle  -> analyse why previous strategies failed (deterministic, from the ledger)
                  -> plan new, structurally and behaviourally distinct candidates (grammar generator + queued
                     LLM proposals), within research budgets
                  -> enqueue one `evaluate_candidate` task per candidate, a `literature_scan` and a `cycle_finalize`
  evaluate_candidate -> novelty check, dev-grid optimisation, walk-forward, one OOS evaluation, cost stress,
                     benchmarks, look-ahead check, cross-run deflated Sharpe, Critic gates, lifecycle transition
  cycle_finalize  -> waits (Defer) until every candidate is done, aggregates, champion-challenger with a one-time
                     ledgered holdout confirmation, writes the cycle report and ENQUEUES THE NEXT research_cycle
  strategy_monitor -> periodically re-validates VALIDATED / PAPER_TRADING strategies under the current
                     multiple-testing burden and current data; failures are rejected or suspended

All state lives in the database (cycles, candidates, champions, tasks, agent state, ledger), so a restart resumes
where it stopped. Nothing here can trade, change risk limits, touch validation thresholds or approve live trading.
"""
from __future__ import annotations

import json
import logging
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, DateTime, Float, Integer, String, Text, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..backtesting.costs import CostModel, ExecutionConstraints
from ..backtesting.engine import run_backtest
from ..backtesting.metrics import compute_metrics
from ..config import Settings, load_yaml
from ..market_data.models import BARS_PER_YEAR
from ..market_data.store import load_dataset
from ..orchestration.orchestrator import Defer, HandlerResult, PermanentError
from ..orchestration.research_pipeline import evaluate_strategy, judge_and_record, validation_selection_context
from ..orchestration.task_store import TaskRow, TaskStore
from ..registry.db import Base, ExperimentRow, HoldoutAccessRow, Registry, StrategyRow, _clean, utcnow
from ..registry.lifecycle import Actor, State
from ..registry.promotion import gates_digest
from ..validation.critic import evaluate_gates
from ..validation.splits import ResearchSplits
from .spec import MEAN_REVERSION, ComposedStrategy, Entry, StrategySpec, all_structures

log = logging.getLogger("aiq.research_loop")

KINDS = ("research_cycle", "evaluate_candidate", "cycle_finalize", "strategy_monitor", "literature_scan")

ENTRY_RATIONALE = {
    Entry.ma_cross: "Trend persistence: slow information diffusion and herding in crypto keep trends alive.",
    Entry.price_above_ma: "Trend persistence measured against a moving-average regime line.",
    Entry.donchian_high: "Breakouts to new highs attract momentum flows (channel breakout).",
    Entry.tsmom: "Time-series momentum: past returns predict near-term returns in trending assets.",
    Entry.rsi_oversold: "Short-term overreaction: liquidity-driven selloffs partially revert.",
    Entry.bollinger_low: "Statistical overextension below the mean tends to revert.",
    Entry.atr_breakout: "Volatility-scaled breakout filters noise relative to typical range.",
    Entry.vol_squeeze_breakout: "Volatility clustering: compressed volatility precedes directional expansion.",
    Entry.pullback_in_uptrend: "Buying temporary dips inside a long-term uptrend (trend + reversion).",
}


# ---------------------------------------------------------------------------------------------- persistence
class ResearchCycleRow(Base):
    __tablename__ = "research_cycles"
    n: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[str] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(24))  # RUNNING | FINALIZED | BUDGET_EXHAUSTED | GRAMMAR_EXHAUSTED
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    analysis: Mapped[dict] = mapped_column(JSON, default=dict)
    plan: Mapped[dict] = mapped_column(JSON, default=dict)
    summary: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    next_cycle_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CandidateRow(Base):
    __tablename__ = "research_candidates"
    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)  # structure hash: never re-tested
    strategy_id: Mapped[str] = mapped_column(String(64))
    cycle: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    origin: Mapped[str] = mapped_column(String(16))         # generator | llm
    reason: Mapped[str] = mapped_column(Text, default="")   # why it was planned (explore/exploit/source)
    spec: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(24))
    # QUEUED (llm, waiting for a cycle) | PLANNED | EVALUATED | DUPLICATE_BEHAVIOUR | FAILED
    verdict: Mapped[str | None] = mapped_column(String(24), nullable=True)
    pass_fraction: Mapped[float | None] = mapped_column(Float, nullable=True)
    failed_hard: Mapped[list | None] = mapped_column(JSON, nullable=True)
    metrics: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    signature: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChampionRow(Base):
    __tablename__ = "research_champions"
    slot: Mapped[str] = mapped_column(String(32), primary_key=True)  # one paper champion per symbol
    strategy_id: Mapped[str] = mapped_column(String(64))
    oos_sharpe: Mapped[float] = mapped_column(Float)
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChampionEventRow(Base):
    __tablename__ = "research_champion_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slot: Mapped[str] = mapped_column(String(32))
    event: Mapped[str] = mapped_column(String(32))
    strategy_id: Mapped[str] = mapped_column(String(64))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ResearchMaterialRow(Base):
    __tablename__ = "research_material"
    url: Mapped[str] = mapped_column(String(500), primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    query: Mapped[str] = mapped_column(String(300))
    title: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    cycle: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default="NEW")  # NEW | SENT_TO_LLM | AWAITING_LLM


class HistoricalSearch(BaseModel):
    """Owner decision switch: `paused` stops NEW deterministic cycles and AI research runs (both spend looks at the
    reused BTC/ETH validation split). Work already in flight finishes; data, paper, reports and monitoring go on."""
    model_config = ConfigDict(extra="forbid")
    paused: bool = False
    since: str = ""
    reason: str = ""


def search_pause(config_dir: Path) -> str | None:
    """The reason if the owner paused the v1 search, else None. Every entry point that spends v1 validation looks asks."""
    hs = HistoricalSearch(**load_yaml(config_dir / "research_loop.yaml").get("historical_search", {}))
    return (hs.reason or "paused") if hs.paused else None


class LoopConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int
    historical_search: HistoricalSearch = Field(default_factory=HistoricalSearch)
    cycle_interval_seconds: int = Field(ge=60)
    max_cycles_per_day: int = Field(ge=1, le=96)
    candidates_per_cycle: int = Field(ge=1, le=50)
    max_total_trials: int = Field(ge=1)
    exploration_epsilon: float = Field(ge=0.0, le=1.0)
    signature_corr_threshold: float = Field(gt=0.0, le=1.0)
    finalize_poll_seconds: int = Field(ge=1)
    max_finalize_defers: int = Field(ge=1)
    champion_margin_sharpe: float = Field(ge=0.0)
    holdout_min_sharpe: float
    evaluation_max_attempts: int = Field(ge=1, le=5)
    seed: int = 7
    symbols: list[str] | None = None       # default: research.yaml universe
    timeframes: list[str] | None = None
    literature: dict = Field(default_factory=dict)
    ai_engine: dict = Field(default_factory=dict)   # validated by ai_engine.AIEngineConfig
    research_adoption: dict = Field(default_factory=dict)   # validated by research.adoption.AdoptionConfig


# ---------------------------------------------------------------------------------------------- analysis
COMPONENTS = ("entry", "exit", "filter", "sizing", "symbol", "timeframe")
GATE_QUERIES = {  # literature topics that address a dominant failure cause
    "net_return_2x_costs": "transaction costs turnover cryptocurrency trading strategy",
    "oos_net_return": "out-of-sample performance cryptocurrency technical trading rules",
    "oos_sharpe": "risk-adjusted returns bitcoin trend following",
    "deflated_sharpe": "multiple testing data snooping technical trading rules",
    "param_stability": "robust parameter selection trading strategy overfitting",
    "trade_concentration": "exit rules trailing stop momentum crypto",
    "walk_forward": "regime change cryptocurrency momentum reversal",
    "oos_profit_factor": "volatility timing cryptocurrency returns",
}


def _components(spec: dict) -> list[str]:
    return [f"{c}:{spec[c]}" for c in COMPONENTS]


def read_verdicts(sf: sessionmaker[Session]) -> list[dict]:
    """All Critic verdicts ever recorded (library runs + loop candidates), from the tamper-evident ledger."""
    out = []
    with sf() as s:
        for r in s.scalars(select(ExperimentRow).where(ExperimentRow.kind == "critic_verdict")
                           .order_by(ExperimentRow.seq)):
            p = json.loads(r.payload)
            d = p.get("decision", {})
            parts = r.strategy_id.split(":")
            tf = p.get("timeframe") or (parts[-1] if len(parts) >= 3 else None)
            hg = d.get("hard_gates", {})
            out.append({"strategy_id": r.strategy_id, "verdict": d.get("verdict"), "timeframe": tf,
                        "failed_hard": d.get("failed_hard", []), "failed_soft": d.get("failed_soft", []),
                        "pass_fraction": (sum(bool(v) for v in hg.values()) / len(hg)) if hg else 0.0,
                        "oos_sharpe": p.get("oos", {}).get("sharpe")})
    return out


def analyze_failures(verdicts: list[dict], candidates: list[dict]) -> dict:
    """Deterministic root-cause analysis of previous strategies. Produces explicit, logged planning adjustments."""
    rejected = [v for v in verdicts if v["verdict"] == "REJECTED"]
    gates = sorted({g for v in verdicts for g in v["failed_hard"]})
    gate_fail = {g: round(float(np.mean([g in v["failed_hard"] for v in rejected])), 3) for g in gates} if rejected else {}
    by_tf: dict[str, dict] = {}
    for tf in sorted({v["timeframe"] for v in rejected if v["timeframe"]}):
        rows = [v for v in rejected if v["timeframe"] == tf]
        by_tf[tf] = {"n": len(rows), **{g: round(float(np.mean([g in v["failed_hard"] for v in rows])), 3)
                                         for g in gates}}
    soft_bh = [v for v in verdicts if "beats_buy_and_hold_sharpe" in v["failed_soft"]]
    comp: dict[str, list[float]] = {}
    for c in candidates:
        if c.get("pass_fraction") is None:
            continue
        for k in _components(c["spec"]):
            comp.setdefault(k, []).append(c["pass_fraction"])
    comp_stats = {k: {"n": len(v), "mean_pass": round(float(np.mean(v)), 3)} for k, v in sorted(comp.items())}
    near = sorted(verdicts, key=lambda v: -v["pass_fraction"])[:5]

    adj: list[dict] = []
    cost_gate = "net_return_2x_costs"
    if by_tf:
        rates = {tf: d.get(cost_gate, 0.0) for tf, d in by_tf.items()}
        worst = max(rates, key=rates.get)
        if rates[worst] >= 0.7 and rates[worst] > min(rates.values()) + 0.1:
            adj.append({"component": f"timeframe:{worst}", "factor": 0.5,
                        "reason": f"cost-stress failures dominate on {worst} ({rates[worst]:.0%}); prefer slower bars"})
    if gate_fail.get("trade_concentration", 0) >= 0.4:
        for x in ("trailing_atr", "time_stop"):
            adj.append({"component": f"exit:{x}", "factor": 1.5,
                        "reason": "profits concentrated in few trades; try exits that bank or cut trades"})
    if verdicts and len(soft_bh) / len(verdicts) >= 0.6:
        for f in ("filter:trend", "filter:low_vol", "filter:trend_and_low_vol", "sizing:vol_target"):
            adj.append({"component": f, "factor": 1.3,
                        "reason": "most strategies lose to buy & hold; add regime filters / volatility targeting"})
    if gate_fail.get("oos_sharpe", 0) >= 0.8 and gate_fail.get("walk_forward", 0) >= 0.5:
        for e in MEAN_REVERSION:
            adj.append({"component": f"entry:{e.value}", "factor": 1.3,
                        "reason": "trend rules fail out of sample and across walk-forward folds; diversify family"})
    dominant = sorted(gate_fail.items(), key=lambda kv: -kv[1])[:3]
    return {"n_verdicts": len(verdicts), "n_rejected": len(rejected),
            "n_approved": sum(v["verdict"] == "APPROVED_FOR_PAPER" for v in verdicts),
            "gate_failure_rate": gate_fail, "by_timeframe": by_tf, "dominant_causes": dominant,
            "lost_to_buy_and_hold_share": round(len(soft_bh) / len(verdicts), 3) if verdicts else None,
            "near_misses": [{k: v[k] for k in ("strategy_id", "pass_fraction", "failed_hard", "oos_sharpe")}
                            for v in near],
            "component_scores": comp_stats, "adjustments": adj}


def component_weights(analysis: dict) -> dict[str, float]:
    """Beta(1,1)-smoothed mean gate pass fraction per component, times explicit analysis adjustments."""
    w: dict[str, float] = {}
    for k, st in analysis.get("component_scores", {}).items():
        w[k] = (1.0 + st["mean_pass"] * st["n"]) / (2.0 + st["n"])
    for a in analysis.get("adjustments", []):
        w[a["component"]] = w.get(a["component"], 0.5) * a["factor"]
    return w


def _distance(a: StrategySpec, b: StrategySpec) -> int:
    sa, sb = a.structure(), b.structure()
    return sum(sa[c] != sb[c] for c in COMPONENTS)


def plan_candidates(rng: np.random.Generator, analysis: dict, tested: set[str], symbols: list[str],
                    timeframes: list[str], k: int, epsilon: float) -> list[tuple[StrategySpec, str]]:
    """Pick k untested structures. Epsilon share explores uniformly; the rest exploits component weights.
    Every pick differs from the others of the cycle in at least two components (diversity)."""
    weights = component_weights(analysis)
    pool = [s for s in all_structures(symbols, timeframes) if s.fingerprint() not in tested]
    chosen: list[tuple[StrategySpec, str]] = []
    while len(chosen) < k and pool:
        eligible = [s for s in pool if all(_distance(s, c) >= 2 for c, _ in chosen)] or pool
        if rng.random() < epsilon:
            pick, why = eligible[int(rng.integers(len(eligible)))], "explore: uniform over untested structures"
        else:
            w = np.array([math.prod(weights.get(c, 0.5) for c in _components(s.structure())) for s in eligible])
            pick = eligible[int(rng.choice(len(eligible), p=w / w.sum()))]
            top = sorted(((weights.get(c, 0.5), c) for c in _components(pick.structure())), reverse=True)[:2]
            why = "exploit: component weights " + ", ".join(f"{c}={v:.2f}" for v, c in top)
        chosen.append((pick, why))
        pool.remove(pick)
    return chosen


def queue_candidate(sf: sessionmaker[Session], spec: StrategySpec, origin: str, reason: str) -> bool:
    """Queue an externally proposed (e.g. LLM) spec for the next cycle. False if the structure is known."""
    with sf.begin() as s:
        if s.get(CandidateRow, spec.fingerprint()) is not None:
            return False
        s.add(CandidateRow(fingerprint=spec.fingerprint(), strategy_id=spec.strategy_id(), cycle=None,
                           origin=origin, reason=reason[:2000], spec=spec.structure(), status="QUEUED"))
    from ..config import REPO_ROOT
    from .information_policy import InformationPolicy
    from .provenance import ExposureLedger
    pol = InformationPolicy.load(REPO_ROOT / "config")
    if pol.lineage(origin) != "historical":                  # proposed by an LLM: direct model-knowledge exposure
        ExposureLedger(sf, pol.version).record("candidate", spec.strategy_id(), "llm_model_knowledge",
                                               "potentially_contaminated", origin=origin, reason=reason[:300])
    return True


def _signature_dup(sig: list[float], others: list[tuple[str, list[float]]], thr: float) -> tuple[str, float] | None:
    a = np.asarray(sig, float)
    if a.std() == 0:
        return None
    best = None
    for sid, o in others:
        b = np.asarray(o, float)
        n = min(len(a), len(b))
        if n < 10 or b[:n].std() == 0 or a[:n].std() == 0:
            continue
        c = float(np.corrcoef(a[:n], b[:n])[0, 1])
        if c > thr and (best is None or c > best[1]):
            best = (sid, c)
    return best


# ---------------------------------------------------------------------------------------------- the loop
class ResearchLoop:
    def __init__(self, settings: Settings, registry: Registry, store: TaskStore, llm=None, fetcher=None,
                 clock=lambda: datetime.now(UTC)):
        self.settings, self.reg, self.store, self.sf = settings, registry, store, registry.sf
        self.llm, self.fetcher, self.clock = llm, fetcher, clock
        Base.metadata.create_all(self.sf.kw["bind"])  # loop tables (idempotent)
        self.rcfg = load_yaml(settings.config_dir / "research.yaml")
        self.gates = load_yaml(settings.config_dir / "validation.yaml")
        from .information_policy import InformationPolicy
        self.info_policy = InformationPolicy.load(settings.config_dir)
        self.cfg = LoopConfig(**load_yaml(settings.config_dir / "research_loop.yaml"))
        self.symbols = self.cfg.symbols or self.rcfg["universe"]["symbols"]
        self.timeframes = self.cfg.timeframes or self.rcfg["universe"]["timeframes"]
        try:
            (settings.reports_dir / "cycles").mkdir(parents=True, exist_ok=True)
        except OSError:  # read-only consumers (dashboard) never write cycle reports
            log.warning("reports dir %s is not writable; cycle reports disabled here", settings.reports_dir)

    @property
    def promotion_gate(self):
        if getattr(self, "_promotion_gate", None) is None:
            from ..registry.promotion import PaperPromotionGate
            from ..risk.persistence import PersistentKillSwitch
            account = load_yaml(self.settings.config_dir / "paper.yaml")["account"]

            def mode() -> str:
                return PersistentKillSwitch(self.sf, scope=f"paper:{account}").refresh().value
            self._promotion_gate = PaperPromotionGate(self.reg, self.settings.config_dir, kill_switch_mode=mode,
                                                      clock=self.clock)
        return self._promotion_gate

    def handlers(self) -> dict:
        return {"research_cycle": self.research_cycle, "evaluate_candidate": self.evaluate_candidate,
                "cycle_finalize": self.cycle_finalize, "strategy_monitor": self.strategy_monitor,
                "literature_scan": self.literature_scan}

    # ---- helpers
    def _candidates(self, **where) -> list[dict]:
        with self.sf() as s:
            q = select(CandidateRow)
            for k, v in where.items():
                q = q.where(getattr(CandidateRow, k) == v)
            return [{c.name: getattr(r, c.name) for c in CandidateRow.__table__.columns} for r in s.scalars(q)]

    def dev_trial_sharpes(self) -> list[float]:
        with self.sf() as s:
            rows = s.scalars(select(ExperimentRow.payload).where(ExperimentRow.kind == "grid_dev"))
            return [p["sharpe_ann"] for p in map(json.loads, rows) if p.get("status") == "ok" and "sharpe_ann" in p]

    def _enqueue_next(self, n: int, delay: int) -> datetime:
        at = self.clock() + timedelta(seconds=delay)
        self.store.enqueue("research_cycle", {"n": n, "chained": True}, f"cycle-next:{n}", not_before=at,
                           max_attempts=3)
        with self.sf.begin() as s:
            row = s.get(ResearchCycleRow, n - 1)
            if row is not None:
                row.next_cycle_at = at
        return at

    # ---- research_cycle -------------------------------------------------------------------------------
    def research_cycle(self, task: TaskRow) -> HandlerResult:
        if self.cfg.historical_search.paused:      # the hourly watchdog restarts cycles once the switch is off
            return HandlerResult({"action": "noop", "reason": f"search paused: {self.cfg.historical_search.reason}"})
        now = self.clock()
        chained = bool(task.payload.get("chained"))
        with self.sf() as s:
            own = s.scalar(select(ResearchCycleRow).where(ResearchCycleRow.task_id == task.id))
            running = s.scalar(select(ResearchCycleRow).where(ResearchCycleRow.status == "RUNNING"))
            last_n = s.scalar(select(ResearchCycleRow.n).order_by(ResearchCycleRow.n.desc()).limit(1)) or 0
            recent = list(s.scalars(select(ResearchCycleRow.started_at).where(
                ResearchCycleRow.started_at > now - timedelta(days=1))))
        if own is None:
            if running is not None and not self._abandon_if_stale(running):
                return HandlerResult({"action": "noop", "reason": f"cycle {running.n} is running"})
            if not chained and [t for t in self.store.active(["research_cycle"], prefix="cycle-next:")]:
                return HandlerResult({"action": "noop", "reason": "next cycle already scheduled"})
            if len(recent) >= self.cfg.max_cycles_per_day:
                oldest = min(r if r.tzinfo else r.replace(tzinfo=UTC) for r in recent)
                wait = int((oldest + timedelta(days=1) - now).total_seconds()) + 1
                if chained:
                    raise Defer(max(wait, 60), "daily cycle budget reached")
                return HandlerResult({"action": "noop", "reason": "daily cycle budget reached"})
            n = last_n + 1
            try:
                with self.sf.begin() as s:
                    s.add(ResearchCycleRow(n=n, task_id=task.id, status="RUNNING", started_at=now))
            except IntegrityError:
                return HandlerResult({"action": "noop", "reason": f"cycle {n} claimed by another task"})
        else:
            n = own.n
            if own.status != "RUNNING":
                return HandlerResult({"action": "noop", "reason": f"cycle {n} already {own.status}"})
        log.info("cycle %d started (%s)", n, "chained" if chained else "watchdog/manual")

        # 1. failure analysis over everything tested so far
        analysis = analyze_failures(read_verdicts(self.sf), self._candidates())
        trials_used = len(self.dev_trial_sharpes())
        budget = {"dev_trials_used": trials_used, "max_total_trials": self.cfg.max_total_trials,
                  "cycles_last_24h": len(recent) + 1, "max_cycles_per_day": self.cfg.max_cycles_per_day}
        if self.llm is not None:
            budget["llm"] = self.llm.usage_summary()
        if trials_used >= self.cfg.max_total_trials:
            return self._close_empty(n, analysis, budget, "BUDGET_EXHAUSTED",
                                     "multiple-testing / compute budget exhausted; owner must raise it (new version)")

        # 2. plan (idempotent on restart: reuse the plan already stored for this cycle)
        planned = self._candidates(cycle=n)
        if not planned:
            queued = self._candidates(status="QUEUED")[: self.cfg.candidates_per_cycle]
            tested = {c["fingerprint"] for c in self._candidates()}
            rng = np.random.default_rng(self.cfg.seed * 100_003 + n)
            k = self.cfg.candidates_per_cycle - len(queued)
            gen = plan_candidates(rng, analysis, tested, self.symbols, self.timeframes, k, self.cfg.exploration_epsilon)
            with self.sf.begin() as s:
                for q in queued:
                    row = s.get(CandidateRow, q["fingerprint"])
                    row.cycle, row.status, row.updated_at = n, "PLANNED", now
                for spec, why in gen:
                    s.add(CandidateRow(fingerprint=spec.fingerprint(), strategy_id=spec.strategy_id(), cycle=n,
                                       origin="generator", reason=why, spec=spec.structure(), status="PLANNED"))
            planned = self._candidates(cycle=n)
        if not planned:
            return self._close_empty(n, analysis, budget, "GRAMMAR_EXHAUSTED",
                                     "every structure in the grammar has been tested; awaiting new LLM/source ideas")
        plan = {"candidates": [{"strategy_id": c["strategy_id"], "origin": c["origin"], "reason": c["reason"],
                                "spec": c["spec"]} for c in planned], "budget": budget}
        with self.sf.begin() as s:
            row = s.get(ResearchCycleRow, n)
            row.analysis, row.plan = _clean(analysis), _clean(plan)

        # 3. enqueue work (idempotency keys make this safe to repeat after a crash)
        for c in planned:
            self.store.enqueue("evaluate_candidate", {"cycle": n, "fingerprint": c["fingerprint"]},
                               f"cycle:{n}:cand:{c['fingerprint'][:16]}", parent=task,
                               max_attempts=self.cfg.evaluation_max_attempts)
        if self.cfg.literature.get("enabled", True):
            self.store.enqueue("literature_scan", {"cycle": n}, f"cycle:{n}:literature", parent=task, max_attempts=2)
        self.store.enqueue("cycle_finalize", {"cycle": n}, f"cycle:{n}:finalize", parent=task, max_attempts=3,
                           not_before=self.clock() + timedelta(seconds=self.cfg.finalize_poll_seconds))
        log.info("cycle %d planned %d candidates; dominant failure causes: %s; adjustments: %d", n, len(planned),
                 analysis["dominant_causes"], len(analysis["adjustments"]))
        return HandlerResult({"action": "started", "cycle": n, "candidates": len(planned),
                              "dominant_causes": str(analysis["dominant_causes"])})

    def _abandon_if_stale(self, cyc: ResearchCycleRow) -> bool:
        """A RUNNING cycle with no live task left (e.g. its finalize task died after bounded retries) would block the
        loop forever. The watchdog marks it ABANDONED (recorded, never hidden) so a new cycle can start."""
        live = self.store.active(list(KINDS), prefix=f"cycle:{cyc.n}:")
        own_live = [t for t in self.store.active(["research_cycle"]) if t.id == cyc.task_id]
        if live or own_live:
            return False
        with self.sf.begin() as s:
            row = s.get(ResearchCycleRow, cyc.n)
            row.status, row.finished_at = "ABANDONED", self.clock()
            row.summary = {"cycle": cyc.n, "status": "ABANDONED", "system_output": "NO TRADE",
                           "reason": "no live task left for this cycle (task failures exhausted retries)"}
        self._write_report(cyc.n)
        log.error("cycle %d abandoned: no live tasks left; starting a new cycle", cyc.n)
        return True

    def _close_empty(self, n: int, analysis: dict, budget: dict, status: str, why: str) -> HandlerResult:
        summary = {"cycle": n, "status": status, "reason": why, "system_output": "NO TRADE", "budget": budget}
        with self.sf.begin() as s:
            row = s.get(ResearchCycleRow, n)
            row.status, row.analysis, row.summary, row.finished_at = status, _clean(analysis), _clean(summary), self.clock()
        at = self._enqueue_next(n + 1, self.cfg.cycle_interval_seconds)
        self._write_report(n)
        log.warning("cycle %d closed: %s (%s); next cycle at %s", n, status, why, at.isoformat())
        return HandlerResult({"action": status, "cycle": n, "next_cycle_at": at.isoformat()})

    # ---- evaluate_candidate ---------------------------------------------------------------------------
    def evaluate_candidate(self, task: TaskRow) -> HandlerResult:
        fp = task.payload["fingerprint"]
        with self.sf() as s:
            c = s.get(CandidateRow, fp)
        if c is None:
            raise PermanentError(f"unknown candidate {fp}")
        if c.status in ("EVALUATED", "DUPLICATE_BEHAVIOUR", "FAILED"):
            return HandlerResult({"strategy_id": c.strategy_id, "status": c.status, "note": "already done"})
        spec = StrategySpec(**c.spec)
        sid = spec.strategy_id()
        df, ds_id = load_dataset(self.settings.data_dir, spec.symbol, spec.timeframe)
        splits = ResearchSplits(self.rcfg)
        dev_df, dev_w = splits.history_until(df, "development")

        # Novelty: behavioural signature (weekly mean dev exposure, default params) vs everything evaluated before.
        sig = ComposedStrategy(spec).target_exposure(dev_df).loc[dev_w.start:].resample("7D").mean().round(4).tolist()
        others = [(o["strategy_id"], o["signature"]) for o in self._candidates(status="EVALUATED") if o["signature"]]
        dup = _signature_dup(sig, others, self.cfg.signature_corr_threshold)
        if dup is not None:
            self.reg.record_experiment(sid, "novelty", ds_id, "development", "novelty_reject",
                                       {"spec": spec.structure(), "duplicate_of": dup[0], "corr": dup[1]})
            self._update(fp, status="DUPLICATE_BEHAVIOUR", signature=sig,
                         metrics={"duplicate_of": dup[0], "corr": round(dup[1], 4)})
            log.info("candidate %s rejected as behavioural duplicate of %s (corr %.3f)", sid, dup[0], dup[1])
            return HandlerResult({"strategy_id": sid, "status": "DUPLICATE_BEHAVIOUR", "duplicate_of": dup[0]})

        meta = {"family": f"composed:{spec.entry.value}", "source": f"aiq grammar ({c.origin}): {c.reason[:200]}",
                "rationale": ENTRY_RATIONALE[spec.entry],
                "weaknesses": ["grammar-generated; selected from many trials (see deflated Sharpe)",
                               "long-only spot; no short side in bear markets"],
                "code_hash": ComposedStrategy.code_hash()}
        r = evaluate_strategy(lambda **p: ComposedStrategy(spec, **p), spec.param_grid(),
                              {"strategy": sid, "symbol": spec.symbol, "timeframe": spec.timeframe},
                              str(self.settings.data_dir), self.rcfg, meta)
        # Cross-run multiple-testing context: every dev configuration ever ledgered plus this candidate's.
        all_sr = np.array(self.dev_trial_sharpes() + r["dev_trial_sharpes_ann"])
        var_ann = float(all_sr.var(ddof=1)) if len(all_sr) > 1 else 0.0
        n_val, var_val = validation_selection_context(self.reg)
        row = judge_and_record(self.reg, r, self.gates, len(all_sr), var_ann, strategy_id=sid,
                               rule=spec.describe(), extra_contexts=[("validation_reuse", n_val, var_val)])
        if row["verdict"] == "SKIPPED":
            self._update(fp, status="FAILED", metrics={"skipped": row["reason"]})
            return HandlerResult({"strategy_id": sid, "status": "SKIPPED", "reason": row["reason"]})
        hg = row["hard_gates"]
        keep = ("oos_sharpe", "oos_net_return", "oos_max_dd", "oos_pf", "oos_trades", "dsr", "dsr_contexts", "wf_sharpe",
                "param_stability", "cost_2x_net_return", "bh_sharpe", "config_hash", "params")
        self._update(fp, status="EVALUATED", verdict=row["verdict"], failed_hard=row["failed_hard"],
                     pass_fraction=sum(map(bool, hg.values())) / len(hg), signature=sig,
                     metrics={**{k: row[k] for k in keep}, "n_trials_context": len(all_sr)})
        log.info("candidate %s [%s] -> %s (OOS SR %.2f, DSR %.3f, failed: %s)", sid, spec.describe(),
                 row["verdict"], row["oos_sharpe"], row["dsr"], ",".join(row["failed_hard"]) or "-")
        return HandlerResult({"strategy_id": sid, "verdict": row["verdict"], "oos_sharpe": row["oos_sharpe"],
                              "dsr": row["dsr"], "failed_hard": ",".join(row["failed_hard"])})

    def _update(self, fp: str, **fields) -> None:
        with self.sf.begin() as s:
            row = s.get(CandidateRow, fp)
            for k, v in fields.items():
                setattr(row, k, _clean(v))
            row.updated_at = self.clock()

    # ---- cycle_finalize -------------------------------------------------------------------------------
    def cycle_finalize(self, task: TaskRow) -> HandlerResult:
        n = int(task.payload["cycle"])
        pending = self.store.active(["evaluate_candidate", "literature_scan"], prefix=f"cycle:{n}:")
        if pending:
            raise Defer(self.cfg.finalize_poll_seconds, f"{len(pending)} cycle tasks still running")
        with self.sf() as s:
            cyc = s.get(ResearchCycleRow, n)
        if cyc is None:
            raise PermanentError(f"unknown cycle {n}")
        if cyc.status != "RUNNING":
            return HandlerResult({"cycle": n, "note": f"already {cyc.status}"})
        cands = self._candidates(cycle=n)
        for c in cands:  # evaluation tasks that died (bounded retries) are recorded, never hidden
            if c["status"] == "PLANNED":
                self._update(c["fingerprint"], status="FAILED", metrics={"error": "evaluation task exhausted retries"})
        cands = self._candidates(cycle=n)
        approved = [c for c in cands if c["verdict"] == "APPROVED_FOR_PAPER"]
        champion_events = [self._champion_challenger(c) for c in approved]
        with self.sf() as s:
            champions = {r.slot: r.strategy_id for r in s.scalars(select(ChampionRow))}
            holdout_uses = len(list(s.scalars(select(HoldoutAccessRow))))
        counts: dict[str, int] = {}
        for c in cands:
            key = c["verdict"] or c["status"]
            counts[key] = counts.get(key, 0) + 1
        cycle_analysis = analyze_failures(
            [v for v in read_verdicts(self.sf) if v["strategy_id"] in {c["strategy_id"] for c in cands}], cands)
        summary = {"cycle": n, "status": "FINALIZED", "candidates": len(cands), "outcomes": counts,
                   "champion_events": champion_events, "paper_champions": champions,
                   "system_output": "PAPER_CANDIDATES" if champions else "NO TRADE",
                   "cycle_failure_analysis": {k: cycle_analysis[k] for k in ("gate_failure_rate", "dominant_causes")},
                   "holdout_accesses_total": holdout_uses, "ledger_verified": self.reg.verify_ledger()[0],
                   "results": [{k: c[k] for k in ("strategy_id", "origin", "status", "verdict", "failed_hard",
                                                  "pass_fraction")} | {"spec": c["spec"],
                                                                       "metrics": c["metrics"]} for c in cands]}
        at = self._enqueue_next(n + 1, self.cfg.cycle_interval_seconds)
        summary["next_cycle_at"] = at.isoformat()
        with self.sf.begin() as s:
            row = s.get(ResearchCycleRow, n)
            row.status, row.summary, row.finished_at, row.next_cycle_at = "FINALIZED", _clean(summary), self.clock(), at
        path = self._write_report(n)
        log.info("cycle %d finalized: outcomes=%s -> %s; next cycle %d scheduled at %s (report %s)", n, counts,
                 summary["system_output"], n + 1, at.isoformat(), path.name)
        return HandlerResult({"cycle": n, "outcomes": json.dumps(counts), "system_output": summary["system_output"],
                              "next_cycle": n + 1, "next_cycle_at": at.isoformat()})

    def _champion_challenger(self, c: dict) -> dict:
        """APPROVED_FOR_PAPER challenger vs the symbol's paper champion. A challenger must beat the champion's OOS
        Sharpe by a margin, pass the promotion gate and a ONE-TIME, ledgered holdout confirmation (Critic) before
        PAPER_TRADING. With no champion it becomes the champion. Otherwise it trades on paper NEXT TO the champion
        and a forward contest decides the slot (portfolio/champion_challenger.py); historical evidence alone
        never replaces a champion."""
        spec = StrategySpec(**c["spec"])
        sid, slot, sr = c["strategy_id"], spec.symbol, c["metrics"]["oos_sharpe"]
        with self.sf() as s:
            champ = s.get(ChampionRow, slot)
            used = s.scalar(select(HoldoutAccessRow).where(HoldoutAccessRow.strategy_id == sid))
        if champ is not None and sr <= champ.oos_sharpe + self.cfg.champion_margin_sharpe:
            return self._event(slot, "challenger_not_better", sid, {"champion": champ.strategy_id, "oos_sharpe": sr})
        if used is not None:
            return self._event(slot, "holdout_already_used", sid, {})
        champ_cfg = None
        # contest preconditions are checked BEFORE the one-time holdout access, so a challenger that cannot be
        # put into a contest never consumes it
        try:
            cc = self.champion_challenger
            cc.protocol()
            running = cc.open_contest(slot)
        except Exception as exc:  # noqa: BLE001 - unreadable contest protocol / tables: block, keep finalizing
            log.error("champion-challenger unavailable: %s", exc)
            return self._event(slot, "contest_unavailable", sid, {"error": f"{type(exc).__name__}: {exc}"[:300]})
        if running is not None:   # one contest per slot at a time (also while the slot is briefly empty)
            return self._event(slot, "contest_in_progress", sid, {"contest": running.id,
                                                                  "champion": champ and champ.strategy_id})
        if champ is not None:
            with self.sf() as s:
                row = s.get(StrategyRow, champ.strategy_id)
                champ_state = row.state if row else None
            if champ_state != State.PAPER_TRADING.value:
                return self._event(slot, "champion_not_in_paper", sid, {"champion": champ.strategy_id,
                                                                       "state": champ_state})
            champ_cfg = self._frozen_config(champ.strategy_id)
            if champ_cfg is None:
                return self._event(slot, "champion_config_missing", sid, {"champion": champ.strategy_id})
        # deterministic promotion gate BEFORE the one-time holdout access: a blocked candidate never consumes it
        try:
            gate = self.promotion_gate
        except Exception as exc:  # noqa: BLE001 - unreadable promotion policy: block, keep finalizing the cycle
            log.error("paper promotion gate unavailable: %s", exc)
            return self._event(slot, "promotion_blocked", sid, {"failed": ["gate_unavailable"],
                                                               "error": f"{type(exc).__name__}: {exc}"[:300]})
        decision = gate.evaluate(c)
        gate.record(decision, c["metrics"].get("config_hash", ""))
        if not decision.eligible:
            return self._event(slot, "promotion_blocked", sid, {"failed": decision.failed})
        df, ds_id = load_dataset(self.settings.data_dir, spec.symbol, spec.timeframe)
        cfg_hash = c["metrics"]["config_hash"]
        hist, w = ResearchSplits(self.rcfg).history_until(
            df, "holdout", registry=self.reg, strategy_id=sid, config_hash=cfg_hash, actor=Actor.CRITIC,
            purpose="one-time confirmation of an APPROVED_FOR_PAPER challenger before paper trading",
            dataset_key=f"{spec.symbol}:{spec.timeframe}")
        strat = ComposedStrategy(spec, **c["metrics"]["params"])
        res = run_backtest(hist, strat.target_exposure(hist), CostModel(**self.rcfg["costs"]), ExecutionConstraints(),
                           self.rcfg["initial_cash"], w.start, w.end)
        m = compute_metrics(res, BARS_PER_YEAR[spec.timeframe])
        hm = {k: m[k] for k in ("sharpe", "net_return", "max_drawdown", "n_trades")}
        lineage = self.info_policy.lineage(c.get("origin"))
        hm["lineage"] = lineage
        from .provenance import DIRECT, INDIRECT, ExposureLedger
        ledger_status = ExposureLedger(self.sf, self.info_policy.version).holdout_evidence_status(sid)
        # origin OR ledger: candidates created before the ledger have no rows, and a ledger row outranks the origin
        hm["direct_llm_exposure"] = self.info_policy.direct_llm_exposure(c.get("origin")) or ledger_status != INDIRECT
        hm["holdout_evidence"] = DIRECT if ledger_status == INDIRECT and hm["direct_llm_exposure"] else ledger_status
        self.reg.record_experiment(sid, cfg_hash, ds_id, "holdout", "holdout_confirmation", hm)
        if not (m["sharpe"] >= self.cfg.holdout_min_sharpe and m["net_return"] > 0):
            self.reg.transition(sid, State.REJECTED, Actor.CRITIC, "failed one-time holdout confirmation", hm)
            return self._event(slot, "holdout_failed", sid, hm)
        note = ("passed holdout check (supplementary robustness evidence, not definitive independent evidence); "
                "paper only, prospective validation required" if not hm["direct_llm_exposure"] else
                "passed holdout check, which is NOT an unbiased test for an LLM-assisted candidate (model knowledge "
                "may cover the holdout period); paper only, prospective validation required")
        # re-check right before the transition: the kill switch, capacity or state may have changed meanwhile
        decision = gate.evaluate(c)
        gate.record(decision, c["metrics"].get("config_hash", ""))
        if not decision.eligible:
            return self._event(slot, "promotion_blocked", sid, {"failed": decision.failed, "after_holdout": True, **hm})
        claimed = False
        if champ is None:   # claim the empty slot under its lock first: two concurrent fillers never both win it
            from ..execution.locks import lock
            with self.sf.begin() as s:
                lock(s, f"champion_challenger:{slot}")
                if s.get(ChampionRow, slot) is None:
                    s.add(ChampionRow(slot=slot, strategy_id=sid, oos_sharpe=sr, since=self.clock()))
                    claimed = True
            if not claimed:
                return self._event(slot, "slot_filled_concurrently", sid, hm)
        try:
            self.reg.transition(sid, State.PAPER_TRADING, Actor.CRITIC, note,
                                {**hm, "promotion_gate": decision.as_dict()})
        except Exception:
            if claimed:      # release the claim: a strategy that is not in paper trading never holds a slot
                with self.sf.begin() as s:
                    row = s.get(ChampionRow, slot)
                    if row is not None and row.strategy_id == sid:
                        s.delete(row)
            raise
        if champ is not None:     # forward contest; the champion keeps the slot until the contest decides
            try:
                contest = self.champion_challenger.open(
                    slot, {"strategy_id": champ.strategy_id, "oos_sharpe": champ.oos_sharpe, **champ_cfg},
                    {"strategy_id": sid, "spec": c["spec"], "params": c["metrics"]["params"],
                     "config_hash": c["metrics"].get("config_hash", ""), "oos_sharpe": sr})
            except Exception as exc:  # noqa: BLE001 - never leave a paper challenger outside a contest
                err = f"{type(exc).__name__}: {exc}"[:300]
                self.reg.transition(sid, State.RETIRED, Actor.AUDITOR, f"contest could not be opened: {err}", hm)
                return self._event(slot, "contest_open_failed", sid, {"champion": champ.strategy_id, "error": err})
            return self._event(slot, "challenger_in_contest", sid, {
                "contest": contest.id, "champion": champ.strategy_id, "scheduled_end": str(contest.scheduled_end),
                **hm})
        return self._event(slot, "promoted_to_paper", sid, {"replaced": None, **hm})

    def offer_for_paper(self, c: dict) -> dict:
        """Offer an APPROVED_FOR_PAPER candidate for a paper slot through the unchanged champion-challenger path
        (promotion gate, one-time holdout confirmation, contest). Used by automatic replacement of vacated slots."""
        return self._champion_challenger(c)

    def _frozen_config(self, sid: str) -> dict | None:
        """The champion's configuration as the paper engine froze it at enrolment (read by the contest module; research
        code never reads paper state); the candidate record only when the paper engine has not enrolled it yet."""
        enrolled = self.champion_challenger.enrolled_config(sid)
        if enrolled is not None:
            return enrolled
        rows = self._candidates(strategy_id=sid)
        for c in rows:
            m = c.get("metrics") or {}
            if isinstance(m.get("params"), dict) and c.get("spec"):
                return {"spec": c["spec"], "params": m["params"], "config_hash": m.get("config_hash", "")}
        return None

    @property
    def champion_challenger(self):
        if getattr(self, "_cc", None) is None:
            from ..backtesting.costs import CostModel
            from ..portfolio.champion_challenger import ChampionChallenger
            self._cc = ChampionChallenger(self.reg, self.settings.config_dir, CostModel(**self.rcfg["costs"]),
                                          initial_cash=float(self.rcfg["initial_cash"]), clock=self.clock)
        return self._cc

    def _event(self, slot: str, event: str, sid: str, detail: dict) -> dict:
        with self.sf.begin() as s:
            s.add(ChampionEventRow(slot=slot, event=event, strategy_id=sid, detail=_clean(detail)))
        return {"slot": slot, "event": event, "strategy_id": sid, **detail}

    def _write_report(self, n: int) -> Path:
        with self.sf() as s:
            row = s.get(ResearchCycleRow, n)
            data = {c.name: getattr(row, c.name) for c in ResearchCycleRow.__table__.columns}
        path = self.settings.reports_dir / "cycles" / f"cycle_{n:04d}.json"
        path.write_text(json.dumps(data, indent=2, default=str))
        return path

    # ---- strategy_monitor -----------------------------------------------------------------------------
    def strategy_monitor(self, task: TaskRow) -> HandlerResult:
        """Re-validate loop strategies that are VALIDATED or PAPER_TRADING with current data and the CURRENT
        multiple-testing burden. Failing ones are rejected (VALIDATED) or suspended (PAPER_TRADING)."""
        out = {"checked": 0, "still_valid": 0, "rejected": 0, "suspended": 0, "reoptimised": 0, "ai_skipped": 0}
        errors = []
        for c in self._candidates(status="EVALUATED"):
            state = State(self.reg.get(c["strategy_id"]).state)
            if state not in (State.VALIDATED, State.PAPER_TRADING):
                continue
            if c["origin"] == "ai":     # sandboxed code, never above VALIDATED: no grammar spec to re-run here
                out["ai_skipped"] += 1
                continue
            try:
                self._monitor_one(c, state, out)
            except Exception as exc:  # noqa: BLE001 - one strategy never blocks the re-validation of the others
                log.exception("strategy monitor: %s failed", c["strategy_id"])
                errors.append(f"{c['strategy_id']}: {type(exc).__name__}: {str(exc)[:200]}")
        log.info("strategy monitor: %s", out)
        if errors:      # visible as a failed task (Guardian alert); not retried, the trials are already ledgered
            raise PermanentError(f"{len(errors)} re-validation(s) failed: " + "; ".join(errors))
        return HandlerResult(out)

    def _monitor_one(self, c: dict, state: State, out: dict) -> None:
        out["checked"] += 1
        spec = StrategySpec(**c["spec"])
        r = evaluate_strategy(lambda sp=spec, **p: ComposedStrategy(sp, **p), spec.param_grid(),
                              {"strategy": c["strategy_id"], "symbol": spec.symbol, "timeframe": spec.timeframe},
                              str(self.settings.data_dir), self.rcfg, {})
        for t in r["trials"]:  # re-optimisation trials are trials too: ledger them (stricter future DSR)
            self.reg.record_experiment(c["strategy_id"], t.get("config_hash", "invalid"), r["dataset_id"],
                                       "validation" if t["kind"] == "oos_validation" else "development",
                                       t["kind"], {**t, "symbol": spec.symbol, "timeframe": spec.timeframe,
                                                   "monitor": True})
        from ..backtesting.metrics import deflated_sharpe
        all_sr = np.array(self.dev_trial_sharpes())
        var_ann = float(all_sr.var(ddof=1)) if len(all_sr) > 1 else 0.0
        o = r["oos"]
        # same rule as the original verdict (judge_and_record): the stricter of both multiple-testing contexts. This
        # configuration's validation look is ledgered above, so the validation context already contains it.
        n_val, var_val = validation_selection_context(self.reg)
        r["deflated_sharpe"] = min(
            deflated_sharpe(o["sharpe_per_period"], o["bars"], o["skew"], o["kurtosis"], n, v / BARS_PER_YEAR[spec.timeframe])
            for n, v in ((len(all_sr), var_ann), (n_val, var_val)))
        d = evaluate_gates(r, self.gates)
        ev = {"decision": d, "dsr": r["deflated_sharpe"], "n_trials": len(all_sr), "params": r["selected_params"],
              "validation_config_digest": gates_digest(self.gates)}
        self.reg.record_experiment(c["strategy_id"], r["config_hash"], r["dataset_id"], "validation",
                                   "monitor_verdict", ev)
        if d["failed_hard"]:
            if state is State.VALIDATED:
                self.reg.transition(c["strategy_id"], State.REJECTED, Actor.CRITIC,
                                    "re-validation failed: " + ", ".join(d["failed_hard"]), ev)
                out["rejected"] += 1
            else:
                self.reg.transition(c["strategy_id"], State.SUSPENDED, Actor.AUDITOR,
                                    "re-validation failed: " + ", ".join(d["failed_hard"]), ev)
                with self.sf.begin() as s:
                    ch = s.scalar(select(ChampionRow).where(ChampionRow.strategy_id == c["strategy_id"]))
                    if ch is not None:
                        s.delete(ch)
                self._event(spec.symbol, "champion_suspended", c["strategy_id"], {"failed": d["failed_hard"]})
                out["suspended"] += 1
        else:
            out["still_valid"] += 1
            if r["selected_params"] != c["metrics"]["params"]:
                self.reg.add_version(c["strategy_id"], ComposedStrategy.code_hash(), r["config_hash"],
                                     r["selected_params"])
                out["reoptimised"] += 1

    # ---- literature_scan ------------------------------------------------------------------------------
    def literature_scan(self, task: TaskRow) -> HandlerResult:
        """Search public literature for ideas addressing the dominant failure causes. Material is stored as
        UNTRUSTED data; only the LLM Alpha Discovery agent reads it, and only schema-validated, scope-checked
        grammar specs can come back as candidates."""
        n = int(task.payload["cycle"])
        if self.fetcher is None:
            return HandlerResult({"cycle": n, "status": "no_fetcher"})
        with self.sf() as s:
            analysis = (s.get(ResearchCycleRow, n).analysis or {}) if s.get(ResearchCycleRow, n) else {}
        topics = [GATE_QUERIES[g] for g, _ in analysis.get("dominant_causes", []) if g in GATE_QUERIES]
        topics = (topics or ["cryptocurrency technical trading rules"])[: int(self.cfg.literature.get("max_queries", 2))]
        new, errors = [], []
        for q in topics:
            try:
                items = self.fetcher(q, int(self.cfg.literature.get("max_results", 5)))
            except Exception as exc:  # noqa: BLE001 - a source outage must never stop the loop
                errors.append(f"{q}: {type(exc).__name__}: {str(exc)[:200]}")
                continue
            admitted, excluded = self.info_policy.screen_literature(items)   # sealed holdout: no later literature
            with self.sf.begin() as s:
                for it in admitted + excluded:
                    if s.get(ResearchMaterialRow, it["url"]) is None:
                        s.add(ResearchMaterialRow(url=it["url"], source=it["source"], query=q, title=it["title"],
                                                  summary=it["summary"], published_at=it.get("published_at"),
                                                  cycle=n, status="EXCLUDED_HORIZON" if "excluded_reason" in it
                                                  else "NEW"))
                        if "excluded_reason" not in it:
                            new.append(it)
        llm_on = bool(self.llm is not None and self.llm.enabled)
        if new and llm_on:
            material = [{"source": it["url"], "published_at": it.get("published_at"),
                         "retrieved_at": self.clock(), "text": f"{it['title']}\n\n{it['summary']}"} for it in new[:5]]
            self.store.enqueue("alpha_discovery", {"material": _clean(material), "cycle": n},
                               f"cycle:{n}:alpha", parent=task, max_attempts=2)
        with self.sf.begin() as s:
            for it in new:
                s.get(ResearchMaterialRow, it["url"]).status = "SENT_TO_LLM" if llm_on else "AWAITING_LLM"
        log.info("literature scan cycle %d: %d queries, %d new items, %d errors, llm=%s", n, len(topics), len(new),
                 len(errors), "on" if llm_on else "off")
        return HandlerResult({"cycle": n, "queries": len(topics), "new_items": len(new),
                              "errors": "; ".join(errors)[:1000], "llm_discovery": "enqueued" if new and llm_on
                              else "disabled" if not llm_on else "nothing new"})
