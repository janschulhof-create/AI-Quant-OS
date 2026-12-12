"""Daily / weekly / monthly operating reports (§18).

Every figure is read from the platform's own persistent state (ledger, lifecycle, tasks, LLM usage, paper book,
kill switch, connector health). Nothing is estimated or filled in: a section whose source table does not exist yet
says so. Paper figures come from the SIMULATED venue and are labelled as such. Reports cover closed UTC periods
(yesterday, the last complete ISO week, the last complete calendar month) and are written once per period."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

PERIODS = ("daily", "weekly", "monthly")


@dataclass(frozen=True)
class Period:
    kind: str
    start: datetime
    end: datetime        # exclusive

    @property
    def label(self) -> str:
        if self.kind == "daily":
            return self.start.strftime("%Y-%m-%d")
        if self.kind == "weekly":
            y, w, _ = self.start.isocalendar()
            return f"{y}-W{w:02d}"
        return self.start.strftime("%Y-%m")


def last_closed_period(kind: str, now: datetime) -> Period:
    today = datetime.combine(now.astimezone(UTC).date(), datetime.min.time(), UTC)
    if kind == "daily":
        return Period(kind, today - timedelta(days=1), today)
    if kind == "weekly":
        this_monday = today - timedelta(days=today.weekday())
        return Period(kind, this_monday - timedelta(days=7), this_monday)
    if kind == "monthly":
        first = today.replace(day=1)
        prev = (first - timedelta(days=1)).replace(day=1)
        return Period(kind, prev, first)
    raise ValueError(f"unknown period {kind!r}")


class ReportBuilder:
    def __init__(self, engine: Engine, llm_budgets: dict | None = None, data_age_days: dict | None = None):
        self.engine = engine
        self.tables = set(inspect(engine).get_table_names())
        self.budgets = llm_budgets or {}
        self.data_age_days = data_age_days or {}

    def _q(self, sql: str, **params) -> list[dict]:
        with self.engine.connect() as c:
            return [dict(r._mapping) for r in c.execute(text(sql), params)]

    def _has(self, *names: str) -> bool:
        return all(n in self.tables for n in names)

    # ---- sections ------------------------------------------------------------------------------
    def performance(self, p: Period) -> dict:
        if not self._has("portfolio_snapshots"):
            return {"available": False, "note": "no paper book yet"}
        out: dict = {"available": True, "simulated": True, "accounts": {}}
        rows = self._q("SELECT account, ts, equity FROM portfolio_snapshots WHERE ts >= :s AND ts < :e ORDER BY ts",
                       s=p.start, e=p.end)
        by: dict[str, list] = defaultdict(list)
        for r in rows:
            by[r["account"]].append(r["equity"])
        for acc, eq in by.items():
            peak, mdd = eq[0], 0.0
            for v in eq:
                peak = max(peak, v)
                mdd = min(mdd, v / peak - 1) if peak > 0 else mdd
            out["accounts"][acc] = {"start_equity": eq[0], "end_equity": eq[-1],
                                    "return": eq[-1] / eq[0] - 1 if eq[0] else None, "max_drawdown": mdd,
                                    "snapshots": len(eq)}
        if self._has("exec_fills"):
            f = self._q("SELECT strategy_id, count(*) AS n, coalesce(sum(fee),0) AS fees, "
                        "coalesce(sum(qty*price),0) AS notional FROM exec_fills WHERE ts >= :s AND ts < :e "
                        "GROUP BY strategy_id", s=p.start, e=p.end)
            out["fills_by_strategy"] = {r["strategy_id"]: {"fills": r["n"], "fees": r["fees"],
                                                           "notional": r["notional"]} for r in f}
        return out

    def costs(self, p: Period) -> dict:
        out: dict = {}
        if self._has("llm_usage"):
            rows = self._q("SELECT agent, model, count(*) AS calls, coalesce(sum(input_tokens),0) AS input_tokens, "
                           "coalesce(sum(output_tokens),0) AS output_tokens, coalesce(sum(cost_usd),0) AS cost_usd "
                           "FROM llm_usage WHERE ts >= :s AND ts < :e AND status <> 'reserved' "
                           "GROUP BY agent, model ORDER BY cost_usd DESC", s=p.start, e=p.end)
            out["llm"] = {"total_usd": sum(r["cost_usd"] for r in rows), "by_agent": rows}
        if self._has("exec_fills"):
            out["trading_fees_simulated"] = self._q("SELECT coalesce(sum(fee),0) AS fees FROM exec_fills "
                                                    "WHERE ts >= :s AND ts < :e", s=p.start, e=p.end)[0]["fees"]
        out["infrastructure"] = "not metered by the platform (container/host costs are outside its view)"
        return out

    def risk(self, p: Period) -> dict:
        out: dict = {}
        if self._has("kill_switch_events"):
            out["kill_switch_events"] = self._q("SELECT ts, scope, mode, actor, reason FROM kill_switch_events "
                                                "WHERE ts >= :s AND ts < :e ORDER BY ts", s=p.start, e=p.end)
            last = self._q("SELECT scope, mode, ts FROM kill_switch_events ORDER BY id DESC LIMIT 1")
            out["kill_switch_last"] = last[0] if last else None
        if self._has("exec_orders"):
            rows = self._q("SELECT status, count(*) AS n FROM exec_orders WHERE created_at >= :s AND created_at < :e "
                           "GROUP BY status", s=p.start, e=p.end)
            out["orders_by_status"] = {r["status"]: r["n"] for r in rows}
            out["risk_rejections"] = self._q("SELECT strategy_id, symbol, side, reason FROM exec_orders "
                                             "WHERE status = 'REJECTED' AND created_at >= :s AND created_at < :e",
                                             s=p.start, e=p.end)
        if self._has("exec_events"):
            rows = self._q("SELECT severity, kind, count(*) AS n FROM exec_events WHERE ts >= :s AND ts < :e "
                           "AND severity IN ('warning','incident') GROUP BY severity, kind", s=p.start, e=p.end)
            out["execution_warnings_incidents"] = rows
        if self._has("holdout_access_ledger"):
            out["holdout_accesses"] = self._q("SELECT dataset_key, strategy_id, actor, purpose, ts FROM "
                                              "holdout_access_ledger WHERE ts >= :s AND ts < :e", s=p.start, e=p.end)
        out["live_trading"] = "disabled (no live authorisation; paper/research only)"
        return out

    def research(self, p: Period) -> dict:
        out: dict = {}
        if self._has("lifecycle_transitions"):
            tr = self._q("SELECT strategy_id, from_state, to_state, actor, reason, ts FROM lifecycle_transitions "
                         "WHERE ts >= :s AND ts < :e ORDER BY ts", s=p.start, e=p.end)
            out["transitions_by_target"] = dict(Counter(t["to_state"] for t in tr))
            out["failed_strategies"] = [{k: t[k] for k in ("strategy_id", "to_state", "reason")}
                                        for t in tr if t["to_state"] in ("REJECTED", "FAILED", "SUSPENDED",
                                                                         "RETIRED")]
            out["successful"] = [{k: t[k] for k in ("strategy_id", "to_state", "reason")}
                                 for t in tr if t["to_state"] in ("VALIDATED", "PAPER_TRADING", "LIVE_CANDIDATE")]
        if self._has("experiments"):
            # experiments.ts is an ISO string; compare on the string form (same format, UTC)
            rows = self._q("SELECT kind, count(*) AS n FROM experiments WHERE ts >= :s AND ts < :e GROUP BY kind",
                           s=p.start.isoformat(), e=p.end.isoformat())
            out["experiments_by_kind"] = {r["kind"]: r["n"] for r in rows}
            out["validation_looks"] = out["experiments_by_kind"].get("oos_validation", 0)
        if self._has("research_cycles"):
            rows = self._q("SELECT status, count(*) AS n FROM research_cycles WHERE started_at >= :s AND "
                           "started_at < :e GROUP BY status", s=p.start, e=p.end)
            out["research_cycles"] = {r["status"]: r["n"] for r in rows}
        if self._has("ai_research_runs"):
            rows = self._q("SELECT status, count(*) AS n FROM ai_research_runs WHERE started_at >= :s AND "
                           "started_at < :e GROUP BY status", s=p.start, e=p.end)
            out["ai_research_runs"] = {r["status"]: r["n"] for r in rows}
        return out

    def operations(self, p: Period) -> dict:
        out: dict = {}
        if self._has("tasks"):
            rows = self._q("SELECT kind, status, count(*) AS n FROM tasks WHERE updated_at >= :s AND updated_at < :e "
                           "GROUP BY kind, status", s=p.start, e=p.end)
            out["tasks"] = rows
            out["failed_tasks"] = self._q("SELECT kind, attempts, substr(coalesce(error,''),1,300) AS error FROM "
                                          "tasks WHERE status IN ('DEAD','FAILED') AND updated_at >= :s AND "
                                          "updated_at < :e ORDER BY updated_at DESC LIMIT 20", s=p.start, e=p.end)
        if self._has("llm_runtime_events"):
            out["llm_status_changes"] = self._q("SELECT ts, status, reason FROM llm_runtime_events WHERE ts >= :s "
                                                "AND ts < :e ORDER BY ts", s=p.start, e=p.end)
        if self._has("connector_health"):
            out["connectors_unhealthy"] = self._q(
                "SELECT provider, status, consecutive_failures, last_error FROM connector_health "
                "WHERE status NOT IN ('OK','UNKNOWN') OR consecutive_failures > 0")
        out["data_age_days"] = self.data_age_days
        return out

    # ---- recommendations ----------------------------------------------------------------------
    def recommendations(self, rep: dict, p: Period) -> list[str]:
        rec = []
        res, ops, risk, costs = rep["research"], rep["operations"], rep["risk"], rep["costs"]
        if not res.get("successful"):
            rec.append("NO TRADE remains the correct output: no strategy passed validation in this period. "
                       "Continue research; no capital action.")
        else:
            rec.append("Strategies reached VALIDATED/PAPER_TRADING: review their evidence; promotion to live stays "
                       "owner-only.")
        if ops.get("failed_tasks"):
            kinds = sorted({t["kind"] for t in ops["failed_tasks"]})
            rec.append(f"Investigate failed tasks ({', '.join(kinds)}).")
        if ops.get("connectors_unhealthy"):
            rec.append("Connectors unhealthy: " + ", ".join(c["provider"] for c in ops["connectors_unhealthy"])
                       + " (check network allow-list / rate limits).")
        stale = {k: v for k, v in (ops.get("data_age_days") or {}).items() if isinstance(v, int) and v > 2}
        if stale:
            rec.append(f"Market data is stale ({stale} days): check the data_refresh task.")
        if risk.get("holdout_accesses"):
            rec.append("Holdout was accessed in this period: audit each ledger entry.")
        if risk.get("kill_switch_events"):
            rec.append("Kill switch changed state: owner review required before release.")
        if risk.get("execution_warnings_incidents"):
            rec.append("Execution warnings/incidents recorded: review reconciliation results.")
        llm = costs.get("llm", {})
        cap = self.budgets.get("daily_usd") if p.kind == "daily" else self.budgets.get("monthly_usd") \
            if p.kind == "monthly" else None
        if cap and llm.get("total_usd", 0) >= 0.8 * cap:
            rec.append(f"LLM spend {llm['total_usd']:.2f} USD is >= 80% of the {p.kind} cap ({cap} USD).")
        return rec

    def build(self, p: Period) -> dict:
        rep = {"period": p.kind, "label": p.label, "start": p.start.isoformat(), "end": p.end.isoformat(),
               "generated_at": datetime.now(UTC).isoformat(),
               "performance": self.performance(p), "costs": self.costs(p), "risk": self.risk(p),
               "research": self.research(p), "operations": self.operations(p)}
        rep["recommended_actions"] = self.recommendations(rep, p)
        return rep


def render_markdown(rep: dict) -> str:
    perf, costs, risk, res, ops = (rep[k] for k in ("performance", "costs", "risk", "research", "operations"))
    L = [f"# AI Quant OS {rep['period']} report {rep['label']}", "",
         f"Period {rep['start']} to {rep['end']} (UTC, end exclusive). Generated {rep['generated_at']}.",
         "Figures come from the platform's persistent state; paper figures are from the SIMULATED venue.", "",
         "## Recommended actions", *[f"- {r}" for r in rep["recommended_actions"]], "",
         "## Realised performance (paper, simulated)"]
    if not perf.get("available"):
        L.append(f"- {perf.get('note')}")
    elif not perf["accounts"]:
        L.append("- No portfolio snapshots in this period.")
    for acc, a in perf.get("accounts", {}).items():
        L.append(f"- {acc}: equity {a['start_equity']:,.2f} -> {a['end_equity']:,.2f} "
                 f"({a['return']:+.2%}), max drawdown {a['max_drawdown']:.2%}, {a['snapshots']} snapshots")
    for sid, f in (perf.get("fills_by_strategy") or {}).items():
        L.append(f"- fills {sid}: {f['fills']} fills, notional {f['notional']:,.2f}, fees {f['fees']:,.2f}")
    L += ["", "## Costs"]
    llm = costs.get("llm")
    if llm is not None:
        L.append(f"- LLM: {llm['total_usd']:.4f} USD")
        L += [f"  - {r['agent']} ({r['model']}): {r['calls']} calls, {r['input_tokens']}+{r['output_tokens']} tokens, "
              f"{r['cost_usd']:.4f} USD" for r in llm["by_agent"]]
    if "trading_fees_simulated" in costs:
        L.append(f"- Trading fees (simulated): {costs['trading_fees_simulated']:,.2f}")
    L.append(f"- Infrastructure: {costs['infrastructure']}")
    L += ["", "## Risk", f"- Live trading: {risk['live_trading']}"]
    if "kill_switch_last" in risk:
        last = risk["kill_switch_last"]
        L.append(f"- Kill switch: {'never engaged' if not last else last['mode'] + ' (' + str(last['ts']) + ')'}; "
                 f"{len(risk['kill_switch_events'])} change(s) in period")
    if "orders_by_status" in risk:
        L.append(f"- Orders by status: {risk['orders_by_status'] or 'none'}; risk rejections: "
                 f"{len(risk['risk_rejections'])}")
    if "execution_warnings_incidents" in risk:
        L.append(f"- Execution warnings/incidents: {risk['execution_warnings_incidents'] or 'none'}")
    if "holdout_accesses" in risk:
        L.append(f"- Holdout accesses: {len(risk['holdout_accesses'])}")
    L += ["", "## Research"]
    L.append(f"- Lifecycle transitions: {res.get('transitions_by_target') or 'none'}")
    L.append(f"- Experiments ledgered: {res.get('experiments_by_kind') or 'none'} "
             f"(validation looks: {res.get('validation_looks', 0)})")
    L.append(f"- Research cycles: {res.get('research_cycles') or 'none'}; AI runs: {res.get('ai_research_runs') or 'none'}")
    L.append(f"- Successful (validated / paper): {len(res.get('successful', []))}")
    L += [f"  - {s['strategy_id']} -> {s['to_state']}" for s in res.get("successful", [])[:20]]
    failed = res.get("failed_strategies", [])
    L.append(f"- Failed / rejected / suspended: {len(failed)}")
    L += [f"  - {s['strategy_id']} -> {s['to_state']}: {str(s['reason'])[:160]}" for s in failed[:25]]
    if len(failed) > 25:
        L.append(f"  - ... and {len(failed) - 25} more (see JSON)")
    L += ["", "## Operations"]
    tasks = Counter()
    for t in ops.get("tasks", []):
        tasks[t["status"]] += t["n"]
    L.append(f"- Tasks by status: {dict(tasks) or 'none'}")
    L += [f"  - FAILED {t['kind']} after {t['attempts']} attempts: {t['error'][:160]}" for t in ops.get("failed_tasks", [])]
    L.append(f"- LLM availability changes: {len(ops.get('llm_status_changes', []))}")
    L += [f"  - {e['ts']}: {e['status']} ({str(e['reason'])[:120]})" for e in ops.get("llm_status_changes", [])[:10]]
    L.append(f"- Unhealthy connectors: {[c['provider'] for c in ops.get('connectors_unhealthy', [])] or 'none'}")
    L.append(f"- Market data age (days): {ops.get('data_age_days') or 'n/a'}")
    return "\n".join(L) + "\n"


def write_report(builder: ReportBuilder, p: Period, out_dir: Path, overwrite: bool = False) -> Path | None:
    d = out_dir / p.kind
    md = d / f"{p.label}.md"
    if md.exists() and not overwrite:
        return None
    rep = builder.build(p)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{p.label}.json").write_text(json.dumps(rep, indent=2, default=str))
    md.write_text(render_markdown(rep))
    return md


def generate_due(builder: ReportBuilder, out_dir: Path, now: datetime | None = None) -> dict[str, str | None]:
    """Write the report of every closed period that has none yet (idempotent; safe to run hourly)."""
    now = now or datetime.now(UTC)
    return {k: (str(r) if (r := write_report(builder, last_closed_period(k, now), out_dir)) else None)
            for k in PERIODS}


def parse_period(kind: str, label: str | None, now: datetime) -> Period:
    if not label:
        return last_closed_period(kind, now)
    if kind == "daily":
        s = datetime.combine(date.fromisoformat(label), datetime.min.time(), UTC)
        return Period(kind, s, s + timedelta(days=1))
    if kind == "weekly":
        y, w = label.split("-W")
        s = datetime.combine(date.fromisocalendar(int(y), int(w), 1), datetime.min.time(), UTC)
        return Period(kind, s, s + timedelta(days=7))
    s = datetime.combine(date.fromisoformat(label + "-01"), datetime.min.time(), UTC)
    e = (s + timedelta(days=32)).replace(day=1)
    return Period(kind, s, e)


def builder_for(settings, engine: Engine) -> ReportBuilder:
    """Wire a ReportBuilder from settings: LLM caps from config/agents/llm.yaml, market data age per symbol."""
    from ..config import load_yaml
    from ..market_data.store import load_dataset
    budgets = load_yaml(settings.config_dir / "agents" / "llm.yaml").get("budgets", {})
    ages = {}
    for sym in load_yaml(settings.config_dir / "research.yaml")["universe"]["symbols"]:
        try:
            df, _ = load_dataset(settings.data_dir, sym, "1d")
            ages[sym] = (datetime.now(UTC) - df.index.max().to_pydatetime()).days
        except Exception as exc:  # noqa: BLE001 - reported, never fatal
            ages[sym] = f"error: {exc}"
    return ReportBuilder(engine, budgets, ages)
