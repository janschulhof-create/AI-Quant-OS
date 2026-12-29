"""Daily / weekly / monthly operating reports (§18).

Every figure is read from the platform's own persistent state (ledger, lifecycle, tasks, LLM usage, paper book,
kill switch, connector health). Nothing is estimated or filled in: a section whose source table does not exist yet
says so. Paper figures come from the SIMULATED venue and are labelled as such. Reports cover closed UTC periods
(yesterday, the last complete ISO week, the last complete calendar month) and are written once per period.

Integrity (owner review 2026-12-13):
* PERIOD metrics (what happened between start and end) and CURRENT HEALTH (state at generation time: kill switch,
  market-data freshness per symbol/timeframe, connectors, LLM availability) are separate sections.
* Returns are time-weighted: the period starts from the last snapshot at or before `start` (boundary), and external
  capital movements (`capital_flows`) are removed from each sub-period, so deposits are not reported as profit.
* Missed periods are caught up, bounded by `MAX_CATCH_UP` per kind (oldest first).
* Files are written atomically (temp file + fsync + rename, JSON before the Markdown completion marker) under an
  exclusive lock, so concurrent writers and crashes cannot leave a torn or duplicated report."""
from __future__ import annotations

import fcntl
import json
import os
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

PERIODS = ("daily", "weekly", "monthly")
MAX_CATCH_UP = {"daily": 14, "weekly": 8, "monthly": 6}     # older missed periods are not generated retroactively
TIMEFRAME_HOURS = {"1h": 1, "4h": 4, "1d": 24}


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


def previous_period(p: Period) -> Period:
    return last_closed_period(p.kind, p.start)


def closed_periods(kind: str, now: datetime, n: int) -> list[Period]:
    """The `n` most recent closed periods of `kind`, oldest first."""
    out = [last_closed_period(kind, now)]
    while len(out) < n:
        out.append(previous_period(out[-1]))
    return out[::-1]


