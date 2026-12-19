"""System Guardian (§6.14): deterministic operational monitoring, alerts and bounded recovery. No LLM.

Monitors infrastructure, scheduled jobs, agent availability, database health, market-data freshness, exchange/feed
connectivity, resource consumption and API budgets, plus the integrity of the tamper-evident logs. Every run is an
append-only `guardian_runs` record. Alerts go through the notification-only outbox (`notifications.py`): on every
status change of a check, on recovery, and at most once per `realert_hours` for a check that stays CRITICAL.

Where it runs (all three read the same database and the same rules):
- the orchestrator's scheduled `system_health` task (hourly; config/schedules/default.yaml);
- `aiq guardian check` from the host (cron / systemd timer). This is the dead-man path: it runs OUTSIDE the
  orchestrator, so a stopped scheduler or a dead worker is still detected and announced (`--notify`);
- the dashboard API (`/api/operations`, read-only: evaluates, never records, alerts or recovers).

Recovery is bounded and risk-neutral: at most one `data_refresh` per `refresh_min_interval_hours` when research data
is stale, and HALT_NEW_ORDERS on the paper account when a tamper-evident log fails verification (that only stops
NEW risk; protective stops stay, release needs the owner's signature). The Guardian never trades, never releases a
kill switch, never changes a limit, threshold, cap or lifecycle state, never deletes data and never restarts a
process (Docker's health checks restart unhealthy containers)."""
from __future__ import annotations

import json
import os
import shutil
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import pandas as pd
from sqlalchemy import JSON, DateTime, Integer, String, event, func, inspect, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..config import load_yaml
from ..registry.db import Base, utcnow

OK, WARN, CRITICAL, UNKNOWN = "OK", "WARN", "CRITICAL", "UNKNOWN"
RANK = {OK: 0, UNKNOWN: 1, WARN: 1, CRITICAL: 2}
TF = {"1h": timedelta(hours=1), "4h": timedelta(hours=4), "1d": timedelta(days=1)}
# LLM availability: intentional pauses (owner switched AI off, no key yet) are not faults
LLM_INTENTIONAL = {"ACTIVE", "PAUSED_DISABLED", "PAUSED_NO_CREDENTIAL"}


@lru_cache(maxsize=1)
def _head_revision() -> str:
    from ..dbmigrate import head_revision
    return head_revision()


class GuardianRunRow(Base):
    """One Guardian evaluation (append-only). `checks`: name -> {status, summary, facts}."""
    __tablename__ = "guardian_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    source: Mapped[str] = mapped_column(String(32))            # scheduler | cli
    config_version: Mapped[int] = mapped_column(Integer)
    overall: Mapped[str] = mapped_column(String(16))
    checks: Mapped[dict] = mapped_column(JSON, default=dict)
    actions: Mapped[list] = mapped_column(JSON, default=list)


@event.listens_for(GuardianRunRow, "before_update")
@event.listens_for(GuardianRunRow, "before_delete")
def _append_only(*_):
    raise PermissionError("guardian_runs is append-only")


@dataclass
class Check:
    name: str
    status: str
    summary: str
    facts: dict = field(default_factory=dict)


def _aware(dt):
    if dt is None:
        return None
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)   # SQLite drops tzinfo


def _worst(statuses) -> str:
    out = OK
    for s in statuses:
        if RANK[s] > RANK[out] or (s == WARN and out == UNKNOWN):
            out = s
    return out


