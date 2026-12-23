"""Owner-signed reinstatement of a suspended paper strategy (SYNTHETIC data, simulated clock: software tests only)."""
from __future__ import annotations

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from aiq.execution.paper_engine import PaperEnrollmentRow, PaperReinstatementRow
from aiq.monitoring.paper_auditor import PaperAuditor
from aiq.portfolio.replacement import ReinstatementRefused, SlotSteward, vacate_champion
from aiq.registry.db import Registry
from aiq.registry.lifecycle import Actor, State, TransitionError
from aiq.security.owner_auth import OwnerAuthError
from aiq.validation.prospective import ProspectiveValidator, advancing_clock, canonical_digest, rebuild_manifest
from tests.conftest import REPO, signed_reinstatement
from tests.integration.test_research_loop import _validated_candidate, make_env
from tests.integration.test_strategy_replacement import B, _champion, _setup
from tests.paper_support import PARAMS, SPEC, bar_close, hourly, make_paper_strategy, stack

SUSPEND_AT, BACK_AT = 340, 370


@pytest.fixture
def paper(tmp_path):
    df = hourly()
    p = stack(tmp_path, df)
    sid = make_paper_strategy(p["reg"])
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 299), -0.2)
    for i in range(300, SUSPEND_AT):
        p["engine"].step(bar_close(df, i))
    assert p["tracker"].fills(sid), "the synthetic strategy must have traded"
    return p, df, sid


def _auditor(p):
    return PaperAuditor(p["engine"], p["engine"].cfg, p["auditor"].costs)


def _suspend(p, df, sid, i):
    """What the auditor does on a hard limit: transition, enrolment status, terminated registration."""
    p["reg"].transition(sid, State.SUSPENDED, Actor.AUDITOR, "paper drawdown (test)")
    p["engine"]._set(sid, status="SUSPENDED", status_reason="paper drawdown (test)")
    pv = ProspectiveValidator(p["sf"], clock=advancing_clock(bar_close(df, i)))
    pv.terminate(pv.current(sid), "auditor suspension (test)")
    return pv


def _enrolment(p, sid):
    return next(e for e in p["engine"].enrollments() if e.strategy_id == sid)


def test_only_an_owner_signature_reinstates(paper, owner):
    p, df, sid = paper
    _suspend(p, df, sid, SUSPEND_AT)
    for actor in (Actor.CRITIC, Actor.OWNER):
        with pytest.raises(TransitionError):
            p["reg"].transition(sid, State.PAPER_TRADING, actor, "claim without a signature")
    wrong = owner.token("lifecycle.owner_transition", {"strategy_id": "other", "version_id": None,
                                                       "target": "PAPER_TRADING"})
    with pytest.raises(OwnerAuthError):
        Registry(p["sf"], verifier=owner.verifier(p["sf"])).transition(
            sid, State.PAPER_TRADING, Actor.OWNER, "token of another strategy", owner_token=wrong)
    assert p["reg"].get(sid).state == State.SUSPENDED.value


def test_reinstated_strategy_trades_again_from_zero(paper, owner):
    p, df, sid = paper
    old = _enrolment(p, sid)
    fills_before = len(p["tracker"].fills(sid))
    pv = _suspend(p, df, sid, SUSPEND_AT)
    first = pv.current(sid)
    for i in range(SUSPEND_AT, BACK_AT):
        p["engine"].step(bar_close(df, i))
    assert p["tracker"].book()["strategy_positions"].get(sid, {}).get("BTCUSDT", 0.0) == pytest.approx(0.0, abs=1e-4)
    signed_reinstatement(p["reg"], owner, sid)
    rep = p["engine"].step(bar_close(df, BACK_AT))
    assert rep["enrollments"]["reinstated"] == [sid]
    e = _enrolment(p, sid)
    assert e.status == "ACTIVE" and e.period == 2 and e.period_start >= bar_close(df, BACK_AT)
    assert (e.forward_start, e.config_hash, e.params) == (old.forward_start, old.config_hash, old.params)  # frozen
    # a new registration from zero with a smaller alpha; the terminated one keeps its verdict
    second = pv.current(sid)
    assert second.version == first.version + 1 and second.alpha_budget < first.alpha_budget
    assert pv.final_status(first) == "TERMINATED_SAFETY" and pv.final_status(second) is None
    assert second.manifest_digest == first.manifest_digest
    assert canonical_digest(rebuild_manifest(second.manifest, REPO / "config")) == second.manifest_digest
    for i in range(BACK_AT + 1, 400):
        assert p["engine"].step(bar_close(df, i))["enrollments"]["reinstated"] == []     # once per transition
    assert len(p["tracker"].fills(sid)) > fills_before + 1
    assert pv.current(sid).id == second.id
    with p["sf"]() as s:
        assert len(list(s.scalars(select(PaperReinstatementRow)))) == 1