class ReportBuilder:
    def __init__(self, engine: Engine, llm_budgets: dict | None = None, freshness: list[dict] | dict | None = None,
                 now_fn=None):
        """`freshness`: one row per active (symbol, timeframe) with last_bar_close, age_hours, stale (see
        `market_data_freshness`); a legacy {symbol: age_days} dict is accepted and treated as 1d data."""
        self.engine = engine
        self.tables = set(inspect(engine).get_table_names())
        self.budgets = llm_budgets or {}
        if isinstance(freshness, dict):
            freshness = [{"symbol": k, "timeframe": "1d", "age_hours": v * 24 if isinstance(v, int | float) else None,
                          "stale": not isinstance(v, int | float) or v > 2, "error": None if isinstance(v, int | float)
                          else str(v)} for k, v in freshness.items()]
        self.freshness = freshness or []
        self.now_fn = now_fn or (lambda: datetime.now(UTC))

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
        accounts = [r["account"] for r in self._q("SELECT DISTINCT account FROM portfolio_snapshots WHERE ts < :e",
                                                  e=p.end)]
        for acc in accounts:
            base = self._q("SELECT ts, equity FROM portfolio_snapshots WHERE account = :a AND ts <= :s "
                           "ORDER BY ts DESC LIMIT 1", a=acc, s=p.start)
            inside = self._q("SELECT ts, equity FROM portfolio_snapshots WHERE account = :a AND ts > :s AND ts < :e "
                             "ORDER BY ts", a=acc, s=p.start, e=p.end)
            pts = base + inside
            if len(pts) < 2:
                out["accounts"][acc] = {"snapshots": len(inside), "note": "fewer than two snapshots: no return"}
                continue
            flows = self._flows(acc, pts[0]["ts"], pts[-1]["ts"])
            out["accounts"][acc] = twr(pts, flows) | {"starts_at_boundary": bool(base),
                                                       "snapshots": len(inside)}
        if self._has("exec_fills"):
            f = self._q("SELECT strategy_id, count(*) AS n, coalesce(sum(fee),0) AS fees, "
                        "coalesce(sum(qty*price),0) AS notional FROM exec_fills WHERE ts >= :s AND ts < :e "
                        "GROUP BY strategy_id", s=p.start, e=p.end)
            out["fills_by_strategy"] = {r["strategy_id"]: {"fills": r["n"], "fees": r["fees"],
                                                           "notional": r["notional"]} for r in f}
        return out

    def holding(self, p: Period) -> dict:
        """Market holding account (paper calculation in CZK): its own section, never mixed with strategy performance."""
        if not self._has("holding_valuations"):
            return {}
        cols = "price_day, value_czk, cash_czk, equity_target, pending"
        end = self._q(f"SELECT {cols} FROM holding_valuations WHERE price_day < :e ORDER BY price_day DESC LIMIT 1",  # nosec B608
                      e=p.end.date())
        first = self._q("SELECT value_czk FROM holding_valuations WHERE price_day < :s ORDER BY price_day DESC LIMIT 1",
                        s=p.start.date())
        if not end:
            return {}
        out = {**end[0], "equity_share": 1 - end[0]["cash_czk"] / end[0]["value_czk"]}
        return {**out, "return": end[0]["value_czk"] / first[0]["value_czk"] - 1} if first else out

    def _flows(self, account: str, t0, t1) -> list[dict]:
        if not self._has("capital_flows"):
            return []
        return self._q("SELECT ts, amount_usd FROM capital_flows WHERE account = :a AND ts > :s AND ts <= :e "
                       "ORDER BY ts", a=account, s=t0, e=t1)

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
        return out

    def current_health(self) -> dict:
        """State at generation time (NOT period metrics)."""
        out: dict = {"as_of": self.now_fn().isoformat(), "market_data": self.freshness}
        if self._has("kill_switch_events"):
            rows = self._q("SELECT k.scope, k.mode, k.ts FROM kill_switch_events k JOIN (SELECT scope, max(id) AS id "
                           "FROM kill_switch_events GROUP BY scope) m ON k.id = m.id ORDER BY k.scope")
            out["kill_switch"] = rows
        if self._has("connector_health"):
            out["connectors_unhealthy"] = self._q(
                "SELECT provider, status, consecutive_failures, last_error FROM connector_health "
                "WHERE status NOT IN ('OK','UNKNOWN') OR consecutive_failures > 0")
        if self._has("llm_runtime_events"):
            last = self._q("SELECT ts, status, reason FROM llm_runtime_events ORDER BY ts DESC LIMIT 1")
            out["llm_status"] = last[0] if last else None
        out["live_trading"] = "disabled (no live venue, no live authorisation)"
        return out

    # ---- recommendations ----------------------------------------------------------------------
    def recommendations(self, rep: dict, p: Period) -> list[str]:
        rec = []
        res, ops, risk, costs, health = (rep["research"], rep["operations"], rep["risk"], rep["costs"],
                                         rep["current_health"])
        if not res.get("successful"):
            rec.append("NO TRADE remains the correct output: no strategy passed validation in this period. "
                       "Continue research; no capital action.")
        else:
            rec.append("Strategies reached VALIDATED/PAPER_TRADING: review their evidence; promotion to live stays "
                       "owner-only.")
        if ops.get("failed_tasks"):
            kinds = sorted({t["kind"] for t in ops["failed_tasks"]})
            rec.append(f"Investigate failed tasks ({', '.join(kinds)}).")
        if health.get("connectors_unhealthy"):
            rec.append("Connectors unhealthy: " + ", ".join(c["provider"] for c in health["connectors_unhealthy"])
                       + " (check network allow-list / rate limits).")
        stale = [f"{f['symbol']} {f['timeframe']}" + (f" ({f['age_hours']:.0f} h)" if f.get("age_hours") is not None
                                                       else f" ({f.get('error')})")
                 for f in health.get("market_data", []) if f.get("stale")]
        if stale:
            rec.append(f"Market data is stale: {', '.join(stale)}: check the data_refresh task and the data source.")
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
               "generated_at": self.now_fn().isoformat(),
               "performance": self.performance(p), "holding": self.holding(p), "costs": self.costs(p), "risk": self.risk(p),
               "research": self.research(p), "operations": self.operations(p),
               "current_health": self.current_health()}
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
        if "return" not in a:
            L.append(f"- {acc}: {a['note']}")
            continue
        L.append(f"- {acc}: equity {a['start_equity']:,.2f} -> {a['end_equity']:,.2f}, time-weighted return "
                 f"{a['return']:+.2%} (external flows {a['net_flows']:+,.2f} excluded), max drawdown "
                 f"{a['max_drawdown']:.2%}, {a['snapshots']} snapshots"
                 + ("" if a["starts_at_boundary"] else "; book started inside the period"))
    for sid, f in (perf.get("fills_by_strategy") or {}).items():
        L.append(f"- fills {sid}: {f['fills']} fills, notional {f['notional']:,.2f}, fees {f['fees']:,.2f}")
    if h := rep.get("holding"):
        L += ["", "## Market holding account (paper calculation, not a validated strategy)",
              f"- {h['price_day']}: value {h['value_czk']:,.0f} CZK"
              + (f", {h['return']:+.2%} in the period" if "return" in h else "")
              + f", equities {h['equity_share']:.1%} (target {h['equity_target']:.0%}), trade due: {h['pending'] or 'none'}"]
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
    if "kill_switch_events" in risk:
        L.append(f"- Kill switch changes in period: {len(risk['kill_switch_events'])}")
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
    h = rep["current_health"]
    L += ["", f"## Current operational health (as of {h['as_of']}, not a period metric)",
          f"- Live trading: {h['live_trading']}"]
    if "kill_switch" in h:
        L.append("- Kill switch: " + (", ".join(f"{k['scope']} {k['mode']} since {k['ts']}" for k in h["kill_switch"])
                                      or "never engaged"))
    if "llm_status" in h:
        L.append(f"- LLM availability: {h['llm_status']['status'] if h['llm_status'] else 'no events'}")
    L.append(f"- Unhealthy connectors: {[c['provider'] for c in h.get('connectors_unhealthy', [])] or 'none'}")
    L.append("- Market data freshness:" + ("" if h["market_data"] else " n/a"))
    for f in h["market_data"]:
        age = f"{f['age_hours']:.1f} h" if f.get("age_hours") is not None else f"error: {f.get('error')}"
        L.append(f"  - {f['symbol']} {f['timeframe']}: last bar close {f.get('last_bar_close', 'n/a')}, age {age}"
                 + (" STALE" if f.get("stale") else ""))
    return "\n".join(L) + "\n"