class SystemGuardian:
    def __init__(self, sf: sessionmaker[Session], config_dir: Path, data_dir: Path, reports_dir: Path | None = None,
                 clock=lambda: datetime.now(UTC), notifier_env: dict | None = None):
        self.sf, self.config_dir, self.data_dir = sf, Path(config_dir), Path(data_dir)
        self.reports_dir = Path(reports_dir) if reports_dir else None
        self.cfg = load_yaml(self.config_dir / "guardian.yaml")
        self.clock, self.notifier_env = clock, notifier_env

    # ---------------------------------------------------------------- helpers
    def _has(self, s: Session, table: str) -> bool:
        return inspect(s.get_bind()).has_table(table)

    def _schedules(self) -> list[dict]:
        rel = self.cfg.get("schedules", "schedules/default.yaml")
        return [x for x in load_yaml(self.config_dir / rel).get("schedules", []) if x.get("enabled", True)]

    def _paper_scope(self) -> str | None:
        p = self.config_dir / "paper.yaml"
        return f"paper:{load_yaml(p)['account']}" if p.exists() else None

    # ---------------------------------------------------------------- checks
    def check_database(self) -> Check:
        c = self.cfg.get("database", {})
        eng = self.sf.kw["bind"]
        facts: dict = {"dialect": eng.dialect.name}
        try:
            t0 = time.perf_counter()
            with eng.connect() as con:
                con.execute(text("SELECT 1"))
                facts["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
                if eng.dialect.name == "postgresql":
                    facts["size_mb"] = round(con.execute(text(
                        "SELECT pg_database_size(current_database())")).scalar() / 1e6, 1)
                    used = con.execute(text("SELECT count(*) FROM pg_stat_activity")).scalar()
                    mx = int(con.execute(text("SHOW max_connections")).scalar())
                    facts["connections"], facts["max_connections"] = int(used), mx
            if eng.dialect.name == "postgresql":
                from ..dbmigrate import current_revision
                facts["schema"], facts["schema_head"] = current_revision(eng), _head_revision()
        except Exception as exc:  # noqa: BLE001 - reported, the check fails
            return Check("database", CRITICAL, f"database unreachable: {type(exc).__name__}", facts)
        problems, status = [], OK
        if facts.get("schema") and facts["schema"] != facts["schema_head"]:
            status, problems = CRITICAL, [f"schema at {facts['schema']}, expected {facts['schema_head']}"]
        if facts["latency_ms"] >= c.get("latency_critical_ms", 2000):
            status = CRITICAL
            problems.append(f"latency {facts['latency_ms']} ms")
        elif facts["latency_ms"] >= c.get("latency_warn_ms", 250):
            status = _worst([status, WARN])
            problems.append(f"latency {facts['latency_ms']} ms")
        if facts.get("max_connections") and \
                facts["connections"] >= c.get("connections_warn_fraction", 0.8) * facts["max_connections"]:
            status = _worst([status, WARN])
            problems.append(f"{facts['connections']}/{facts['max_connections']} connections")
        return Check("database", status, "; ".join(problems) or f"reachable, {facts['latency_ms']} ms", facts)

    def check_orchestrator(self, s: Session) -> Check:
        """Liveness from the database, so it works from any container: the scheduler enqueues `schedule:*` tasks at
        least every shortest interval; workers finish tasks."""
        sch = self._schedules()
        if not sch:
            return Check("orchestrator", UNKNOWN, "no schedules configured")
        grace = float(self.cfg.get("scheduler", {}).get("grace_seconds", 900))
        shortest = min(int(x["every_seconds"]) for x in sch)
        from ..orchestration.task_store import TaskRow
        now = self.clock()
        fastest = [x["kind"] for x in sch if int(x["every_seconds"]) == shortest]
        last_tick = _aware(s.scalar(select(func.max(TaskRow.created_at)).where(TaskRow.kind.in_(fastest))))
        last_done = _aware(s.scalar(select(func.max(TaskRow.updated_at)).where(TaskRow.status == "SUCCEEDED")))
        facts = {"last_scheduler_tick": str(last_tick) if last_tick else None,
                 "last_task_success": str(last_done) if last_done else None, "shortest_interval_s": shortest}
        if last_tick is None:
            return Check("orchestrator", WARN, "the scheduler has never run against this database", facts)
        age = (now - last_tick).total_seconds()
        facts["tick_age_s"] = round(age)
        limit = 2 * shortest + grace
        if age > 3 * limit:
            return Check("orchestrator", CRITICAL, f"scheduler stalled: last tick {age / 60:.0f} min ago", facts)
        if age > limit:
            return Check("orchestrator", WARN, f"scheduler late: last tick {age / 60:.0f} min ago", facts)
        return Check("orchestrator", OK, f"scheduler ticking (last {age:.0f} s ago)", facts)

    def check_scheduled_jobs(self, s: Session) -> Check:
        from ..orchestration.task_store import TaskRow
        c = self.cfg.get("scheduler", {})
        now = self.clock()
        grace = float(c.get("grace_seconds", 900))
        from ..orchestration.orchestrator import AgentStateRow
        kinds = [x["kind"] for x in self._schedules()]
        first = _aware(s.scalar(select(func.min(TaskRow.created_at)).where(TaskRow.kind.in_(kinds))))
        last_ok = {k: _aware(t) for k, t in s.execute(select(TaskRow.kind, func.max(TaskRow.updated_at)).where(
            TaskRow.status == "SUCCEEDED", TaskRow.kind.in_(kinds)).group_by(TaskRow.kind))}
        # A job that ran and DEFERRED on purpose (e.g. AI research while the AI is paused, a budget reached) is
        # alive: agent_state records its last finished run per task kind.
        for r in s.scalars(select(AgentStateRow).where(AgentStateRow.agent.in_(kinds),
                                                       AgentStateRow.last_outcome == "DEFERRED")):
            fin = _aware(r.last_finished_at)
            if fin and (last_ok.get(r.agent) is None or fin > last_ok[r.agent]):
                last_ok[r.agent] = fin
        jobs, late, critical = {}, [], []
        for x in self._schedules():
            kind, every = x["kind"], float(x["every_seconds"])
            ref = last_ok.get(kind) or first           # never succeeded: measured from the first scheduler tick
            if ref is None:
                jobs[kind] = {"last_success": None, "status": UNKNOWN}
                continue
            age = (now - ref).total_seconds()
            st = OK
            if age > float(c.get("critical_factor", 6.0)) * every + grace:
                st = CRITICAL
                critical.append(kind)
            elif age > float(c.get("overdue_factor", 2.0)) * every + grace:
                st = WARN
                late.append(kind)
            jobs[kind] = {"last_run_ok": str(last_ok[kind]) if kind in last_ok else None,
                          "age_s": round(age), "every_s": int(every), "status": st}
        status = CRITICAL if critical else WARN if late else OK
        summary = (f"overdue: {', '.join(critical + late)}" if critical or late
                   else f"{len(jobs)} scheduled jobs on time")
        return Check("scheduled_jobs", status, summary, {"jobs": jobs})

    def check_tasks(self, s: Session) -> Check:
        from ..orchestration.task_store import TaskRow
        c = self.cfg.get("scheduler", {})
        now = self.clock()
        since = now - timedelta(hours=float(c.get("dead_lookback_hours", 24)))
        dead = [(k, n) for k, n in s.execute(select(TaskRow.kind, func.count()).where(
            TaskRow.status == "DEAD", TaskRow.updated_at >= since).group_by(TaskRow.kind))]
        n_dead = sum(n for _, n in dead)
        stuck = int(s.scalar(select(func.count()).select_from(TaskRow).where(
            TaskRow.status == "RUNNING", TaskRow.lease_expires_at
            < now - timedelta(seconds=float(c.get("stuck_lease_grace_seconds", 600))))) or 0)
        oldest_due = _aware(s.scalar(select(func.min(TaskRow.not_before)).where(TaskRow.status == "PENDING")))
        backlog = (now - oldest_due).total_seconds() if oldest_due and oldest_due < now else 0.0
        facts = {"dead_by_kind": dict(dead), "dead_total": n_dead, "stuck_running": stuck,
                 "oldest_due_pending_s": round(backlog)}
        problems, status = [], OK
        if n_dead >= int(c.get("dead_critical", 10)):
            status = CRITICAL
            problems.append(f"{n_dead} tasks failed permanently in {c.get('dead_lookback_hours', 24)} h")
        elif n_dead >= int(c.get("dead_warn", 1)):
            status = WARN
            problems.append(f"{n_dead} task(s) failed permanently ({', '.join(k for k, _ in dead)})")
        if stuck:
            status = _worst([status, WARN])
            problems.append(f"{stuck} RUNNING task(s) with an expired lease (no live worker reclaims them)")
        if backlog > float(c.get("backlog_warn_seconds", 1800)):
            status = _worst([status, WARN])
            problems.append(f"due work waiting {backlog / 60:.0f} min")
        return Check("task_failures", status, "; ".join(problems) or "no permanent failures, no backlog", facts)

    def check_market_data(self) -> Check:
        from ..market_data.store import load_dataset
        u = load_yaml(self.config_dir / "research.yaml")["universe"]
        lim = self.cfg.get("market_data", {}).get("timeframes", {})
        now = self.clock()
        series, worst = {}, []
        for sym in u["symbols"]:
            for tf in u["timeframes"]:
                key = f"{sym}:{tf}"
                th = lim.get(tf)
                try:
                    df, ds_id = load_dataset(self.data_dir, sym, tf)
                except FileNotFoundError:
                    series[key] = {"status": WARN, "error": "dataset not built"}
                    worst.append(WARN)
                    continue
                except Exception as exc:  # noqa: BLE001 - integrity failure (hash mismatch) or unreadable file
                    # no paths or raw messages: the summary reaches Telegram and every dashboard viewer
                    what = "dataset hash mismatch" if "mismatch" in str(exc) else "unreadable"
                    series[key] = {"status": CRITICAL, "error": f"{type(exc).__name__}: {what}", "integrity": True}
                    worst.append(CRITICAL)
                    continue
                if df.empty or th is None:
                    series[key] = {"status": UNKNOWN, "error": "empty dataset or no threshold"}
                    worst.append(UNKNOWN)
                    continue
                last_close = pd.Timestamp(df.index.max()).to_pydatetime() + TF.get(tf, timedelta(0))
                age_h = (now - _aware(last_close)).total_seconds() / 3600
                st = CRITICAL if age_h > th["critical_age_hours"] else WARN if age_h > th["warn_age_hours"] else OK
                series[key] = {"status": st, "last_bar_close": str(last_close), "age_hours": round(age_h, 1),
                               "dataset_id": ds_id[:16]}
                worst.append(st)
        status = _worst(worst)
        bad = [f"{k} {v.get('age_hours', v.get('error'))}" + ("h" if "age_hours" in v else "")
               for k, v in series.items() if v["status"] != OK]
        summary = ("stale or missing: " + ", ".join(bad)) if bad else f"{len(series)} research series fresh"
        return Check("market_data", status, summary, {"series": series})

    def check_feed(self, s: Session) -> Check:
        """Exchange / public market-data connectivity as seen by the paper engine (feed_unavailable events). The
        engine itself refuses to trade on stale or failing data (NO TRADE); this check only reports it."""
        c = self.cfg.get("market_data", {})
        if not self._has(s, "exec_events"):
            return Check("exchange_connectivity", UNKNOWN, "paper engine not initialised (no execution log yet)")
        since = self.clock() - timedelta(hours=float(c.get("feed_lookback_hours", 6)))
        from ..execution.service import ExecEventRow
        from ..notifications import _short
        rows = list(s.scalars(select(ExecEventRow).where(ExecEventRow.kind == "feed_unavailable",
                                                         ExecEventRow.ts >= since)
                              .order_by(ExecEventRow.id.desc()).limit(50)))
        n = len(rows)
        last_err = None
        if rows:
            d = rows[0].detail
            d = json.loads(d) if isinstance(d, str) else (d or {})
            last_err = _short(d.get("error", ""), 200)
        facts = {"feed_failures": n, "lookback_hours": c.get("feed_lookback_hours", 6), "last_error": last_err}
        if n >= int(c.get("feed_failures_warn", 3)):
            return Check("exchange_connectivity", WARN, f"{n} market-data feed failures in "
                         f"{c.get('feed_lookback_hours', 6)} h (paper decisions give NO TRADE)", facts)
        return Check("exchange_connectivity", OK, f"{n} feed failure(s) in the lookback", facts)

    def check_agents(self, s: Session) -> Check:
        from ..orchestration.orchestrator import AgentStateRow
        from ..orchestration.task_store import TaskRow
        rows = list(s.scalars(select(AgentStateRow)))
        failing = {r.agent: (r.last_error or "")[:160] for r in rows
                   if r.last_outcome and r.last_outcome not in ("SUCCEEDED", "DEFERRED")}
        now = self.clock()
        orphaned = []
        for r in rows:
            if r.status == "RUNNING" and r.current_task_id:
                t = s.get(TaskRow, r.current_task_id)
                if t is None or t.status != "RUNNING" or (t.lease_expires_at and _aware(t.lease_expires_at) < now):
                    orphaned.append(r.agent)
        facts: dict = {"agents": len(rows), "last_run_failed": failing, "orphaned_running": orphaned}
        status, problems = OK, []
        if failing:
            status = WARN
            problems.append(f"last run failed: {', '.join(sorted(failing))}")
        if orphaned:
            status = WARN
            problems.append(f"marked RUNNING without a live task: {', '.join(orphaned)}")
        if self._has(s, "llm_runtime_events"):
            # Read-only: the state the AI runtime last RECORDED. Calling the gateway here would re-derive the state
            # from this process's own credentials (other containers may hold none) and record spurious changes.
            from ..agents.llm import LLMRuntimeEventRow
            last = s.scalar(select(LLMRuntimeEventRow).order_by(LLMRuntimeEventRow.id.desc()).limit(1))
            if last is not None:
                from ..notifications import _short
                facts["ai_status"], facts["ai_reason"] = last.status, _short(last.reason, 200)
                facts["ai_since"] = str(last.ts)
                if last.status not in LLM_INTENTIONAL and last.status != "PAUSED_BUDGET":
                    status = _worst([status, WARN])
                    problems.append(f"AI agents {last.status}")
        return Check("agents", status, "; ".join(problems) or f"{len(rows)} agents, last runs succeeded", facts)

    def check_budget(self, s: Session) -> Check:
        if not self._has(s, "llm_usage"):
            return Check("api_budget", OK, "no API usage recorded")
        from ..agents.llm import UsageRow
        pol = load_yaml(self.config_dir / "agents" / "llm.yaml")
        b = pol["budgets"]
        warn = float(self.cfg.get("budget", {}).get("warn_fraction", 0.8))
        now = self.clock()
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        fresh = now - timedelta(seconds=float(pol.get("reservation_ttl_seconds", 1800)))

        def spent(since):   # same accounting as the gateway: settled rows + unexpired reservations
            return float(s.scalar(select(func.coalesce(func.sum(UsageRow.cost_usd), 0.0)).where(
                UsageRow.ts >= since, or_(UsageRow.status != "reserved", UsageRow.ts >= fresh))) or 0.0)
        sd, sm = spent(day), spent(day.replace(day=1))
        facts = {"spent_today_usd": round(sd, 4), "daily_cap_usd": b["daily_usd"],
                 "spent_month_usd": round(sm, 4), "monthly_cap_usd": b["monthly_usd"]}
        # a cap reached is the intended stop (PAUSED_BUDGET); spend ABOVE a cap would be an enforcement failure
        if sd > b["daily_usd"] + 1e-6 or sm > b["monthly_usd"] + 1e-6:
            return Check("api_budget", CRITICAL, "API spend above an approved cap (enforcement failure)", facts)
        fr = max(sd / b["daily_usd"] if b["daily_usd"] else 0, sm / b["monthly_usd"] if b["monthly_usd"] else 0)
        facts["max_fraction"] = round(fr, 3)
        if fr >= warn:
            return Check("api_budget", WARN, f"API spend at {fr:.0%} of a cap (today {sd:.2f}/{b['daily_usd']}, "
                         f"month {sm:.2f}/{b['monthly_usd']} USD)", facts)
        return Check("api_budget", OK, f"today {sd:.2f}/{b['daily_usd']} USD, month {sm:.2f}/{b['monthly_usd']} USD",
                     facts)

    def check_resources(self) -> Check:
        c = self.cfg.get("resources", {})
        facts: dict = {"disks": {}}
        status, problems = OK, []
        seen = set()
        for label, p in (("data", self.data_dir), ("reports", self.reports_dir)):
            if p is None:
                continue
            probe = p if p.exists() else p.parent
            try:
                dev = os.stat(probe).st_dev
                if dev in seen:
                    continue
                seen.add(dev)
                du = shutil.disk_usage(probe)
            except OSError as exc:
                facts["disks"][label] = f"error: {type(exc).__name__}"
                status = _worst([status, WARN])
                continue
            free = du.free / du.total if du.total else 0
            facts["disks"][label] = {"free_gb": round(du.free / 1e9, 2), "total_gb": round(du.total / 1e9, 2),
                                     "free_fraction": round(free, 3)}
            if free < c.get("disk_critical_free_fraction", 0.05) or du.free < c.get("disk_critical_free_bytes", 5e8):
                status = CRITICAL
                problems.append(f"{label} disk {du.free / 1e9:.1f} GB free")
            elif free < c.get("disk_warn_free_fraction", 0.15):
                status = _worst([status, WARN])
                problems.append(f"{label} disk {free:.0%} free")
        try:
            mem = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                k, v = line.split(":", 1)
                mem[k] = int(v.split()[0]) * 1024
            avail = mem["MemAvailable"] / mem["MemTotal"]
            facts["memory"] = {"available_gb": round(mem["MemAvailable"] / 1e9, 2), "available_fraction":
                               round(avail, 3)}
            if avail < c.get("memory_warn_available_fraction", 0.10):
                status = _worst([status, WARN])
                problems.append(f"memory {avail:.0%} available")
        except (OSError, KeyError, ValueError, ZeroDivisionError):
            facts["memory"] = "unavailable on this platform"
        try:
            load1, _, _ = os.getloadavg()
            cpus = os.cpu_count() or 1
            facts["load_per_cpu"] = round(load1 / cpus, 2)
            if load1 / cpus > c.get("load_warn_per_cpu", 2.0):
                status = _worst([status, WARN])
                problems.append(f"load {load1 / cpus:.1f} per CPU")
        except OSError:
            facts["load_per_cpu"] = None
        return Check("resources", status, "; ".join(problems) or "disk, memory and load within limits", facts)

    def check_integrity(self, s: Session) -> list[Check]:
        from ..registry.db import Registry
        out = []
        try:
            ok, n = Registry(self.sf).verify_ledger(session=s)
            out.append(Check("experiment_ledger", OK if ok else CRITICAL,
                             f"hash chain intact ({n} records)" if ok else f"hash chain BROKEN at record {n}",
                             {"intact": ok, "records_or_first_bad": n}))
        except Exception as exc:  # noqa: BLE001
            out.append(Check("experiment_ledger", UNKNOWN, f"unverifiable: {type(exc).__name__}"))
        if self._has(s, "api_audit"):
            try:
                from ..api.auth import verify_audit_chain
                ok, n = verify_audit_chain(self.sf)
                out.append(Check("api_audit_chain", OK if ok else CRITICAL,
                                 f"hash chain intact ({n} records)" if ok else f"hash chain BROKEN at record {n}",
                                 {"intact": ok, "records_or_first_bad": n}))
            except Exception as exc:  # noqa: BLE001
                out.append(Check("api_audit_chain", UNKNOWN, f"unverifiable: {type(exc).__name__}"))
        return out

    def check_kill_switch(self, s: Session) -> Check:
        scope = self._paper_scope()
        if scope is None or not self._has(s, "kill_switch_events"):
            return Check("kill_switch", OK, "no paper account configured / no kill-switch events")
        from ..risk.persistence import KillSwitchEventRow
        last = s.scalar(select(KillSwitchEventRow).where(KillSwitchEventRow.scope == scope)
                        .order_by(KillSwitchEventRow.id.desc()).limit(1))
        mode = last.mode if last else "NORMAL"
        facts = {"scope": scope, "mode": mode, "since": str(last.ts) if last else None,
                 "actor": last.actor if last else None, "reason": (last.reason or "")[:200] if last else None}
        if mode != "NORMAL":
            return Check("kill_switch", WARN, f"{mode} since {str(last.ts)[:19]} by {last.actor} "
                         "(release needs the owner's signature)", facts)
        return Check("kill_switch", OK, "NORMAL", facts)

    def check_connectors(self, s: Session) -> Check:
        if not self._has(s, "connector_health"):
            return Check("connectors", OK, "no research connectors recorded")
        from ..research.sources import ConnectorHealthRow
        rows = list(s.scalars(select(ConnectorHealthRow)))
        bad = {r.provider: r.status for r in rows if r.status not in ("OK", None)}
        facts = {"providers": {r.provider: r.status for r in rows}}
        if bad:
            return Check("connectors", WARN, "research connectors " + ", ".join(f"{k} {v}" for k, v in bad.items()),
                         facts)
        return Check("connectors", OK, f"{len(rows)} research connectors OK", facts)

    def check_backups(self, s: Session) -> Check:
        """Recorded backups and restore drills (`dr_events`, written by `aiq db backup|drill` and dr_drill.sh). A
        backup only counts as recoverable once a drill restored and verified one."""
        c = self.cfg.get("backups", {})
        if not self._has(s, "dr_events"):
            return Check("backups", WARN, "no backup records (migration 0013 missing)")
        from ..dr import BACKUP, DRILL, DrEventRow
        now = self.clock()

        def last(kind, status=None):
            q = select(DrEventRow).where(DrEventRow.kind == kind)
            if status:
                q = q.where(DrEventRow.status == status)
            return s.scalars(q.order_by(DrEventRow.id.desc()).limit(1)).first()
        b, d, d_ok = last(BACKUP, "OK"), last(DRILL), last(DRILL, "OK")
        age_b = (now - _aware(b.ts)).total_seconds() / 3600 if b else None
        age_d = (now - _aware(d_ok.ts)).total_seconds() / 86400 if d_ok else None
        facts = {"last_backup": str(b.ts) if b else None, "backup_age_hours": round(age_b, 1) if b else None,
                 "last_drill": str(d.ts) if d else None, "last_drill_status": d.status if d else None,
                 "last_ok_drill_age_days": round(age_d, 1) if d_ok else None}
        if d is not None and d.status != "OK":
            return Check("backups", CRITICAL, f"last restore drill FAILED ({str(d.ts)[:16]}): "
                         + "; ".join((d.detail or {}).get("problems", [])[:2])[:200], facts)
        if b is None:
            return Check("backups", WARN, "no recorded backup (run infrastructure/vps/dr_drill.sh or aiq db drill)",
                         facts)
        if age_b > float(c.get("backup_critical_hours", 72)):
            return Check("backups", CRITICAL, f"last backup {age_b:.0f} h ago", facts)
        if age_b > float(c.get("backup_warn_hours", 26)):
            return Check("backups", WARN, f"last backup {age_b:.0f} h ago", facts)
        if d_ok is None or age_d > float(c.get("drill_warn_days", 35)):
            return Check("backups", WARN, "no verified restore drill in the last "
                         f"{c.get('drill_warn_days', 35)} days", facts)
        return Check("backups", OK, f"backup {age_b:.0f} h ago, verified restore {age_d:.0f} d ago", facts)

    def check_notifications(self, s: Session) -> Check:
        if not self._has(s, "notification_outbox"):
            return Check("notifications", UNKNOWN, "notification tables missing")
        from ..notifications import Notifier, telegram_credentials
        cfg = load_yaml(self.config_dir / "notifications.yaml")
        with Notifier(self.sf, self.config_dir, adapter=_NullAdapter(), env=self.notifier_env,
                      clock=self.clock) as n:
            queued = len(n.pending())
        cred = telegram_credentials(self.notifier_env) is not None
        facts = {"enabled": bool(cfg.get("enabled")), "credential_present": cred, "queued": queued}
        if not cfg.get("enabled"):
            return Check("notifications", WARN, "notifications disabled: alerts are recorded but not delivered", facts)
        if not cred:
            return Check("notifications", WARN, "no Telegram credential: alerts are queued, not delivered", facts)
        if queued >= int(self.cfg.get("notifications", {}).get("backlog_warn", 20)):
            return Check("notifications", WARN, f"{queued} notifications undelivered", facts)
        return Check("notifications", OK, f"delivery configured, {queued} queued", facts)

    # ---------------------------------------------------------------- evaluation
    def evaluate(self, fast: bool = False) -> list[Check]:
        """Read-only: run every check. A check that crashes is reported UNKNOWN; the others still run. `fast` skips
        the expensive ones (dataset hashing, hash-chain verification) for frequent dashboard polling."""
        checks: list[Check] = [self._safe("database", self.check_database)]
        if checks[0].status == CRITICAL and "unreachable" in checks[0].summary:
            return checks
        with self.sf() as s:
            for name, fn in (("orchestrator", self.check_orchestrator), ("scheduled_jobs", self.check_scheduled_jobs),
                             ("task_failures", self.check_tasks), ("exchange_connectivity", self.check_feed),
                             ("agents", self.check_agents), ("kill_switch", self.check_kill_switch),
                             ("connectors", self.check_connectors), ("notifications", self.check_notifications),
                             ("api_budget", self.check_budget), ("backups", self.check_backups)):
                if fast and name == "notifications":
                    continue        # credentials live in the orchestrator's environment, not the API's
                checks.append(self._safe(name, lambda fn=fn: fn(s)))
            try:
                if not fast:
                    checks.extend(self.check_integrity(s))
            except Exception as exc:  # noqa: BLE001
                checks.append(Check("experiment_ledger", UNKNOWN, f"check failed: {type(exc).__name__}"))
        if not fast:
            checks.append(self._safe("market_data", self.check_market_data))
        checks.append(self._safe("resources", self.check_resources))
        return checks

    @staticmethod
    def _safe(name: str, fn) -> Check:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others
            return Check(name, UNKNOWN, f"check failed: {type(exc).__name__}")   # no message: may hold SQL/paths

    def report(self, fast: bool = False) -> dict:
        checks = self.evaluate(fast)
        return {"generated_at": self.clock().isoformat(), "config_version": self.cfg.get("version"), "fast": fast,
                "overall": _worst(c.status for c in checks), "checks": {c.name: asdict(c) for c in checks}}

    def latest(self) -> dict | None:
        with self.sf() as s:
            if not self._has(s, "guardian_runs"):
                return None
            r = s.scalars(select(GuardianRunRow).order_by(GuardianRunRow.id.desc()).limit(1)).first()
            return None if r is None else {"id": r.id, "ts": str(r.ts), "source": r.source, "overall": r.overall,
                                           "checks": r.checks, "actions": r.actions}

    # ---------------------------------------------------------------- run: record, recover, alert
    def run(self, source: str = "scheduler", *, recover: bool = True, alert: bool = True) -> dict:
        rep = self.report()
        actions = self._recover(rep) if recover else []
        with self.sf.begin() as s:
            row = GuardianRunRow(ts=self.clock(), source=source[:32], config_version=int(rep["config_version"] or 0),
                                 overall=rep["overall"], checks=json.loads(json.dumps(rep["checks"], default=str)),
                                 actions=actions)
            s.add(row)
            s.flush()
            rep["run_id"] = row.id
        rep["actions"] = actions
        rep["alerts"] = self._alert(rep) if alert else 0
        return rep

    def _recover(self, rep: dict) -> list[dict]:
        """Each action is isolated: a failing action is recorded as an error and never prevents the run from being
        recorded or its alerts from being queued."""
        rc = self.cfg.get("recovery", {})
        checks, out = rep["checks"], []
        md = checks.get("market_data", {})
        if rc.get("refresh_stale_data") and md.get("status") in (WARN, CRITICAL):
            series = (md.get("facts") or {}).get("series", {})
            if any(v.get("integrity") for v in series.values()):
                # a rebuild would overwrite the evidence of a tampered/corrupt dataset: alert only
                out.append({"action": "data_refresh", "result": "skipped: dataset integrity failure (evidence kept)"})
            else:
                out.append(self._try("data_refresh", self._refresh_data,
                                     float(rc.get("refresh_min_interval_hours", 6))))
        # only a VERIFIED break halts; an unverifiable check (UNKNOWN, e.g. a transient DB error) alerts instead
        tampered = [n for n in rc.get("halt_new_orders_on", []) if checks.get(n, {}).get("status") == CRITICAL]
        if tampered:
            out.append(self._try("halt_new_orders", self._halt, tampered))
        return [a for a in out if a]

    @staticmethod
    def _try(action: str, fn, *args) -> dict | None:
        try:
            return fn(*args)
        except Exception as exc:  # noqa: BLE001 - recorded in the run's actions
            return {"action": action, "result": f"error: {type(exc).__name__}"}

    def _refresh_data(self, min_hours: float) -> dict | None:
        from ..orchestration.task_store import TaskRow, TaskStore
        now = self.clock()
        with self.sf() as s:
            active = s.scalar(select(func.count()).select_from(TaskRow).where(
                TaskRow.kind == "data_refresh", TaskRow.status.in_(("PENDING", "RUNNING"))))
        if active:
            return {"action": "data_refresh", "result": "already queued"}
        key = f"guardian:data_refresh:{int(now.timestamp() // (min_hours * 3600))}"   # at most one per window
        with self.sf() as s:
            if s.scalar(select(TaskRow.id).where(TaskRow.idempotency_key == key)):
                return {"action": "data_refresh", "result": f"rate-limited (one per {min_hours:g} h)"}
        u = load_yaml(self.config_dir / "research.yaml")["universe"]
        try:
            row = TaskStore(self.sf, clock=self.clock).enqueue(
                "data_refresh", {"symbols": u["symbols"], "timeframes": u["timeframes"]}, key)
        except IntegrityError:     # a concurrent Guardian run (scheduler + host cron) queued it first
            return {"action": "data_refresh", "result": "already queued (concurrent run)"}
        return {"action": "data_refresh", "task_id": row.id, "result": "queued"}

    def _halt(self, failed: list[str]) -> dict | None:
        scope = self._paper_scope()
        if scope is None:
            return None
        from ..risk.engine import Mode
        from ..risk.persistence import PersistentKillSwitch
        ks = PersistentKillSwitch(self.sf, scope=scope)
        if ks.mode is not Mode.NORMAL:
            return {"action": "halt_new_orders", "scope": scope, "result": f"already {ks.mode.value}"}
        ks.engage(Mode.HALT_NEW_ORDERS, "system_guardian",
                  f"tamper-evident log failed verification: {', '.join(failed)}")
        return {"action": "halt_new_orders", "scope": scope, "result": "engaged", "because": failed}

    def _alert(self, rep: dict) -> int:
        """Alerts compare with the last ALERTED status of each check (not the previous run), so a suppressed change is
        announced later instead of being lost. CRITICAL changes are announced at once; other changes (WARN,
        UNKNOWN, recovery) at most once per `min_interval_minutes` per check (no storms on a flapping value); a
        check that stays CRITICAL is re-announced once per `realert_hours`. Dedupe keys derive from the last alert,
        so concurrent runs (scheduler + host cron) queue one notification."""
        from ..notifications import NotificationRow, Notifier
        ac = self.cfg.get("alerts", {})
        realert = timedelta(hours=float(ac.get("realert_hours", 12)))
        cooldown = timedelta(minutes=float(ac.get("min_interval_minutes", 30)))
        now = self.clock()
        n = 0
        with Notifier(self.sf, self.config_dir, adapter=_NullAdapter(), env=self.notifier_env,
                      clock=self.clock) as nt:
            for name, c in rep["checks"].items():
                st = c["status"]
                with self.sf() as s:
                    last = s.scalars(select(NotificationRow).where(
                        NotificationRow.dedupe_key.like(f"guardian:{name}:%"))
                        .order_by(NotificationRow.id.desc()).limit(1)).first()
                old = last.dedupe_key.split(":")[2] if last else OK
                since = now - _aware(last.created_at) if last else None
                key = None
                if st != old:
                    if st == OK and not ac.get("notify_recovery", True):
                        continue
                    if st == CRITICAL or since is None or since >= cooldown:
                        key = f"guardian:{name}:{st}:after{last.id if last else 0}"
                elif st == CRITICAL and since is not None and since >= realert:
                    key = f"guardian:{name}:{st}:after{last.id}"
                if key is None:
                    continue
                sev = {CRITICAL: "critical", WARN: "warning", UNKNOWN: "warning", OK: "info"}[st]
                title = (f"Recovered: {name}" if st == OK else f"System Guardian {st}: {name}")
                body = f"{c['summary']}\n(previously alerted: {old}; run {rep.get('run_id')})"
                if nt.enqueue(key, sev, "operations", title, body, {"table": "guardian_runs",
                                                                    "id": rep.get("run_id")}):
                    n += 1
        return n


class _NullAdapter:
    """Queue-only: the Guardian never sends directly; `notify_dispatch` (or `aiq guardian check --notify`) does."""

    def send(self, text_: str) -> None:  # pragma: no cover - never called (dispatch is not used here)
        raise RuntimeError("queue-only adapter")