def test_audit_judges_only_the_new_period(paper, owner):
    p, df, sid = paper
    _suspend(p, df, sid, SUSPEND_AT)
    for i in range(SUSPEND_AT, BACK_AT):
        p["engine"].step(bar_close(df, i))
    signed_reinstatement(p["reg"], owner, sid)
    p["engine"].step(bar_close(df, BACK_AT))
    aud, e = _auditor(p), _enrolment(p, sid)
    whole, new = aud._strategy_pnl(sid), aud._strategy_pnl(sid, e.period_since)
    assert whole.abs().max() > 0 and len(new) == 1 and new.iloc[0] == pytest.approx(0.0, abs=1.0)
    out = aud.audit(bar_close(df, BACK_AT))["strategies"][sid]
    assert out["action"] == "none" and out["period"] == 2 and out["paper_execution"]["fills"] <= 1
    assert out["prospective"]["status"] == "CONTINUE" and _enrolment(p, sid).status == "ACTIVE"


def test_reinstatement_waits_until_the_old_position_is_closed(paper, owner):
    p, df, sid = paper
    i = SUSPEND_AT
    while p["engine"]._held(sid, "BTCUSDT") <= 0:        # suspend while a position is open
        p["engine"].step(bar_close(df, i))
        i += 1
    pv = _suspend(p, df, sid, i)
    signed_reinstatement(p["reg"], owner, sid)
    rep = p["engine"].step(bar_close(df, i))
    assert sid in rep["enrollments"]["reinstatement_waiting"] and _enrolment(p, sid).status == "SUSPENDED"
    assert pv.current(sid).version == 1
    for j in range(i + 1, i + 6):
        rep = p["engine"].step(bar_close(df, j))
        if rep["enrollments"]["reinstated"]:
            break
    assert rep["enrollments"]["reinstated"] == [sid] and pv.current(sid).version == 2


def test_unfilled_entry_of_a_suspended_strategy_is_cancelled(tmp_path, owner):
    """Suspended with a working buy and no position: the order used to stay open forever."""
    df = hourly()
    p = stack(tmp_path, df)
    sid = make_paper_strategy(p["reg"])
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 299), -0.2)
    p["engine"].step(bar_close(df, 300))
    assert [o.side for o in p["service"].open_order_for(sid, "BTCUSDT")] == ["buy"]
    _suspend(p, df, sid, 300)
    p["engine"].step(bar_close(df, 300, eps_s=120))        # no new bar: nothing to match, only to cancel
    assert not p["service"].open_order_for(sid, "BTCUSDT") and not p["tracker"].fills(sid)
    signed_reinstatement(p["reg"], owner, sid)
    assert p["engine"].step(bar_close(df, 301))["enrollments"]["reinstated"] == [sid]


def test_reinstatement_before_any_step_still_starts_over(paper, owner):
    """Suspended and reinstated between two paper steps: the enrolment never left ACTIVE, the period is still new."""
    p, df, sid = paper
    p["reg"].transition(sid, State.SUSPENDED, Actor.RISK, "test")
    signed_reinstatement(p["reg"], owner, sid)
    for i in range(SUSPEND_AT, SUSPEND_AT + 8):
        p["engine"].step(bar_close(df, i))
    pv = ProspectiveValidator(p["sf"], clock=advancing_clock(bar_close(df, SUSPEND_AT + 8)))
    assert _enrolment(p, sid).period == 2 and pv.current(sid).version == 2
    with p["sf"]() as s:
        from aiq.validation.prospective import ProspectiveRegistrationRow
        first = s.scalar(select(ProspectiveRegistrationRow).where(ProspectiveRegistrationRow.version == 1))
    assert pv.final_status(first) == "TERMINATED_SAFETY"


def test_engine_deactivation_is_not_undone(paper):
    """A frozen-configuration mismatch suspends only the enrolment; without an owner transition it stays off."""
    p, df, sid = paper
    p["engine"]._set(sid, status="SUSPENDED", status_reason="frozen configuration mismatch (test)")
    rep = p["engine"].step(bar_close(df, SUSPEND_AT))
    assert rep["enrollments"]["reinstated"] == [] and _enrolment(p, sid).status == "SUSPENDED"


