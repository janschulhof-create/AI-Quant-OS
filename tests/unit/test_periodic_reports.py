"""§18 periodic reports from the platform's persistent state (SYNTHETIC records, software behaviour only)."""
from datetime import UTC, datetime, timedelta

from aiq.agents.llm import LLMRuntimeEventRow, UsageRow
from aiq.monitoring.reports import ReportBuilder, generate_due, last_closed_period, parse_period, write_report
from aiq.orchestration.task_store import TaskRow
from aiq.registry.db import Base, Registry, make_session_factory
from aiq.registry.lifecycle import Actor, State
from aiq.risk.persistence import KillSwitchEventRow

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)          # Wednesday


def test_closed_periods_are_calendar_aligned():
    d, w, m = (last_closed_period(k, NOW) for k in ("daily", "weekly", "monthly"))
    assert (d.label, d.start, d.end) == ("2026-12-08", datetime(2026, 12, 8, tzinfo=UTC), datetime(2026, 12, 9, tzinfo=UTC))
    assert (w.label, w.start.weekday(), (w.end - w.start).days) == ("2026-W49", 0, 7)
    assert w.end == datetime(2026, 12, 7, tzinfo=UTC)
    assert (m.label, m.start, m.end) == ("2026-11", datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC))
    assert parse_period("weekly", "2026-W49", NOW) == w and parse_period("monthly", "2026-11", NOW) == m
    jan = last_closed_period("monthly", datetime(2027, 1, 3, tzinfo=UTC))
    assert (jan.label, jan.end) == ("2026-12", datetime(2027, 1, 1, tzinfo=UTC))


def _seed(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'r.db'}")
    Base.metadata.create_all(sf.kw["bind"])
    reg = Registry(sf)
    t_in = datetime(2026, 12, 8, 12, tzinfo=UTC)
    reg.register_strategy("s1", "trend", "rule a", "src", "why", ["w"])
    reg.transition("s1", State.SPECIFIED, Actor.RESEARCH, "spec")
    reg.transition("s1", State.IMPLEMENTED, Actor.RESEARCH, "impl")
    reg.transition("s1", State.BACKTESTED, Actor.RESEARCH, "bt")
    reg.transition("s1", State.REJECTED, Actor.CRITIC, "failed hard gates: deflated_sharpe")
    with sf.begin() as s:
        from sqlalchemy import update

        from aiq.registry.db import TransitionRow
        s.execute(update(TransitionRow).values(ts=t_in))          # place the transitions inside the period
        s.add(UsageRow(ts=t_in, agent="critic", model="claude-opus-5-5", status="ok", input_tokens=1000,
                       output_tokens=200, cost_usd=1.7, latency_ms=900, request_hash="h1", detail=""))
        s.add(UsageRow(ts=t_in - timedelta(days=3), agent="critic", model="claude-opus-5-5", status="ok",
                       input_tokens=1, output_tokens=1, cost_usd=9.0, latency_ms=1, request_hash="h2", detail=""))
        s.add(LLMRuntimeEventRow(ts=t_in, status="PAUSED_BUDGET", reason="daily cap"))
        s.add(TaskRow(id="t1", kind="data_refresh", idempotency_key="k1", payload={}, status="DEAD", attempts=3,
                      max_attempts=3, error="HTTP 403 from data host", created_at=t_in, updated_at=t_in))
        s.add(KillSwitchEventRow(scope="paper", mode="HALT_NEW_ORDERS", actor="guardian", reason="recon", ts=t_in))
    return sf