def _atomic_write(path: Path, data: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    dfd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def write_report(builder: ReportBuilder, p: Period, out_dir: Path, overwrite: bool = False) -> Path | None:
    """Write one report. The Markdown file is the completion marker and is written last; a crash before it leaves
    no marker, so the period is regenerated. An exclusive lock makes concurrent writers (two orchestrators, CLI +
    scheduler) produce exactly one report."""
    d = out_dir / p.kind
    d.mkdir(parents=True, exist_ok=True)
    md = d / f"{p.label}.md"
    with open(out_dir / ".reports.lock", "a+") as lockf:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        try:
            if md.exists() and not overwrite:
                return None
            rep = builder.build(p)
            _atomic_write(d / f"{p.label}.json", json.dumps(rep, indent=2, default=str))
            _atomic_write(md, render_markdown(rep))
        finally:
            fcntl.flock(lockf, fcntl.LOCK_UN)
    return md


def generate_due(builder: ReportBuilder, out_dir: Path, now: datetime | None = None,
                 max_catch_up: dict[str, int] | None = None) -> dict[str, list[str]]:
    """Write every closed period without a report, oldest first, at most `max_catch_up[kind]` periods back
    (idempotent; safe to run hourly and after downtime)."""
    now = now or datetime.now(UTC)
    limits = {**MAX_CATCH_UP, **(max_catch_up or {})}
    return {k: [str(r) for per in closed_periods(k, now, limits[k]) if (r := write_report(builder, per, out_dir))]
            for k in PERIODS}


def twr(points: list[dict], flows: list[dict]) -> dict:
    """Time-weighted return over equity snapshots. A flow between snapshots i-1 and i is assumed to arrive just
    before snapshot i: r_i = (E_i - F_i) / E_{i-1} - 1. Max drawdown is measured on the flow-adjusted index."""
    idx, peak, mdd, net = 1.0, 1.0, 0.0, 0.0
    fi = 0
    for prev, cur in zip(points, points[1:], strict=False):
        f = 0.0
        while fi < len(flows) and flows[fi]["ts"] <= cur["ts"]:
            if flows[fi]["ts"] > prev["ts"]:
                f += flows[fi]["amount_usd"]
            fi += 1
        net += f
        if prev["equity"] <= 0:
            return {"start_equity": points[0]["equity"], "end_equity": points[-1]["equity"], "return": None,
                    "max_drawdown": None, "net_flows": net, "note": "non-positive equity: return undefined"}
        idx *= (cur["equity"] - f) / prev["equity"]
        peak = max(peak, idx)
        mdd = min(mdd, idx / peak - 1)
    return {"start_equity": points[0]["equity"], "end_equity": points[-1]["equity"], "return": idx - 1,
            "max_drawdown": mdd, "net_flows": net}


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


def market_data_freshness(settings, sf_engine: Engine | None, now: datetime) -> list[dict]:
    """Freshness of every ACTIVE (symbol, timeframe): the research universe plus active paper enrolments. Stale =
    older than two bars plus the archive publication delay (~1 day)."""
    from ..config import load_yaml
    from ..market_data.store import load_dataset
    u = load_yaml(settings.config_dir / "research.yaml")["universe"]
    pairs = {(s, tf) for s in u["symbols"] for tf in u["timeframes"]}
    if sf_engine is not None and "paper_enrollments" in inspect(sf_engine).get_table_names():
        with sf_engine.connect() as c:
            pairs |= {(r[0], r[1]) for r in c.execute(text(
                "SELECT symbol, timeframe FROM paper_enrollments WHERE status = 'ACTIVE'"))}
    out = []
    for sym, tf in sorted(pairs):
        hours = TIMEFRAME_HOURS.get(tf, 24)
        try:
            df, _ = load_dataset(settings.data_dir, sym, tf)
            close = df.index.max().to_pydatetime() + timedelta(hours=hours)
            age = (now - close).total_seconds() / 3600
            out.append({"symbol": sym, "timeframe": tf, "last_bar_close": close.isoformat(), "age_hours": age,
                        "stale": age > 2 * hours + 24, "error": None})
        except Exception as exc:  # noqa: BLE001 - reported, never fatal
            out.append({"symbol": sym, "timeframe": tf, "age_hours": None, "stale": True, "error": str(exc)[:200]})
    return out


def builder_for(settings, engine: Engine) -> ReportBuilder:
    """Wire a ReportBuilder from settings: LLM caps from config/agents/llm.yaml, freshness per symbol/timeframe."""
    from ..config import load_yaml
    budgets = load_yaml(settings.config_dir / "agents" / "llm.yaml").get("budgets", {})
    return ReportBuilder(engine, budgets, market_data_freshness(settings, engine, datetime.now(UTC)))
