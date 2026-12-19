"""§6.14 System Guardian: health checks, alerts on change, bounded recovery, read-only evaluation (SQLite, no network).

All datasets and records are SYNTHETIC test fixtures (software test only), never research or trading results."""
from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest
from sqlalchemy import func, select, text

from aiq.config import REPO_ROOT
from aiq.market_data.store import OHLCV_COLUMNS, dataset_hash, processed_path
from aiq.monitoring.guardian import CRITICAL, OK, WARN, GuardianRunRow, SystemGuardian
from aiq.notifications import NotificationRow
from aiq.orchestration.task_store import TaskRow
from aiq.registry.db import Registry, make_session_factory
from tests.conftest import synthetic_ohlcv

FAKE_ENV = {"TELEGRAM_BOT_TOKEN": "123456789" + ":" + "AAFakeTokenForTestsOnly_abcdefghijk",   # SYNTHETIC
            "TELEGRAM_CHAT_ID": "-1001234567890"}
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
FREQ = {"1h": "1h", "4h": "4h", "1d": "1D"}


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def write_dataset(data_dir, sym, tf, last_close: datetime, n=50):
    """SYNTHETIC dataset whose last bar CLOSES at `last_close`."""
    step = pd.Timedelta(FREQ[tf])
    start = pd.Timestamp(last_close) - step * n
    df = synthetic_ohlcv(n=n, freq=FREQ[tf], start=start.tz_convert(None).isoformat())[OHLCV_COLUMNS]
    p = processed_path(data_dir, sym, tf)
    p.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(p)
    p.with_suffix(".manifest.json").write_text(json.dumps({"dataset_id": dataset_hash(df)}))
    return p


@pytest.fixture
def env(tmp_path):
    from aiq.schema import load_all_models
    load_all_models()
    cfg = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", cfg)
    sf = make_session_factory(f"sqlite:///{tmp_path / 'g.db'}")
    clock = Clock(NOW)
    data = tmp_path / "data"
    for sym in ("BTCUSDT", "ETHUSDT"):
        for tf in ("1h", "4h", "1d"):
            write_dataset(data, sym, tf, NOW - timedelta(hours=20))
    g = SystemGuardian(sf, cfg, data, tmp_path / "reports", clock=clock, notifier_env=FAKE_ENV)
    return {"sf": sf, "clock": clock, "g": g, "cfg": cfg, "data": data, "tmp": tmp_path}


def healthy_tasks(sf, now, kinds=None):
    """Every scheduled job succeeded recently and the scheduler ticked a minute ago; a recent backup and drill."""
    import yaml

    from aiq.dr import DrEventRow
    with sf.begin() as s:
        for kind in ("BACKUP", "DRILL"):
            s.add(DrEventRow(ts=now - timedelta(hours=2), kind=kind, status="OK", detail={}))
    sch = yaml.safe_load((REPO_ROOT / "config" / "schedules" / "default.yaml").read_text())["schedules"]
    with sf.begin() as s:
        for x in sch:
            if kinds is not None and x["kind"] not in kinds:
                continue
            t = now - timedelta(seconds=60)
            s.add(TaskRow(id=f"ok-{x['kind']}", kind=x["kind"], idempotency_key=f"schedule:{x['kind']}:1:1",
                          status="SUCCEEDED", payload={}, created_at=t, updated_at=t, not_before=t))


def statuses(rep):
    return {k: v["status"] for k, v in rep["checks"].items()}


def test_healthy_system_reports_ok_and_records_nothing_on_evaluate(env):
    healthy_tasks(env["sf"], NOW)
    rep = env["g"].report()
    st = statuses(rep)
    for name in ("database", "orchestrator", "scheduled_jobs", "task_failures", "market_data", "agents",
                 "api_budget", "experiment_ledger", "kill_switch", "notifications"):
        assert st[name] == OK, (name, rep["checks"][name])
    with env["sf"]() as s:            # evaluation is read-only: no run, no notification, no task
        assert s.scalar(select(func.count()).select_from(GuardianRunRow)) == 0
        assert s.scalar(select(func.count()).select_from(NotificationRow)) == 0
        assert s.scalar(select(func.count()).select_from(TaskRow)) == len(rep["checks"]["scheduled_jobs"]["facts"]["jobs"])


