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
    assert rep["performance"]["available"] is False or rep["performance"]["accounts"] == {}
    recs = " ".join(rep["recommended_actions"])
    for needle in ("NO TRADE", "data_refresh", "Kill switch", "stale", ">= 80% of the daily cap"):
        assert needle in recs, needle


def test_reports_are_written_once_per_closed_period(tmp_path):
    sf = _seed(tmp_path)
    b = ReportBuilder(sf.kw["bind"])
    out = tmp_path / "periodic"
    first = generate_due(b, out, NOW)
    assert all(first.values())
    assert generate_due(b, out, NOW) == {"daily": None, "weekly": None, "monthly": None}   # idempotent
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