def test_crash_after_the_registration_does_not_charge_alpha_twice(paper, owner, monkeypatch):
    p, df, sid = paper
    pv = _suspend(p, df, sid, SUSPEND_AT)
    for i in range(SUSPEND_AT, BACK_AT):
        p["engine"].step(bar_close(df, i))
    signed_reinstatement(p["reg"], owner, sid)
    import aiq.execution.paper_engine as mod
    real = mod.PaperReinstatementRow
    with monkeypatch.context() as m:
        m.setattr(real, "__init__", lambda self, **kw: (_ for _ in ()).throw(RuntimeError("crash")))
        with pytest.raises(RuntimeError, match="crash"):
            p["engine"].sync_enrollments(bar_close(df, BACK_AT))
    assert pv.current(sid).version == 2 and _enrolment(p, sid).status == "SUSPENDED"
    assert p["engine"].sync_enrollments(bar_close(df, BACK_AT))["reinstated"] == [sid]
    assert pv.current(sid).version == 2


def test_postgres_reinstatement_end_to_end(pg_url, tmp_path, owner):
    df = hourly()
    p = stack(tmp_path, df, url=pg_url)
    sid = make_paper_strategy(p["reg"])
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 299), -0.2)
    p["engine"].step(bar_close(df, 300))
    pv = _suspend(p, df, sid, 300)
    signed_reinstatement(p["reg"], owner, sid)
    for i in range(301, 312):
        p["engine"].step(bar_close(df, i))
    assert _enrolment(p, sid).period == 2 and _enrolment(p, sid).status == "ACTIVE" and pv.current(sid).version == 2
    for stmt in ("UPDATE paper_reinstatements SET forward_start = now()", "DELETE FROM paper_reinstatements"):
        with pytest.raises(DBAPIError, match="append-only"), p["sf"].begin() as s:
            s.execute(text(stmt))


# ---- slot handling (steward) ---------------------------------------------------------------------------------------
@pytest.fixture
def slot_env(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    rt, loop, reg, clock, sid = _setup(env)
    spec = {"entry": "price_above_ma", "exit": "signal_off", "symbol": "BTCUSDT", "timeframe": "1d"}
    with reg.sf.begin() as s:
        s.add(PaperEnrollmentRow(strategy_id=sid, account="paper", config_hash="x", spec=spec, params={},
                                 symbol="BTCUSDT", timeframe="1d", forward_start=clock()))
    reg.transition(sid, State.SUSPENDED, Actor.AUDITOR, "test")
    vacate_champion(reg.sf, sid, "test")
    return SlotSteward(loop, env / "config", clock=clock), loop, reg, sid


def _token(owner, sid):
    return owner.token("lifecycle.owner_transition", {"strategy_id": sid, "version_id": None,
                                                      "target": "PAPER_TRADING"})


def test_steward_reinstates_into_the_free_slot(slot_env, owner):
    st, _, reg, sid = slot_env
    v = owner.verifier(reg.sf)
    with pytest.raises(OwnerAuthError):
        st.reinstate(sid, _token(owner, "other"), v, "wrong token")
    assert _champion(reg) is None and reg.get(sid).state == State.SUSPENDED.value     # the claim was released
    assert st.reinstate(sid, _token(owner, sid), v, "reviewed")["slot"] == "BTCUSDT"
    assert _champion(reg) == sid and reg.get(sid).state == State.PAPER_TRADING.value
    with pytest.raises(ReinstatementRefused, match="not SUSPENDED"):
        st.reinstate(sid, _token(owner, sid), v, "again")


def test_steward_refuses_when_the_slot_was_refilled(slot_env, owner):
    st, loop, reg, sid = slot_env
    sid_b, cand_b = _validated_candidate(reg, B, oos_sharpe=3.0)
    assert loop.offer_for_paper(cand_b)["event"] == "promoted_to_paper"
    with pytest.raises(ReinstatementRefused, match="held by"):
        st.reinstate(sid, _token(owner, sid), owner.verifier(reg.sf), "reviewed")
    assert _champion(reg) == sid_b and reg.get(sid).state == State.SUSPENDED.value


def test_cli_prints_the_required_scope(slot_env, capsys):
    from aiq.cli import main
    assert main(["reinstate", "some-strategy"]) == 2
    assert '"target": "PAPER_TRADING"' in capsys.readouterr().out