def test_stalled_scheduler_is_critical_and_jobs_are_overdue(env):
    healthy_tasks(env["sf"], NOW - timedelta(hours=3))
    st = statuses(env["g"].report())
    assert st["orchestrator"] == CRITICAL
    assert st["scheduled_jobs"] == CRITICAL          # notify_dispatch (5 min) is far beyond 6 x interval + grace
    env["clock"].t = NOW - timedelta(hours=3) + timedelta(minutes=30)
    st = statuses(env["g"].report())
    assert st["orchestrator"] == WARN                  # late, not yet stalled


def test_permanent_failures_stuck_leases_and_backlog(env):
    healthy_tasks(env["sf"], NOW)
    with env["sf"].begin() as s:
        s.add(TaskRow(id="d1", kind="paper_step", idempotency_key="d1", status="DEAD", payload={},
                      updated_at=NOW - timedelta(hours=1), created_at=NOW - timedelta(hours=2)))
        s.add(TaskRow(id="r1", kind="research_run", idempotency_key="r1", status="RUNNING", payload={},
                      lease_expires_at=NOW - timedelta(hours=1), not_before=NOW - timedelta(hours=2)))
        s.add(TaskRow(id="p1", kind="data_refresh", idempotency_key="p1", status="PENDING", payload={},
                      not_before=NOW - timedelta(hours=2)))
    c = env["g"].report()["checks"]["task_failures"]
    assert c["status"] == WARN and c["facts"]["dead_total"] == 1 and c["facts"]["stuck_running"] == 1
    assert c["facts"]["oldest_due_pending_s"] == 7200


def test_stale_and_tampered_market_data(env):
    healthy_tasks(env["sf"], NOW)
    write_dataset(env["data"], "BTCUSDT", "1d", NOW - timedelta(hours=900))     # warn 840 h, critical 1104 h
    c = env["g"].report()["checks"]["market_data"]
    assert c["status"] == WARN and c["facts"]["series"]["BTCUSDT:1d"]["status"] == WARN
    write_dataset(env["data"], "ETHUSDT", "1h", NOW - timedelta(hours=1200))
    assert env["g"].report()["checks"]["market_data"]["status"] == CRITICAL
    p = write_dataset(env["data"], "ETHUSDT", "4h", NOW - timedelta(hours=1))
    p.with_suffix(".manifest.json").write_text(json.dumps({"dataset_id": "0" * 64}))   # tampered / mismatched
    s = env["g"].report()["checks"]["market_data"]["facts"]["series"]["ETHUSDT:4h"]
    assert s["status"] == CRITICAL and "mismatch" in s["error"]


def test_stale_data_queues_one_bounded_refresh(env):
    healthy_tasks(env["sf"], NOW, kinds=set())
    write_dataset(env["data"], "BTCUSDT", "1d", NOW - timedelta(hours=900))
    a1 = env["g"].run()["actions"]
    assert a1 == [{"action": "data_refresh", "task_id": a1[0]["task_id"], "result": "queued"}]
    assert env["g"].run()["actions"][0]["result"] == "already queued"
    with env["sf"].begin() as s:
        s.execute(text("UPDATE tasks SET status='SUCCEEDED' WHERE kind='data_refresh'"))
    assert env["g"].run()["actions"][0]["result"].startswith("rate-limited")   # one per 6 h window
    env["clock"].t = NOW + timedelta(hours=7)
    assert env["g"].run()["actions"][0]["result"] == "queued"
    with env["sf"]() as s:
        assert s.scalar(select(func.count()).select_from(TaskRow).where(TaskRow.kind == "data_refresh")) == 2


