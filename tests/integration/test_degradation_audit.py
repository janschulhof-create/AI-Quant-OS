"""Paper auditor + degradation detector wiring (SYNTHETIC data: software test, not trading evidence)."""
from __future__ import annotations

from sqlalchemy import select

from aiq.monitoring.degradation import DegradationCheckRow
from aiq.portfolio.replacement import VACATED
from aiq.registry.lifecycle import State
from aiq.research.loop import ChampionEventRow, ChampionRow
from tests.paper_support import PARAMS, SPEC, bar_close, hourly, make_paper_strategy, stack


def _setup(tmp_path):
    df = hourly()
    p = stack(tmp_path, df)
    sid = make_paper_strategy(p["reg"])
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
    for i in range(100, 160):
        p["engine"].step(bar_close(df, i))
    with p["sf"].begin() as s:
        s.add(ChampionRow(slot="BTCUSDT", strategy_id=sid, oos_sharpe=2.0))
    return p, df, sid


def test_degraded_verdict_suspends_vacates_and_terminates_prospective(tmp_path, monkeypatch):
    p, df, sid = _setup(tmp_path)
    aud = p["auditor"]
    monkeypatch.setattr(aud.degradation, "check", lambda *a, **k: {
        "status": "DEGRADED", "reason": "degradation CUSUM 31.0 >= 30.1 (test)", "statistic": 31.0,
        "threshold": 30.1})
    r = aud.audit(bar_close(df, 159))["strategies"][sid]
    assert r["action"] == "SUSPENDED" and any("CUSUM" in x for x in r["reasons"])
    assert r["vacated_slot"] == "BTCUSDT" and p["reg"].get(sid).state == State.SUSPENDED.value
    with p["sf"]() as s:
        assert s.get(ChampionRow, "BTCUSDT") is None
        assert [e.strategy_id for e in s.scalars(select(ChampionEventRow).where(
            ChampionEventRow.event == VACATED))] == [sid]
    from aiq.validation.prospective import ProspectiveValidator
    reg = ProspectiveValidator(p["sf"]).current(sid)
    assert reg is not None
    assert "TERMINATED_SAFETY" in [d.status for d in ProspectiveValidator(p["sf"]).decisions(reg.id)]
    assert all(t.to_state != State.LIVE_CANDIDATE.value for t in p["reg"].history(sid))


def test_real_check_is_recorded_and_watch_is_announced_once(tmp_path, monkeypatch):
    p, df, sid = _setup(tmp_path)
    aud = p["auditor"]
    r = aud.audit(bar_close(df, 159))["strategies"][sid]
    # no APPROVED candidate record in this fixture -> no reference; nothing is suspended because of it
    assert r["degradation"]["status"] == "NO_REFERENCE" and r["action"] == "none"
    with p["sf"]() as s:
        assert len(list(s.scalars(select(DegradationCheckRow)))) == 1
    monkeypatch.setattr(aud.degradation, "check", lambda *a, **k: {"status": "WATCH", "statistic": 20.0,
                                                                   "threshold": 30.0})
    aud.audit(bar_close(df, 159))                                  # NO_REFERENCE -> WATCH: announced
    monkeypatch.setattr(aud.degradation, "last_status", lambda _sid: "WATCH")
    r = aud.audit(bar_close(df, 159))["strategies"][sid]           # WATCH -> WATCH: not repeated
    assert r["action"] == "none" and p["reg"].get(sid).state == State.PAPER_TRADING.value
    kinds = [e["kind"] for e in p["service"].events() if e["kind"].startswith("degradation_")]
    assert kinds == ["degradation_watch"]
