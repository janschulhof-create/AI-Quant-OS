"""Read models for the dashboard modules (spec §17). Every value comes from the platform database or configuration:
nothing is synthesised. Empty tables produce empty lists and explicit "no data" states, never placeholders.

Paper trading is SIMULATED (simulated venue, real market data) and is labelled as such in every payload; the live
environment does not exist (`live_venue_available: false`) and is reported as disabled.
"""
from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import yaml
from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session, sessionmaker

from ..config import Settings, load_yaml


def _jsonable(v):
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=UTC)).isoformat()
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, (np.floating, np.integer)):
        return _jsonable(v.item())
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def row_dict(r, exclude: tuple[str, ...] = ()) -> dict:
    return {c.name: _jsonable(getattr(r, c.key if hasattr(c, "key") else c.name))
            for c in r.__table__.columns if c.name not in exclude}


def _rows(s: Session, model, order=None, limit: int | None = None, where=(), exclude=()) -> list[dict]:
    q = select(model)
    for w in where:
        q = q.where(w)
    if order is not None:
        q = q.order_by(order)
    if limit:
        q = q.limit(limit)
    return [row_dict(r, exclude) for r in s.scalars(q)]


def _aware(ts: datetime | None) -> datetime | None:
    if ts is None:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


class DashboardData:
    def __init__(self, settings: Settings, sf: sessionmaker[Session], clock=lambda: datetime.now(UTC)):
        self.settings, self.sf, self.clock = settings, sf, clock
        from ..schema import load_all_models
        load_all_models()
        self.paper_cfg = load_yaml(settings.config_dir / "paper.yaml")
        self.account = self.paper_cfg["account"]

    # ---- shared --------------------------------------------------------------------------------------------------
    def risk_limits(self) -> dict:
        from ..execution.paper_runtime import load_risk_limits
        return load_risk_limits(self.settings.config_dir).model_dump()

    def autonomy(self) -> dict:
        cfg = load_yaml(self.settings.config_dir / "autonomy.yaml")
        return {"full_autonomy_mode": cfg.get("full_autonomy_mode"), "live_venue_available":
                cfg.get("live_venue_available"), "mandate_max_capital_usd": (cfg.get("mandate") or {}).get(
                    "max_capital_usd")}

    def kill_switch(self, s: Session) -> dict:
        from ..risk.persistence import KillSwitchEventRow
        scope = f"paper:{self.account}"
        events = _rows(s, KillSwitchEventRow, KillSwitchEventRow.id.desc(), 20, (KillSwitchEventRow.scope == scope,))
        return {"scope": scope, "mode": events[0]["mode"] if events else "NORMAL", "events": events}

    def prices(self, s: Session) -> dict[str, dict]:
        from ..execution.paper_venue import VenueCursorRow
        return {r.symbol: {"price": r.last_close, "bar_ts": _jsonable(r.last_bar_ts)}
                for r in s.scalars(select(VenueCursorRow).where(VenueCursorRow.account == self.account))}

    def _book(self, s: Session) -> dict:
        from ..portfolio.tracker import PortfolioTracker
        tr = PortfolioTracker(self.sf, self.account, float(self.paper_cfg["initial_cash"]))
        return tr.book(session=s)

    def portfolio_state(self, s: Session) -> dict:
        from ..portfolio.tracker import PortfolioSnapshotRow
        b = self._book(s)
        px = self.prices(s)
        missing = [sym for sym in b["positions"] if sym not in px]
        mv = {sym: q * px[sym]["price"] for sym, q in b["positions"].items() if sym in px}
        equity = b["cash"] + sum(mv.values()) if not missing else None
        unreal = (sum(mv[sym] - q * b["avg_cost"].get(sym, 0.0) for sym, q in b["positions"].items() if sym in mv)
                  if not missing else None)
        snaps = [(r.ts, r.equity) for r in s.scalars(select(PortfolioSnapshotRow).where(
            PortfolioSnapshotRow.account == self.account).order_by(PortfolioSnapshotRow.ts))]
        peak = max([e for _, e in snaps] + [float(self.paper_cfg["initial_cash"])] + ([equity] if equity else []))
        dd = (equity / peak - 1.0) if equity else None
        return {"account": self.account, "environment": "paper (simulated venue, real market data)",
                "initial_cash": float(self.paper_cfg["initial_cash"]), "cash": b["cash"], "equity": equity,
                "positions": b["positions"], "avg_cost": b["avg_cost"], "market_value": mv,
                "realized_pnl": b["realized_pnl"], "unrealized_pnl": unreal, "fees": b["fees"],
                "gross_exposure": (sum(mv.values()) / equity) if equity else None, "drawdown": dd,
                "prices": px, "missing_prices": missing, "strategy_positions": b["strategy_positions"],
                "equity_curve": [[_jsonable(t), e] for t, e in snaps[-2000:]]}

    def alerts(self, s: Session, limit: int = 50) -> list[dict]:
        from ..execution.service import ExecEventRow
        from ..orchestration.task_store import TaskRow
        since = self.clock() - timedelta(days=7)
        ev = _rows(s, ExecEventRow, ExecEventRow.id.desc(), limit,
                   (ExecEventRow.severity.in_(["warning", "incident", "critical", "error"]), ExecEventRow.ts >= since))
        failed = [{"ts": t["updated_at"], "kind": "task_failed", "severity": "error",
                   "detail": {"task": t["kind"], "error": (t["error"] or "")[:300]}}
                  for t in _rows(s, TaskRow, TaskRow.updated_at.desc(), 20,
                                 (TaskRow.status == "DEAD", TaskRow.updated_at >= since),
                                 exclude=("payload", "result"))]
        out = [{"ts": e["ts"], "kind": e["kind"], "severity": e["severity"], "detail": e["detail"]} for e in ev]
        from ..monitoring.guardian import OK, UNKNOWN, GuardianRunRow  # §6.14: current non-OK Guardian checks
        g = s.scalars(select(GuardianRunRow).order_by(GuardianRunRow.id.desc()).limit(1)).first() \
            if inspect(s.get_bind()).has_table("guardian_runs") else None
        if g is not None and _aware(g.ts) >= since:
            out += [{"ts": _jsonable(g.ts), "kind": f"guardian:{name}",
                     "severity": "critical" if c["status"] == "CRITICAL" else "warning",
                     "detail": {"summary": str(c.get("summary", ""))[:300], "run": g.id}}
                    for name, c in (g.checks or {}).items() if c.get("status") not in (OK, UNKNOWN)]
        return sorted(out + failed, key=lambda x: x["ts"] or "", reverse=True)[:limit]

    def llm_status(self, s: Session) -> dict:
        from ..agents.llm import LLMRuntimeEventRow, UsageRow
        cfg = load_yaml(self.settings.config_dir / "agents" / "llm.yaml")
        now = self.clock()
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)

        def spent(since):
            return float(s.scalar(select(func.coalesce(func.sum(UsageRow.cost_usd), 0.0)).where(
                UsageRow.ts >= since)) or 0.0)
        last = s.scalar(select(LLMRuntimeEventRow).order_by(LLMRuntimeEventRow.id.desc()).limit(1))
        return {"state": last.status if last else "UNKNOWN", "reason": last.reason if last else "",
                "spent_today_usd": round(spent(day), 6), "spent_month_usd": round(spent(day.replace(day=1)), 6),
                "daily_cap_usd": cfg["budgets"]["daily_usd"], "monthly_cap_usd": cfg["budgets"]["monthly_usd"]}

    # ---- modules -------------------------------------------------------------------------------------------------
    def command_center(self) -> dict:
        from ..orchestration.task_store import TaskRow
        from ..registry.db import StrategyRow
        with self.sf() as s:
            p = self.portfolio_state(s)
            ks = self.kill_switch(s)
            tasks = dict(s.execute(select(TaskRow.status, func.count()).group_by(TaskRow.status)).all())
            states = dict(s.execute(select(StrategyRow.state, func.count()).group_by(StrategyRow.state)).all())
            alerts = self.alerts(s, 20)
            llm = self.llm_status(s)
            strat_perf = self._strategy_contribution(s, p)
        return {"generated_at": _jsonable(self.clock()), "live_trading": "disabled", "autonomy": self.autonomy(),
                "paper": {k: p[k] for k in ("environment", "equity", "cash", "realized_pnl", "unrealized_pnl",
                                            "gross_exposure", "drawdown", "fees", "equity_curve", "missing_prices")},
                "strategy_performance": strat_perf, "kill_switch": ks["mode"], "tasks": tasks,
                "strategy_states": states, "ai": llm, "alerts": alerts,
                "system_output": "NO TRADE" if not p["positions"] and not states.get("PAPER_TRADING") else "trading"}

    def _strategy_contribution(self, s: Session, p: dict) -> list[dict]:
        from ..portfolio.tracker import ExecFillRow as FillRow
        rows = s.execute(select(FillRow.strategy_id, FillRow.side, func.sum(FillRow.qty * FillRow.price),
                                func.sum(FillRow.fee), func.count()).where(FillRow.account == self.account)
                         .group_by(FillRow.strategy_id, FillRow.side)).all()
        agg: dict[str, dict] = {}
        for sid, side, notional, fee, n in rows:
            a = agg.setdefault(sid, {"strategy_id": sid, "cash_flow": 0.0, "fees": 0.0, "fills": 0})
            a["cash_flow"] += (-1 if side == "buy" else 1) * float(notional or 0) - float(fee or 0)
            a["fees"] += float(fee or 0)
            a["fills"] += int(n)
        px = {k: v["price"] for k, v in p["prices"].items()}
        for sid, a in agg.items():
            pos = p["strategy_positions"].get(sid, {})
            a["position_value"] = sum(q * px.get(sym, float("nan")) for sym, q in pos.items())
            a["pnl"] = a["cash_flow"] + a["position_value"]
        return [_jsonable(a) for a in agg.values()]

    def agents(self) -> dict:
        from ..agents.llm import UsageRow
        from ..orchestration.orchestrator import AgentStateRow
        from ..orchestration.task_store import TaskRow
        rt = yaml.safe_load((self.settings.config_dir / "agents" / "runtime_agents.yaml").read_text())
        llm_cfg = load_yaml(self.settings.config_dir / "agents" / "llm.yaml")
        now = self.clock()
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        with self.sf() as s:
            state = _rows(s, AgentStateRow, AgentStateRow.agent)
            queue = [{"kind": k, "status": st, "count": n} for k, st, n in s.execute(
                select(TaskRow.kind, TaskRow.status, func.count()).where(
                    TaskRow.status.in_(["PENDING", "RUNNING", "DEFERRED"])).group_by(TaskRow.kind, TaskRow.status))]
            usage = []
            for label, since in (("today", day), ("month", day.replace(day=1)), ("all_time", None)):
                q = select(UsageRow.agent, UsageRow.model, func.count(), func.sum(UsageRow.input_tokens),
                           func.sum(UsageRow.output_tokens), func.sum(UsageRow.cost_usd), func.avg(UsageRow.latency_ms))
                if since is not None:
                    q = q.where(UsageRow.ts >= since)
                for a, m, n, i, o, c, lat in s.execute(q.group_by(UsageRow.agent, UsageRow.model)):
                    usage.append({"period": label, "agent": a, "model": m, "calls": int(n), "input_tokens": int(i or 0),
                                  "output_tokens": int(o or 0), "cost_usd": round(float(c or 0), 6),
                                  "avg_latency_ms": int(lat or 0)})
            errors = _rows(s, UsageRow, UsageRow.id.desc(), 20, (UsageRow.status != "ok",),
                           exclude=("request_id", "request_hash"))
            recent = _rows(s, TaskRow, TaskRow.updated_at.desc(), 40, exclude=("payload", "result", "lease_token"))
            llm = self.llm_status(s)
        return {"definitions": rt.get("agents", {}), "llm_agents": llm_cfg.get("agents", {}),
                "token_budgets": llm_cfg["budgets"].get("per_agent_daily_tokens", {}), "state": state,
                "queue": queue, "usage": usage, "errors": errors, "recent_tasks": recent, "ai": llm}

    def strategies(self) -> dict:
        from ..registry.db import StrategyRow, TransitionRow
        from ..research.ai_engine import AIStrategyRow
        from ..research.loop import CandidateRow, ChampionRow
        with self.sf() as s:
            strategies = _rows(s, StrategyRow, StrategyRow.created_at.desc(), 500)
            transitions = _rows(s, TransitionRow, TransitionRow.id.desc(), 200)
            candidates = _rows(s, CandidateRow, CandidateRow.updated_at.desc(), 500, exclude=("signature",))
            ai = _rows(s, AIStrategyRow, AIStrategyRow.updated_at.desc(), 200,
                       exclude=("code", "attempts", "isolation", "optimization", "hypothesis"))
            champions = _rows(s, ChampionRow, ChampionRow.slot)
        by_state: dict[str, int] = {}
        for x in strategies:
            by_state[x["state"]] = by_state.get(x["state"], 0) + 1
        return {"by_state": by_state, "strategies": strategies, "transitions": transitions,
                "candidates": candidates, "ai_strategies": ai, "champions": champions}

    def strategy_detail(self, strategy_id: str) -> dict | None:
        from ..registry.db import ExperimentRow, StrategyRow, StrategyVersionRow, TransitionRow
        from ..research.ai_engine import AIStrategyRow
        from ..research.loop import CandidateRow
        with self.sf() as s:
            st = s.get(StrategyRow, strategy_id)
            ai = s.get(AIStrategyRow, strategy_id)
            cands = _rows(s, CandidateRow, CandidateRow.updated_at.desc(), 50, (CandidateRow.strategy_id == strategy_id,),
                          exclude=("signature",))
            if st is None and ai is None and not cands:
                return None
            return {"strategy": row_dict(st) if st else None,
                    "ai_strategy": row_dict(ai) if ai else None,
                    "versions": _rows(s, StrategyVersionRow, StrategyVersionRow.id,
                                      where=(StrategyVersionRow.strategy_id == strategy_id,)),
                    "transitions": _rows(s, TransitionRow, TransitionRow.id,
                                         where=(TransitionRow.strategy_id == strategy_id,)),
                    "experiments": _rows(s, ExperimentRow, ExperimentRow.seq.desc(), 300,
                                         (ExperimentRow.strategy_id == strategy_id,)),
                    "candidates": cands}

    def candidate_backtest(self, fingerprint: str, split: str) -> dict | None:
        """Deterministic re-run of a grammar candidate on the development or validation split (display only; never the
        holdout, never ledgered as a new trial, never used for selection)."""
        if split not in ("development", "validation"):
            raise ValueError("only the development or validation split can be displayed")
        from ..backtesting.costs import CostModel, ExecutionConstraints
        from ..backtesting.engine import round_trips, run_backtest
        from ..backtesting.metrics import compute_metrics
        from ..market_data.models import BARS_PER_YEAR
        from ..market_data.store import load_dataset
        from ..registry.db import ExperimentRow
        from ..research.loop import CandidateRow
        from ..research.spec import ComposedStrategy, StrategySpec
        from ..validation.splits import ResearchSplits
        rcfg = load_yaml(self.settings.config_dir / "research.yaml")
        with self.sf() as s:
            c = s.get(CandidateRow, fingerprint)
            if c is None:
                return None
            if "ai_id" in (c.spec or {}):
                raise LookupError("AI-generated code strategies are only executed inside the research sandbox; "
                                  "see their ledgered experiments instead")
            spec = StrategySpec(**c.spec)
            exp = s.scalar(select(ExperimentRow).where(ExperimentRow.strategy_id == c.strategy_id,
                                                       ExperimentRow.kind == "oos_validation")
                           .order_by(ExperimentRow.seq.desc()).limit(1))
        payload = (json.loads(exp.payload) if isinstance(exp.payload, str) else exp.payload) if exp else {}
        params = dict((payload or {}).get("params") or {})
        ledger_metrics = (payload or {}).get("metrics") if split == "validation" else None
        df, ds_id = load_dataset(self.settings.data_dir, spec.symbol, spec.timeframe)
        splits = ResearchSplits(rcfg)
        hist, w = splits.history_until(df, split)
        holdout_start = splits.windows["holdout"].start
        if len(hist) and hist.index.max() >= holdout_start:      # defence in depth: never any holdout bar
            raise RuntimeError("holdout data reached the dashboard reproduction; refused")
        strat = ComposedStrategy(spec, **params)
        res = run_backtest(hist, strat.target_exposure(hist), CostModel(**rcfg["costs"]), ExecutionConstraints(),
                           rcfg["initial_cash"], w.start, w.end)
        m = compute_metrics(res, BARS_PER_YEAR[spec.timeframe])
        eq = res.equity.loc[w.start:]
        step = max(1, len(eq) // 1500)
        dd = eq / eq.cummax() - 1.0
        trades = round_trips(res.fills)
        return {"fingerprint": fingerprint, "strategy_id": c.strategy_id, "spec": c.spec, "params": params,
                "split": split, "dataset_id": ds_id, "window": [str(w.start), str(w.end)],
                "label": "deterministic re-run for display; not a new trial; holdout never shown",
                "evidence": "reproduction of an already ledgered result: not additional independent statistical "
                            "evidence, not ledgered, not used for selection",
                "metrics": _jsonable(m), "ledger_metrics": _jsonable(ledger_metrics),
                "equity": [[t.isoformat(), float(v)] for t, v in eq.iloc[::step].items()],
                "drawdown": [[t.isoformat(), float(v)] for t, v in dd.iloc[::step].items()],
                "trades": _jsonable([{"entry": str(r.entry), "exit": str(r.exit) if r.exit is not None else None,
                                      "pnl": float(r.pnl), "open": bool(r.open)} for r in trades.itertuples()][-500:])}

    def portfolio(self) -> dict:
        from ..portfolio.tracker import PortfolioSnapshotRow
        with self.sf() as s:
            p = self.portfolio_state(s)
            snaps = s.scalars(select(PortfolioSnapshotRow).where(PortfolioSnapshotRow.account == self.account)
                              .order_by(PortfolioSnapshotRow.ts)).all()
            contrib = self._strategy_contribution(s, p)
        alloc = {sym: (v / p["equity"]) for sym, v in p["market_value"].items()} if p["equity"] else {}
        corr: dict = {}
        if len(snaps) >= 3:
            frame = pd.DataFrame([{**{k: v.get("value", 0.0) + v.get("cash_flow", 0.0)
                                      for k, v in (r.by_strategy or {}).items()}} for r in snaps]).fillna(0.0)
            if frame.shape[1] >= 2:
                corr = _jsonable(frame.diff().dropna().corr().round(4).to_dict())
        limits = self.risk_limits()
        return {"environment": p["environment"], "equity": p["equity"], "cash": p["cash"],
                "holdings": [{"symbol": sym, "qty": q, "avg_cost": p["avg_cost"].get(sym),
                              "price": (p["prices"].get(sym) or {}).get("price"), "value": p["market_value"].get(sym)}
                             for sym, q in p["positions"].items()],
                "allocation": alloc, "gross_exposure": p["gross_exposure"], "strategy_contribution": contrib,
                "strategy_correlation": corr, "drawdown": p["drawdown"],
                "limits": {k: limits[k] for k in ("max_position_pct", "max_aggregate_exposure_pct",
                                                  "max_correlated_exposure_pct", "correlation_groups")}}

    def paper_trading(self) -> dict:
        from ..execution.paper_engine import PaperEnrollmentRow, PaperReinstatementRow, forward_period
        from ..execution.paper_venue import VenueBalanceRow
        from ..execution.service import ExecEventRow, ExecOrderRow
        from ..portfolio.tracker import ExecFillRow as FillRow
        with self.sf() as s:
            p = self.portfolio_state(s)
            return {"environment": "PAPER (simulated venue, real market data)", "account": self.account,
                    "enrollments": [{**row_dict(e), "period": n, "period_start": start}
                                    for e in s.scalars(select(PaperEnrollmentRow).order_by(
                                        PaperEnrollmentRow.enrolled_at.desc()))
                                    for _, start, n in [forward_period(s, e)]],
                    "reinstatements": _rows(s, PaperReinstatementRow, PaperReinstatementRow.id.desc(), 100),
                    "orders": _rows(s, ExecOrderRow, ExecOrderRow.created_at.desc(), 300,
                                    (ExecOrderRow.account == self.account,)),
                    "fills": _rows(s, FillRow, FillRow.ts.desc(), 300, (FillRow.account == self.account,)),
                    "positions": p["positions"], "cash": p["cash"],
                    "venue_balances": _rows(s, VenueBalanceRow, VenueBalanceRow.asset,
                                            where=(VenueBalanceRow.account == self.account,)),
                    "reconciliation": _rows(s, ExecEventRow, ExecEventRow.id.desc(), 50,
                                            (ExecEventRow.account == self.account,
                                             ExecEventRow.kind.in_(["reconciliation", "reconcile_mismatch",
                                                                    "incident"]))),
                    "events": _rows(s, ExecEventRow, ExecEventRow.id.desc(), 100,
                                    (ExecEventRow.account == self.account,)),
                    "kill_switch": self.kill_switch(s)["mode"]}

    def live_trading(self) -> dict:
        a = self.autonomy()
        return {"environment": "LIVE", "enabled": False, "live_venue_available": a["live_venue_available"],
                "authorized_capital_usd": a["mandate_max_capital_usd"],
                "reason": "no live venue exists; real-money trading requires explicit owner authorisation",
                "orders": [], "fills": [], "positions": {}}

    def risk(self) -> dict:
        from ..execution.service import ExecOrderRow
        limits = self.risk_limits()
        with self.sf() as s:
            p = self.portfolio_state(s)
            ks = self.kill_switch(s)
            rejected = _rows(s, ExecOrderRow, ExecOrderRow.created_at.desc(), 50,
                             (ExecOrderRow.account == self.account, ExecOrderRow.status == "REJECTED"))
            alerts = self.alerts(s, 30)
            from ..portfolio.tracker import PortfolioSnapshotRow
            day = self.clock().replace(hour=0, minute=0, second=0, microsecond=0)
            prev = s.scalar(select(PortfolioSnapshotRow).where(PortfolioSnapshotRow.account == self.account,
                                                              PortfolioSnapshotRow.ts < day)
                            .order_by(PortfolioSnapshotRow.ts.desc()).limit(1))
        eq = p["equity"]
        day_start = prev.equity if prev is not None else (eq if eq is not None else None)
        capacity = {}
        if eq:
            daily_loss = (eq / day_start - 1.0) if day_start else 0.0
            capacity = {"daily_loss_used_pct": round(-min(daily_loss, 0.0) * 100, 4),
                        "daily_loss_remaining_pct": round(limits["max_daily_loss_pct"] + min(daily_loss, 0.0) * 100, 4),
                        "drawdown_pct": round(-(p["drawdown"] or 0.0) * 100, 4),
                        "drawdown_remaining_pct": round(limits["drawdown_suspension_pct"] + (p["drawdown"] or 0) * 100, 4),
                        "exposure_pct": round((p["gross_exposure"] or 0.0) * 100, 4),
                        "exposure_remaining_pct": round(limits["max_aggregate_exposure_pct"]
                                                        - (p["gross_exposure"] or 0.0) * 100, 4)}
        warnings = [a for a in alerts if a["severity"] in ("warning", "critical", "error")]
        return {"limits": limits, "capacity": capacity, "kill_switch": ks, "violations": rejected,
                "warnings": warnings, "live_trading": "disabled", "autonomy": self.autonomy()}

    def operations(self, audit_log: list[dict], audit_ok: tuple[bool, int]) -> dict:
        from ..monitoring.health import check_health
        from ..orchestration.task_store import TaskRow
        from ..registry.db import HoldoutAccessRow, Registry, TransitionRow
        from ..research.sources import ConnectorHealthRow
        health = check_health(self.settings.database_url, orchestrator=False)
        now = self.clock()
        with self.sf() as s:
            tasks = [{"kind": k, "status": st, "count": n} for k, st, n in s.execute(
                select(TaskRow.kind, TaskRow.status, func.count()).group_by(TaskRow.kind, TaskRow.status))]
            upcoming = _rows(s, TaskRow, TaskRow.not_before, 30, (TaskRow.status == "PENDING",),
                             exclude=("payload", "result", "lease_token"))
            failures = _rows(s, TaskRow, TaskRow.updated_at.desc(), 30, (TaskRow.status == "DEAD",),
                             exclude=("payload", "result", "lease_token"))
            px = self.prices(s)
            connectors = _rows(s, ConnectorHealthRow, ConnectorHealthRow.provider)
            transitions = _rows(s, TransitionRow, TransitionRow.id.desc(), 50)
            holdout = int(s.scalar(select(func.count()).select_from(HoldoutAccessRow)) or 0)
            alerts = self.alerts(s, 50)
        limits = self.risk_limits()["max_data_age_seconds"]
        freshness = []
        for sym, v in px.items():
            ts = pd.Timestamp(v["bar_ts"]) if v["bar_ts"] else None
            freshness.append({"symbol": sym, "last_bar": v["bar_ts"],
                              "age_seconds": (now - ts.to_pydatetime()).total_seconds() if ts is not None else None})
        ledger_ok, ledger_n = Registry(self.sf).verify_ledger()
        from ..monitoring.guardian import SystemGuardian
        g = SystemGuardian(self.sf, self.settings.config_dir, self.settings.data_dir, self.settings.reports_dir,
                           clock=self.clock)
        # read-only: live liveness checks (visible even when the orchestrator is down) + the last recorded full run
        guardian = {"live": g.report(fast=True), "last_run": g.latest()}
        return {"health": health, "guardian": guardian, "tasks": tasks, "upcoming": upcoming, "failures": failures,
                "data_freshness": {"paper_venue": freshness, "max_age_seconds": limits},
                "connectors": connectors, "alerts": alerts,
                "audit": {"experiment_ledger": {"intact": ledger_ok, "records": ledger_n},
                          "api_audit": {"intact": audit_ok[0], "records": audit_ok[1]},
                          "holdout_accesses": holdout, "lifecycle_transitions": transitions, "api_events": audit_log}}