def test_alerts_on_change_recovery_and_bounded_realert(env):
    healthy_tasks(env["sf"], NOW)
    g = env["g"]
    assert g.run()["alerts"] == 0                                   # all OK: silence
    healthy_tasks(env["sf"], NOW, kinds=set())
    env["clock"].t = NOW + timedelta(hours=3)                       # scheduler stops
    r = g.run(recover=False)
    assert r["alerts"] >= 2 and r["checks"]["orchestrator"]["status"] == CRITICAL
    env["clock"].t = NOW + timedelta(hours=4)
    assert g.run(recover=False)["alerts"] == 0                      # unchanged: no repeat inside realert_hours
    env["clock"].t = NOW + timedelta(hours=16)
    r = g.run(recover=False)
    with env["sf"]() as s:
        keys = [k for (k,) in s.execute(select(NotificationRow.dedupe_key).where(
            NotificationRow.dedupe_key.like("guardian:orchestrator:%")))]
    assert len(keys) == 2                                           # first alert + one re-alert after 12 h
    with env["sf"].begin() as s:                                    # scheduler resumes
        s.add(TaskRow(id="tick", kind="notify_dispatch", idempotency_key="schedule:notify_dispatch:x",
                      status="SUCCEEDED", payload={}, created_at=env["clock"].t, updated_at=env["clock"].t))
    g.run(recover=False)                                            # recovery inside the 30 min cooldown: held
    q = select(NotificationRow).where(NotificationRow.dedupe_key.like("guardian:orchestrator:OK:%"))
    with env["sf"]() as s:
        assert s.scalar(q) is None
    env["clock"].t += timedelta(minutes=31)
    with env["sf"].begin() as s:
        s.add(TaskRow(id="tick2", kind="notify_dispatch", idempotency_key="schedule:notify_dispatch:y",
                      status="SUCCEEDED", payload={}, created_at=env["clock"].t, updated_at=env["clock"].t))
    g.run(recover=False)                                            # ... and announced later, not lost
    with env["sf"]() as s:
        rec = s.scalar(q)
    assert rec is not None and rec.severity == "info" and rec.title == "Recovered: orchestrator"


def test_flapping_warning_is_rate_limited_and_unknown_is_alerted(env, monkeypatch):
    healthy_tasks(env["sf"], NOW)
    g = env["g"]
    flip = {"v": WARN}
    from aiq.monitoring.guardian import Check
    monkeypatch.setattr(SystemGuardian, "check_connectors", lambda self, s: Check("connectors", flip["v"], "x"))
    n = 0
    for i in range(6):                                              # WARN/OK every 4 minutes for 20 minutes
        env["clock"].t = NOW + timedelta(minutes=4 * i)
        flip["v"] = WARN if i % 2 == 0 else OK
        n += g.run(recover=False)["alerts"]
    with env["sf"]() as s:
        keys = [k for (k,) in s.execute(select(NotificationRow.dedupe_key))]
    assert n == 1, keys                                             # one warning, no storm
    monkeypatch.setattr(SystemGuardian, "check_connectors", lambda self, s: 1 / 0)
    env["clock"].t = NOW + timedelta(hours=2)
    g.run(recover=False)
    with env["sf"]() as s:
        assert s.scalar(select(NotificationRow).where(NotificationRow.dedupe_key.like("guardian:connectors:UNKNOWN:%")))


def test_deferred_jobs_are_alive_not_overdue(env):
    """ai_research_cycle DEFERS while the AI is paused on purpose: that is not an overdue job."""
    from aiq.orchestration.orchestrator import AgentStateRow
    healthy_tasks(env["sf"], NOW)
    with env["sf"].begin() as s:
        s.execute(text("DELETE FROM tasks WHERE kind='ai_research_cycle'"))
        s.add(AgentStateRow(agent="ai_research_cycle", status="IDLE", runs=40, failures=0, last_outcome="DEFERRED",
                            last_finished_at=NOW - timedelta(minutes=20)))
    jobs = env["g"].report()["checks"]["scheduled_jobs"]
    assert jobs["status"] == OK and jobs["facts"]["jobs"]["ai_research_cycle"]["status"] == OK


def test_integrity_failure_is_never_rebuilt_and_recovery_errors_never_drop_the_run(env, monkeypatch):
    healthy_tasks(env["sf"], NOW)
    p = write_dataset(env["data"], "BTCUSDT", "1d", NOW - timedelta(hours=1))
    p.with_suffix(".manifest.json").write_text(json.dumps({"dataset_id": "0" * 64}))
    r = env["g"].run()
    assert r["actions"] == [{"action": "data_refresh", "result": "skipped: dataset integrity failure (evidence kept)"}]
    assert "/" not in r["checks"]["market_data"]["summary"]             # no local paths in alert text
    write_dataset(env["data"], "BTCUSDT", "1d", NOW - timedelta(hours=900))   # stale, intact
    monkeypatch.setattr(SystemGuardian, "_refresh_data", lambda self, h: 1 / 0)
    r = env["g"].run()
    assert r["actions"] == [{"action": "data_refresh", "result": "error: ZeroDivisionError"}] and r["run_id"]


