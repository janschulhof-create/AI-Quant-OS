"""Wiring of runtime services: registry, task store, LLM gateway, tool gateway and task handlers."""
from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

from ..config import Settings, load_yaml
from ..orchestration.orchestrator import HandlerResult, Orchestrator, PermanentError
from ..orchestration.scheduler import Schedule, Scheduler
from ..orchestration.task_store import TaskRow, TaskStore
from ..registry.db import DuplicateHypothesis, Registry, hypothesis_fingerprint, make_session_factory
from .alpha_discovery import AGENT as ALPHA
from .alpha_discovery import AlphaDiscoveryAgent, Hypothesis
from .llm import AnthropicProvider, BudgetExceeded, LLMDisabled, LLMGateway, LLMPolicy, LLMUnavailable, Provider
from .tool_gateway import Tool, ToolGateway
from .untrusted import UntrustedContent


def load_permissions(config_dir: Path) -> dict[str, list[str]]:
    cfg = load_yaml(config_dir / "agents" / "runtime_agents.yaml")
    return {name: list(spec.get("tools", [])) for name, spec in cfg["agents"].items()}


def build_tool_gateway(config_dir: Path, sf, registry: Registry) -> ToolGateway:
    gw = ToolGateway(load_permissions(config_dir), sf)

    def queue_specs(h: Hypothesis) -> list[str]:
        """Compile a grammar proposal into candidates for the next research cycle (one per symbol x timeframe)."""
        from ..research.loop import queue_candidate
        from ..research.spec import StrategySpec
        queued = []
        if h.grammar is None:
            return queued
        for sym in h.symbols:
            for tf in h.timeframes:
                try:
                    spec = StrategySpec(**h.grammar.model_dump(), symbol=sym, timeframe=tf)
                except ValueError:
                    continue
                if queue_candidate(sf, spec, "llm", f"{h.title} | source: {h.source_citation}"):
                    queued.append(spec.strategy_id())
        return queued

    def submit(h: Hypothesis) -> dict:
        queued = queue_specs(h)
        rule = f"{h.entry_rule} || {h.exit_rule} || {sorted(h.symbols)} || {sorted(h.timeframes)}"
        sid = "hyp:" + hypothesis_fingerprint(h.family.value, rule)[:16]
        try:
            registry.get(sid)
            return {"strategy_id": sid, "status": "DUPLICATE", "reason": "identical hypothesis already registered",
                    "queued_candidates": queued}
        except KeyError:
            pass
        try:
            registry.register_strategy(sid, h.family.value, rule, h.source_citation, h.economic_rationale,
                                       h.known_weaknesses)
            return {"strategy_id": sid, "status": "DISCOVERED", "queued_candidates": queued}
        except DuplicateHypothesis as exc:
            return {"strategy_id": sid, "status": "DUPLICATE", "reason": str(exc), "queued_candidates": queued}

    gw.register(Tool("hypothesis.submit", Hypothesis, submit))
    return gw


def kill_switch_on(env=None) -> bool:
    """AIQ_LLM_ENABLED is an emergency OFF switch: unset or `true` = allowed, `false`/`0`/`no`/`off` = off."""
    env = os.environ if env is None else env
    return env.get("AIQ_LLM_ENABLED", "true").strip().lower() not in ("false", "0", "no", "off")


