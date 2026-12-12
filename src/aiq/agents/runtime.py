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


def build_llm_gateway(config_dir: Path, sf, provider: Provider | None = None) -> LLMGateway:
    policy = LLMPolicy(**load_yaml(config_dir / "agents" / "llm.yaml"))
    runtime_enabled = os.environ.get("AIQ_LLM_ENABLED", "false").lower() == "true"
    if provider is None:
        provider = AnthropicProvider(policy.request_timeout_seconds) if (policy.enabled and runtime_enabled) else _NoProvider()
    return LLMGateway(policy, provider, sf, runtime_enabled=runtime_enabled)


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
        from ..orchestration.research_pipeline import run_research
        res = run_research(settings.data_dir, settings.config_dir, settings.database_url, settings.reports_dir,
                           workers=int(task.payload.get("workers", 2)))
        return HandlerResult({k: res[k] for k in ("system_output", "jobs", "n_dev_trials", "ledger_verified",
                                                  "report_path")})

    def system_health(task: TaskRow) -> HandlerResult:
        from ..market_data.store import load_dataset
        stale = {}
        now = datetime.now(UTC)
        for sym in rcfg["universe"]["symbols"]:
            try:
                df, _ = load_dataset(settings.data_dir, sym, "1d")
                stale[sym] = (now - df.index.max().to_pydatetime()).days
            except Exception as exc:  # noqa: BLE001
                stale[sym] = f"error: {exc}"
        return HandlerResult({"data_age_days": stale, "ledger_ok": registry.verify_ledger()[0],
                              "llm": llm.usage_summary()})

    def alpha_discovery(task: TaskRow) -> HandlerResult:
        material = [UntrustedContent(**m) for m in task.payload.get("material", [])]
        if not material:
            raise PermanentError("alpha_discovery needs research material")
        agent = AlphaDiscoveryAgent(llm, tools, set(rcfg["universe"]["symbols"]), set(rcfg["universe"]["timeframes"]))
        try:
            return HandlerResult(agent.run(material))
        except (LLMDisabled, BudgetExceeded) as exc:
            raise PermanentError(str(exc)) from exc  # do not retry until config/budget changes
        except LLMUnavailable:
            raise  # transient: retried with backoff, bounded by max_attempts

    return {"data_refresh": data_refresh, "research_run": research_run, "system_health": system_health,
            ALPHA: alpha_discovery}


def _arxiv_fetcher(config_dir: Path):
    cfg = load_yaml(config_dir / "connectors" / "arxiv_api.yaml")
    if cfg.get("status") != "active":
        return None
    from ..research.sources import fetch_arxiv
    return fetch_arxiv


def build_runtime(settings: Settings | None = None, provider: Provider | None = None,
                  worker_id: str = "orchestrator-1", concurrency: int = 2, lease_seconds: int = 300,
                  fetcher=None):
    settings = settings or Settings()
    sf = make_session_factory(settings.database_url)
    registry = Registry(sf)
    store = TaskStore(sf)
    llm = build_llm_gateway(settings.config_dir, sf, provider)
    tools = build_tool_gateway(settings.config_dir, sf, registry)
    handlers = build_handlers(settings, registry, llm, tools)
    from ..research.loop import ResearchLoop
    loop = ResearchLoop(settings, registry, store, llm=llm,
                        fetcher=fetcher if fetcher is not None else _arxiv_fetcher(settings.config_dir))
    handlers.update(loop.handlers())
    schedules = [Schedule(**s) for s in load_yaml(settings.config_dir / "schedules" / "default.yaml")["schedules"]]
    return {"orchestrator": Orchestrator(store, handlers, worker_id, concurrency, lease_seconds),
            "scheduler": Scheduler(store, schedules), "store": store, "registry": registry, "llm": llm,
            "tools": tools, "loop": loop}