def test_tampered_ledger_halts_new_paper_orders_once_and_never_releases(env):
    healthy_tasks(env["sf"], NOW)
    reg = Registry(env["sf"])
    reg.record_experiment("s1", "c" * 64, "d" * 64, "dev", "backtest", {"sharpe": 0.1})
    reg.record_experiment("s1", "c" * 64, "d" * 64, "dev", "backtest", {"sharpe": 0.2})
    with env["sf"].begin() as s:                                    # raw SQL bypasses the ORM guard (SQLite)
        s.execute(text("UPDATE experiments SET payload='{\"sharpe\": 9}' WHERE seq=1"))
    r = env["g"].run()
    assert r["checks"]["experiment_ledger"]["status"] == CRITICAL
    assert {"action": "halt_new_orders", "scope": "paper:paper-default", "result": "engaged",
            "because": ["experiment_ledger"]} in r["actions"]
    r2 = env["g"].run()
    assert any(a["result"] == "already HALT_NEW_ORDERS" for a in r2["actions"])
    from aiq.risk.persistence import PersistentKillSwitch
    ks = PersistentKillSwitch(env["sf"], scope="paper:paper-default")
    assert ks.mode.value == "HALT_NEW_ORDERS" and len(ks.events()) == 1      # engaged once, never released


def test_api_budget_warns_near_a_cap_and_flags_spend_above_it(env):
    from aiq.agents.llm import UsageRow
    healthy_tasks(env["sf"], NOW)
    with env["sf"].begin() as s:
        s.add(UsageRow(agent="critic", model="m", status="ok", cost_usd=1.7, ts=NOW - timedelta(minutes=5),
                       request_hash="h" * 64))
        s.add(UsageRow(agent="critic", model="m", status="reserved", cost_usd=5.0, ts=NOW - timedelta(hours=3),
                       request_hash="r" * 64))                        # expired reservation: not counted
    c = env["g"].report()["checks"]["api_budget"]
    assert c["status"] == WARN and c["facts"]["spent_today_usd"] == pytest.approx(1.7)
    with env["sf"].begin() as s:
        s.add(UsageRow(agent="critic", model="m", status="ok", cost_usd=0.5, ts=NOW - timedelta(minutes=1),
                       request_hash="i" * 64))
    assert env["g"].report()["checks"]["api_budget"]["status"] == CRITICAL


def test_ai_status_is_read_from_records_never_re_derived(env):
    """The Guardian never calls the LLM gateway: an API or host process without the key must not record a pause."""
    from aiq.agents.llm import LLMRuntimeEventRow
    healthy_tasks(env["sf"], NOW)
    with env["sf"].begin() as s:
        s.add(LLMRuntimeEventRow(status="PAUSED_AUTH", reason="401", ts=NOW - timedelta(minutes=3)))
    c = env["g"].report()["checks"]["agents"]
    assert c["status"] == WARN and c["facts"]["ai_status"] == "PAUSED_AUTH"
    with env["sf"]() as s:
        assert s.scalar(select(func.count()).select_from(LLMRuntimeEventRow)) == 1
    import aiq.monitoring.guardian as gmod
    assert "availability(" not in open(gmod.__file__).read()


def test_kill_switch_and_missing_alert_channel_are_reported(env):
    from aiq.risk.engine import Mode
    from aiq.risk.persistence import PersistentKillSwitch
    healthy_tasks(env["sf"], NOW)
    PersistentKillSwitch(env["sf"], scope="paper:paper-default").engage(Mode.FLATTEN, "risk_guardian", "test")
    g = SystemGuardian(env["sf"], env["cfg"], env["data"], clock=env["clock"], notifier_env={})
    st = statuses(g.report())
    assert st["kill_switch"] == WARN and st["notifications"] == WARN


def test_a_crashing_check_does_not_hide_the_others(env, monkeypatch):
    healthy_tasks(env["sf"], NOW)
    monkeypatch.setattr(SystemGuardian, "check_connectors", lambda self, s: 1 / 0)
    st = statuses(env["g"].report())
    assert st["connectors"] == "UNKNOWN" and st["orchestrator"] == OK


def test_guardian_runs_are_append_only(env):
    healthy_tasks(env["sf"], NOW)
    env["g"].run()
    with env["sf"].begin() as s, pytest.raises(PermissionError):
        r = s.scalars(select(GuardianRunRow)).first()
        r.overall = "OK!"
        s.flush()


def test_guardian_never_changes_limits_thresholds_or_lifecycle():
    import aiq.monitoring.guardian as gmod
    src = open(gmod.__file__).read()
    for forbidden in ("release(", "transition(", "validation.yaml", "config/risk", "unlink(", "rmtree",
                      "live_trading_enabled", "submit"):
        assert forbidden not in src, forbidden