def test_daily_report_reads_real_state_and_recommends_actions(tmp_path):
    sf = _seed(tmp_path)
    b = ReportBuilder(sf.kw["bind"], {"daily_usd": 2.0, "monthly_usd": 30.0}, {"BTCUSDT": 5})
    rep = b.build(last_closed_period("daily", NOW))
    assert rep["costs"]["llm"]["total_usd"] == 1.7                # only usage inside the period
    assert rep["research"]["transitions_by_target"]["REJECTED"] == 1
    assert rep["research"]["failed_strategies"][0]["strategy_id"] == "s1"
    assert rep["operations"]["failed_tasks"][0]["kind"] == "data_refresh"
    assert len(rep["risk"]["kill_switch_events"]) == 1
    assert rep["current_health"]["kill_switch"][0]["mode"] == "HALT_NEW_ORDERS"      # health, not a period metric
    assert "kill_switch_last" not in rep["risk"] and "data_age_days" not in rep["operations"]
    assert rep["performance"]["available"] is False or rep["performance"]["accounts"] == {}
    recs = " ".join(rep["recommended_actions"])
    for needle in ("NO TRADE", "data_refresh", "Kill switch", "stale", ">= 80% of the daily cap"):
        assert needle in recs, needle


def test_reports_are_written_once_per_closed_period(tmp_path):
    sf = _seed(tmp_path)
    b = ReportBuilder(sf.kw["bind"])
    out = tmp_path / "periodic"
    first = generate_due(b, out, NOW, {"daily": 1, "weekly": 1, "monthly": 1})
    assert all(len(v) == 1 for v in first.values())
    assert generate_due(b, out, NOW, {"daily": 1, "weekly": 1, "monthly": 1}) == \
        {"daily": [], "weekly": [], "monthly": []}   # idempotent
    md = (out / "daily" / "2026-12-08.md").read_text()
    assert "## Recommended actions" in md and "s1 -> REJECTED" in md and "SIMULATED" in md
    assert (out / "daily" / "2026-12-08.json").exists()
    assert write_report(b, last_closed_period("daily", NOW), out, overwrite=True) is not None


def test_report_on_an_empty_database_does_not_invent_figures(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'e.db'}")
    rep = ReportBuilder(sf.kw["bind"]).build(last_closed_period("monthly", NOW))
    assert rep["research"]["validation_looks"] == 0
    assert rep["costs"].get("llm", {"total_usd": 0})["total_usd"] == 0
    assert rep["recommended_actions"][0].startswith("NO TRADE")


# ---- integration-review corrections (2026-12-13) -------------------------------------------------------------
import json  # noqa: E402
import threading  # noqa: E402

import pytest  # noqa: E402

from aiq.monitoring import reports as R  # noqa: E402
from aiq.portfolio.tracker import CapitalFlowRow, PortfolioSnapshotRow  # noqa: E402


def _snap(s, ts, eq, account="paper"):
    s.add(PortfolioSnapshotRow(account=account, ts=ts, equity=eq, cash=eq, positions={}, prices={}, by_strategy={}))


def test_bounded_catch_up_writes_missed_periods_oldest_first(tmp_path):
    b = ReportBuilder(_seed(tmp_path).kw["bind"])
    out = tmp_path / "periodic"
    written = generate_due(b, out, NOW, {"daily": 3, "weekly": 2, "monthly": 1})
    assert [w.rsplit("/", 1)[1] for w in written["daily"]] == ["2026-12-06.md", "2026-12-07.md", "2026-12-08.md"]
    assert len(written["weekly"]) == 2 and len(written["monthly"]) == 1
    assert not (out / "daily" / "2026-12-05.md").exists()          # older than the bound: not generated
    later = generate_due(b, out, NOW + timedelta(days=2), {"daily": 3, "weekly": 2, "monthly": 1})
    assert [w.rsplit("/", 1)[1] for w in later["daily"]] == ["2026-12-09.md", "2026-12-10.md"]