def build_llm_gateway(config_dir: Path, sf, provider: Provider | None = None, env=None) -> LLMGateway:
    """AI agents activate automatically when: llm.yaml `enabled: true` AND the kill switch is not off AND an
    Anthropic credential exists (env var, *_FILE secret, or gitignored .env). Otherwise they stay paused and the
    deterministic engine runs alone."""
    from .credentials import anthropic_credential
    policy = LLMPolicy(**load_yaml(config_dir / "agents" / "llm.yaml"))
    cred = anthropic_credential(env)
    if provider is not None:  # injected (tests / simulations): credential not required
        return LLMGateway(policy, provider, sf, runtime_enabled=kill_switch_on(env), credential_source="injected")
    runtime_enabled = kill_switch_on(env) and cred.present
    if policy.enabled and runtime_enabled:
        provider = AnthropicProvider(policy.request_timeout_seconds, credential=cred)
    else:
        provider = _NoProvider()
    src = f"{cred.source} (fingerprint {cred.fingerprint})" if cred.present else "missing"
    g = LLMGateway(policy, provider, sf, runtime_enabled=runtime_enabled, credential_source=src)
    if env is None and not cred.present and kill_switch_on():
        def reload():
            from ..config import REPO_ROOT
            from .credentials import load_dotenv
            load_dotenv(REPO_ROOT / ".env")
            c = anthropic_credential()
            if not c.present:
                return None
            return (AnthropicProvider(policy.request_timeout_seconds, credential=c),
                    f"{c.source} (fingerprint {c.fingerprint})")
        g.reload = reload
    return g


class _NoProvider:
    def complete(self, **_):
        raise LLMDisabled("no provider configured")


def build_handlers(settings: Settings, registry: Registry, llm: LLMGateway, tools: ToolGateway) -> dict:
    rcfg = load_yaml(settings.config_dir / "research.yaml")

    def data_refresh(task: TaskRow) -> HandlerResult:
        from ..market_data.store import build_dataset
        out = {}
        for sym in task.payload.get("symbols", rcfg["universe"]["symbols"]):
            for tf in task.payload.get("timeframes", rcfg["universe"]["timeframes"]):
                m = build_dataset(settings.data_dir, sym, tf)
                out[f"{sym}:{tf}"] = m["dataset_id"]
        return HandlerResult(out)

    def research_run(task: TaskRow) -> HandlerResult:
        from ..research.loop import search_pause
        if why := search_pause(settings.config_dir):
            return HandlerResult({"action": "noop", "reason": f"search paused: {why}"})
        from ..orchestration.research_pipeline import run_research
        res = run_research(settings.data_dir, settings.config_dir, settings.database_url, settings.reports_dir,
                           workers=int(task.payload.get("workers", 2)))
        return HandlerResult({k: res[k] for k in ("system_output", "jobs", "n_dev_trials", "ledger_verified",
                                                  "report_path")})

    def system_health(task: TaskRow) -> HandlerResult:
        """§6.14 System Guardian: deterministic checks, append-only record, alerts on change, bounded recovery."""
        from ..monitoring.guardian import SystemGuardian
        rep = SystemGuardian(registry.sf, settings.config_dir, settings.data_dir, settings.reports_dir).run(
            "scheduler")
        return HandlerResult({"overall": rep["overall"], "run_id": rep["run_id"], "alerts": rep["alerts"],
                              "checks": {k: v["status"] for k, v in rep["checks"].items()},
                              "actions": [a.get("action", "") + ": " + str(a.get("result", "")) for a in rep["actions"]]})

    def alpha_discovery(task: TaskRow) -> HandlerResult:
        from urllib.parse import urlparse

        from ..research.information_policy import InformationPolicy
        raw = task.payload.get("material", [])
        # Re-screen at execution time (data contamination policy): tasks queued before the policy, or retried,
        # must not carry post-holdout, undated or repository material to the LLM.
        admitted, excluded = InformationPolicy.load(settings.config_dir).screen_literature(
            [{**m, "provider": urlparse(str(m.get("source", ""))).hostname or ""} for m in raw])
        material = [UntrustedContent(**{k: v for k, v in m.items() if k != "provider"}) for m in admitted]
        if not material:
            raise PermanentError(f"alpha_discovery needs research material ({len(excluded)} item(s) excluded "
                                 "by the information policy)")
        agent = AlphaDiscoveryAgent(llm, tools, set(rcfg["universe"]["symbols"]), set(rcfg["universe"]["timeframes"]))
        try:
            return HandlerResult(agent.run(material))
        except (LLMDisabled, BudgetExceeded) as exc:
            raise PermanentError(str(exc)) from exc  # do not retry until config/budget changes
        except LLMUnavailable:
            raise  # transient: retried with backoff, bounded by max_attempts

    return {"data_refresh": data_refresh, "research_run": research_run, "system_health": system_health,
            ALPHA: alpha_discovery}