def test_cli_exit_code_and_history(env, monkeypatch, capsys):
    from aiq import cli
    healthy_tasks(env["sf"], NOW - timedelta(hours=5))
    monkeypatch.setenv("AIQ_DATABASE_URL", str(env["sf"].kw["bind"].url))
    monkeypatch.setenv("AIQ_CONFIG_DIR", str(env["cfg"]))
    monkeypatch.setenv("AIQ_DATA_DIR", str(env["data"]))
    monkeypatch.setenv("AIQ_REPORTS_DIR", str(env["tmp"] / "reports"))
    assert cli.main(["guardian", "check", "--no-recover"]) == 2          # stalled scheduler (real clock)
    out = json.loads(capsys.readouterr().out)
    assert out["overall"] == CRITICAL and out["run_id"] == 1
    assert cli.main(["guardian", "history"]) == 0
    hist = json.loads(capsys.readouterr().out)
    assert hist[0]["source"] == "cli" and "orchestrator" in hist[0]["not_ok"]


def test_cli_reports_an_unreachable_database_as_critical(monkeypatch, capsys, tmp_path):
    """Dead-man path: with the database down the CLI still answers (exit 2) instead of crashing."""
    from aiq import cli
    monkeypatch.setenv("AIQ_DATABASE_URL", "postgresql+psycopg://nobody:x@127.0.0.1:1/none")
    monkeypatch.setenv("AIQ_DATA_DIR", str(tmp_path))
    assert cli.main(["guardian", "check", "--notify"]) == 2
    out = json.loads(capsys.readouterr().out)
    assert out["overall"] == CRITICAL and out["delivery"] == "NO_CREDENTIAL" and "x@" not in json.dumps(out)


def test_backups_check_requires_recent_backup_and_verified_drill(env):
    from aiq.dr import DrEventRow
    healthy_tasks(env["sf"], NOW, kinds=set())
    with env["sf"].begin() as s:
        s.execute(text("DELETE FROM dr_events"))
    g = env["g"]
    assert g.report()["checks"]["backups"]["status"] == WARN                     # nothing recorded
    with env["sf"].begin() as s:
        s.add(DrEventRow(ts=NOW - timedelta(hours=3), kind="BACKUP", status="OK", detail={}))
    c = g.report()["checks"]["backups"]
    assert c["status"] == WARN and "no verified restore drill" in c["summary"]
    with env["sf"].begin() as s:
        s.add(DrEventRow(ts=NOW - timedelta(hours=2), kind="DRILL", status="OK", detail={}))
    assert g.report()["checks"]["backups"]["status"] == OK
    env["clock"].t = NOW + timedelta(hours=80)
    assert g.report()["checks"]["backups"]["status"] == CRITICAL                 # backup 83 h old
    env["clock"].t = NOW
    with env["sf"].begin() as s:
        s.add(DrEventRow(ts=NOW - timedelta(hours=1), kind="DRILL", status="FAILED",
                         detail={"problems": ["experiment_ledger_head_preserved: record 3 differs or missing"]}))
    c = g.report()["checks"]["backups"]
    assert c["status"] == CRITICAL and "FAILED" in c["summary"]


def test_backup_retention_keeps_daily_and_weekly_copies_and_never_other_files(tmp_path):
    """SYNTHETIC files: 60 daily dumps; keep 7 daily + 4 weekly, never the newest, never foreign files."""
    from aiq.dr import prune
    d = tmp_path / "bk"
    d.mkdir()
    for i in range(60):
        ts = NOW - timedelta(days=i)
        (d / f"aiq_{ts:%Y%m%dT%H%M%SZ}.dump").write_bytes(b"x")
        (d / f"aiq_{ts:%Y%m%dT%H%M%SZ}.dump.manifest.json").write_text("{}")
    (d / "notes.txt").write_text("keep me")
    (d / "aiq_manual.dump").write_bytes(b"keep")
    removed = prune(d, keep_daily=7, keep_weekly=4, now=NOW)
    left = sorted(p.name for p in d.glob("aiq_2*.dump"))
    assert len(left) <= 7 + 4 and len(left) >= 8 and f"aiq_{NOW:%Y%m%dT%H%M%SZ}.dump" in left
    assert len(removed) == 60 - len(left)
    assert (d / "notes.txt").exists() and (d / "aiq_manual.dump").exists()
    assert not any((d / (r + ".manifest.json")).exists() for r in removed)