def test_crash_before_completion_marker_regenerates_and_leaves_no_torn_file(tmp_path, monkeypatch):
    b = ReportBuilder(_seed(tmp_path).kw["bind"])
    out = tmp_path / "periodic"
    per = last_closed_period("daily", NOW)
    orig = R.render_markdown
    monkeypatch.setattr(R, "render_markdown", lambda rep: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        write_report(b, per, out)
    assert not (out / "daily" / f"{per.label}.md").exists()
    assert not [f for f in (out / "daily").iterdir() if f.name.endswith(".tmp")]
    monkeypatch.setattr(R, "render_markdown", orig)
    assert write_report(b, per, out) is not None                     # retried on the next tick
    json.loads((out / "daily" / f"{per.label}.json").read_text())


def test_concurrent_writers_produce_exactly_one_report(tmp_path):
    sf = _seed(tmp_path)
    out = tmp_path / "periodic"
    per = last_closed_period("daily", NOW)
    results, errs = [], []

    def go():
        try:
            results.append(write_report(ReportBuilder(sf.kw["bind"]), per, out))
        except Exception as exc:  # noqa: BLE001
            errs.append(exc)
    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and sum(r is not None for r in results) == 1
    assert sorted(f.name for f in (out / "daily").iterdir()) == [f"{per.label}.json", f"{per.label}.md"]


def test_returns_use_the_period_boundary_and_exclude_external_flows(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'p.db'}")
    d0 = datetime(2026, 12, 8, tzinfo=UTC)
    with sf.begin() as s:
        _snap(s, d0 - timedelta(hours=1), 100_000.0)                 # before the period: the boundary value
        _snap(s, d0 + timedelta(hours=6), 101_000.0)                 # +1 % trading
        s.add(CapitalFlowRow(account="paper", ts=d0 + timedelta(hours=7), amount_usd=50_000.0, reason="deposit"))
        _snap(s, d0 + timedelta(hours=12), 151_000.0)                # deposit only, no trading P&L
        _snap(s, d0 + timedelta(hours=18), 149_490.0)                # -1 % trading
        _snap(s, d0 + timedelta(days=1, hours=1), 1.0)               # after the period: ignored
    rep = ReportBuilder(sf.kw["bind"]).build(last_closed_period("daily", NOW))
    a = rep["performance"]["accounts"]["paper"]
    assert a["starts_at_boundary"] and a["start_equity"] == 100_000.0 and a["end_equity"] == 149_490.0
    assert a["net_flows"] == 50_000.0
    assert a["return"] == pytest.approx(1.01 * 0.99 - 1)             # not +49.5 %
    assert a["max_drawdown"] == pytest.approx(-0.01)
    assert "time-weighted" in R.render_markdown(rep)


def test_market_data_freshness_is_reported_per_symbol_and_timeframe(tmp_path):
    import pandas as pd

    from aiq.config import Settings
    from aiq.market_data import store
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "research.yaml").write_text("universe: {symbols: [BTCUSDT, ETHUSDT], timeframes: [1h, 1d]}\n")
    now = datetime(2026, 12, 13, 12, tzinfo=UTC)
    frames = {("BTCUSDT", "1h"): now - timedelta(hours=2), ("BTCUSDT", "1d"): now - timedelta(days=13)}

    def fake_load(data_dir, sym, tf):
        if (sym, tf) not in frames:
            raise FileNotFoundError(f"dataset missing: {sym} {tf}")
        return pd.DataFrame({"close": [1.0]}, index=pd.DatetimeIndex([frames[(sym, tf)]])), "id"
    import unittest.mock as um
    with um.patch.object(store, "load_dataset", fake_load):
        rows = R.market_data_freshness(Settings(config_dir=cfg, data_dir=tmp_path), None, now)
    by = {(r["symbol"], r["timeframe"]): r for r in rows}
    assert set(by) == {("BTCUSDT", "1h"), ("BTCUSDT", "1d"), ("ETHUSDT", "1h"), ("ETHUSDT", "1d")}
    assert by[("BTCUSDT", "1h")]["stale"] is False and by[("BTCUSDT", "1h")]["age_hours"] == pytest.approx(1.0)
    assert by[("BTCUSDT", "1d")]["stale"] is True and by[("ETHUSDT", "1h")]["error"]
    rep = ReportBuilder(make_session_factory(f"sqlite:///{tmp_path / 'f.db'}").kw["bind"], {}, rows,
                        now_fn=lambda: now).build(last_closed_period("daily", now))
    md = R.render_markdown(rep)
    assert "BTCUSDT 1d" in " ".join(rep["recommended_actions"]) and "ETHUSDT 1h" in md and "STALE" in md
    assert md.index("## Current operational health") > md.index("## Operations")