def build_search(config_dir: Path, sf):
    """Multi-source literature search over the providers whose connector config is `status: active`."""
    from ..research.sources import MultiSourceSearch
    cfg = load_yaml(config_dir / "research_loop.yaml").get("ai_engine", {})
    order = cfg.get("providers", ["openalex", "crossref", "arxiv", "semantic_scholar", "github"])
    active = []
    for p in order:
        f = config_dir / "connectors" / f"{p}.yaml"
        if f.exists() and load_yaml(f).get("status") == "active":
            active.append(p)
    return MultiSourceSearch(sf, active) if active else None


def search_fetcher(search):
    """Adapter for the deterministic loop's literature scan: fetcher(query, k) -> items with `source`."""
    if search is None:
        return None

    def fetch(q: str, k: int) -> list[dict]:
        items, errors = search.search(q, n=k)
        if not items and errors:
            raise RuntimeError("; ".join(errors)[:500])
        return [{**it, "source": it["provider"]} for it in items]
    return fetch


def build_runtime(settings: Settings | None = None, provider: Provider | None = None,
                  worker_id: str = "orchestrator-1", concurrency: int = 2, lease_seconds: int = 300,
                  fetcher=None, search=None, agents=None):
    settings = settings or Settings()
    from ..execution import paper_runtime  # noqa: F401  (registers paper/execution tables before create_all)
    from ..monitoring import guardian, paper_auditor  # noqa: F401
    sf = make_session_factory(settings.database_url)
    registry = Registry(sf)
    store = TaskStore(sf)
    llm = build_llm_gateway(settings.config_dir, sf, provider)
    tools = build_tool_gateway(settings.config_dir, sf, registry)
    handlers = build_handlers(settings, registry, llm, tools)
    from ..research.ai_engine import AIResearchEngine
    from ..research.loop import ResearchLoop
    search = build_search(settings.config_dir, sf) if search is None else search
    loop = ResearchLoop(settings, registry, store, llm=llm,
                        fetcher=fetcher if fetcher is not None else search_fetcher(search))
    handlers.update(loop.handlers())
    ai = AIResearchEngine(settings, registry, store, llm, tools, search=search, agents=agents)
    handlers.update(ai.handlers())

    def connector_health(task: TaskRow) -> HandlerResult:
        if search is None:
            return HandlerResult({"status": "no active connectors"})
        return HandlerResult({p: str(v) for p, v in search.health_check().items()})
    handlers["connector_health"] = connector_health

    def ml_drift_check(task: TaskRow) -> HandlerResult:
        from ..machine_learning.cli_ml import drift_check_all
        return HandlerResult({"models": drift_check_all(settings, auto_rollback=True)})
    handlers["ml_drift_check"] = ml_drift_check
    paper: dict = {}

    def _paper() -> dict:
        if not paper:   # built lazily: the paper stack needs config/paper.yaml and never runs in live mode
            paper.update(paper_runtime.build_paper(settings, sf, registry))
        return paper

    def paper_step(task: TaskRow) -> HandlerResult:
        rep = _paper()["engine"].step()
        return HandlerResult({"simulated": True, "kill_switch": rep["kill_switch"],
                              "decisions": {k: v.get("action") for k, v in rep["decisions"].items()},
                              "no_trade": rep["no_trade"], "reconciled": rep.get("reconciliation", {}).get("ok"),
                              "equity": rep.get("snapshot", {}).get("equity")})

    def paper_reconcile(task: TaskRow) -> HandlerResult:
        p = _paper()
        now = datetime.now(UTC)
        p["service"].sync(now)
        r = p["service"].reconcile(now, p["cfg"]["quote_asset"])
        return HandlerResult({"ok": r.get("ok"), "diffs": r.get("diffs", [])})

    def paper_audit(task: TaskRow) -> HandlerResult:
        rep = _paper()["auditor"].audit()
        return HandlerResult({"simulated": True, "account": rep.get("account"),
                              "strategies": {k: {"action": v["action"],
                                                 "forward": v["forward_validation"].get("status")}
                                             for k, v in rep["strategies"].items()}})
    handlers.update(paper_step=paper_step, paper_reconcile=paper_reconcile, paper_audit=paper_audit)

    def champion_challenger(task: TaskRow) -> HandlerResult:
        """§26 forward contests: decided once, at their scheduled date, on bars from the paper data feed."""
        p = _paper()
        cc = loop.champion_challenger
        cc.bars = lambda symbol, tf, now, lookback: p["engine"].feed.closed_bars(symbol, tf, now, lookback)
        cc.costs = p["auditor"].costs
        cc.kill_switch_mode = loop.promotion_gate.kill_switch_mode
        return HandlerResult(cc.evaluate_due())
    handlers["champion_challenger"] = champion_challenger

    def strategy_replacement(task: TaskRow) -> HandlerResult:
        """§26 automatic replacement: retire stale suspensions, fill vacated paper slots via the promotion path."""
        from ..portfolio.replacement import SlotSteward
        return HandlerResult(SlotSteward(loop, settings.config_dir).run())
    handlers["strategy_replacement"] = strategy_replacement

    def market_holding(task: TaskRow) -> HandlerResult:
        """Paper calculation that holds the market; outside strategies, orders and the risk engine."""
        from ..portfolio.holding import run_scheduled
        return HandlerResult(run_scheduled(settings, sf))
    handlers["market_holding"] = market_holding

    def periodic_reports(task: TaskRow) -> HandlerResult:
        from ..monitoring.reports import builder_for, generate_due
        written = generate_due(builder_for(settings, sf.kw["bind"]), settings.reports_dir / "periodic")
        if written:
            from ..notifications import Notifier
            with Notifier(sf, settings.config_dir, adapter=None) as n:   # queue only; delivery by notify_dispatch
                for w in written:
                    name = Path(str(w)).name
                    n.enqueue(f"report:{name}", "info", "reports", f"Report ready: {name}",
                              "Open it on the dashboard (Reports) or in reports/periodic on the server.")
        return HandlerResult({"written": written})
    handlers["periodic_reports"] = periodic_reports

    def notify_dispatch(task: TaskRow) -> HandlerResult:
        from ..notifications import Notifier
        with Notifier(sf, settings.config_dir) as n:
            queued = n.collect()
            return HandlerResult({"queued": queued, **n.dispatch()})
    handlers["notify_dispatch"] = notify_dispatch
    # §6.8 Market Intelligence: observed items (provenance), deterministic conditions, AI interpretation
    from ..intelligence.analyst import MarketIntelligenceAgent
    from ..intelligence.collector import IntelCollector
    from ..intelligence.conditions import MarketConditions
    conditions = MarketConditions(sf, settings.data_dir)

    def intel_collect(task: TaskRow) -> HandlerResult:
        rep = IntelCollector(sf, settings.config_dir, conditions=conditions.latest_regimes).collect()
        return HandlerResult({"new": rep["new"], "duplicates": rep["duplicates"],
                              "near_duplicates": rep["near_duplicates"], "sources": rep["sources"]})

    def intel_conditions(task: TaskRow) -> HandlerResult:
        return HandlerResult({"conditions": conditions.compute()})

    def intel_analyze(task: TaskRow) -> HandlerResult:
        return HandlerResult(MarketIntelligenceAgent(sf, llm).run())
    handlers.update(intel_collect=intel_collect, intel_conditions=intel_conditions, intel_analyze=intel_analyze)
    schedules = [Schedule(**s) for s in load_yaml(settings.config_dir / "schedules" / "default.yaml")["schedules"]]
    return {"orchestrator": Orchestrator(store, handlers, worker_id, concurrency, lease_seconds),
            "scheduler": Scheduler(store, schedules), "store": store, "registry": registry, "llm": llm,
            "tools": tools, "loop": loop, "ai": ai, "search": search, "paper": _paper}
