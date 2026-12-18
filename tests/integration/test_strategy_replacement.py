"""Automatic strategy replacement after degradation (SYNTHETIC data, test clock: engineering simulations, not
trading evidence)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from aiq.portfolio.replacement import REPLACED, VACATED, SlotSteward, vacate_champion
from aiq.registry.lifecycle import Actor, State
from aiq.research.loop import ChampionEventRow, ChampionRow
from aiq.research.spec import Entry, Exit, StrategySpec
from tests.integration.test_research_loop import Clock, _rt, _validated_candidate, _write_dataset, make_env


@pytest.fixture
def env(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch)


A = StrategySpec(entry=Entry.price_above_ma, exit=Exit.signal_off, symbol="BTCUSDT", timeframe="1d")
B = StrategySpec(entry=Entry.tsmom, exit=Exit.signal_off, symbol="BTCUSDT", timeframe="1d")
C = StrategySpec(entry=Entry.ma_cross, exit=Exit.signal_off, symbol="BTCUSDT", timeframe="1d")
E = StrategySpec(entry=Entry.tsmom, exit=Exit.signal_off, symbol="ETHUSDT", timeframe="1d")


def _setup(env):
    _write_dataset(env / "data", "BTCUSDT", "1d", seed=3, drift=0.004, vol=0.01)   # SYNTHETIC strong uptrend
    clock = Clock()
    rt = _rt(clock)
    loop, reg = rt["loop"], rt["registry"]
    sid_a, cand_a = _validated_candidate(reg, A, oos_sharpe=2.0)
    assert loop.offer_for_paper(cand_a)["event"] == "promoted_to_paper"
    return rt, loop, reg, clock, sid_a


def _champion(reg, slot="BTCUSDT"):
    with reg.sf() as s:
        row = s.get(ChampionRow, slot)
        return row and row.strategy_id


def _events(reg, event):
    with reg.sf() as s:
        return list(s.scalars(select(ChampionEventRow).where(ChampionEventRow.event == event)))


def _degrade(reg, sid):
    reg.transition(sid, State.SUSPENDED, Actor.AUDITOR, "degradation CUSUM (test)")
    return vacate_champion(reg.sf, sid, "degradation CUSUM (test)")


def test_degraded_champion_vacates_and_the_best_validated_candidate_replaces_it(env):
    rt, loop, reg, clock, sid_a = _setup(env)
    sid_b, _ = _validated_candidate(reg, B, oos_sharpe=3.0)
    sid_c, _ = _validated_candidate(reg, C, oos_sharpe=2.5)
    sid_e, _ = _validated_candidate(reg, E, oos_sharpe=9.0)     # other slot: never offered for BTCUSDT
    holdout_before = reg.holdout_access_count("BTCUSDT:1d")
    assert _degrade(reg, sid_a) == "BTCUSDT" and _champion(reg) is None
    assert vacate_champion(reg.sf, sid_a, "again") is None       # idempotent
    out = SlotSteward(loop, env / "config", clock=clock).run()
    slot = out["slots"][0]
    assert slot["result"] == "replaced" and slot["champion"] == sid_b and _champion(reg) == sid_b
    assert reg.get(sid_b).state == State.PAPER_TRADING.value
    assert reg.get(sid_c).state == State.VALIDATED.value and reg.get(sid_e).state == State.VALIDATED.value
    # the unchanged promotion path ran: gate decision and ONE ledgered holdout confirmation for the replacement
    assert reg.holdout_access_count("BTCUSDT:1d") == holdout_before + 1
    assert [e.strategy_id for e in _events(reg, VACATED)] == [sid_a]
    assert [e.strategy_id for e in _events(reg, REPLACED)] == [sid_b]
    assert all(t.to_state not in ("LIVE_CANDIDATE", "LIVE_APPROVED", "ACTIVE")
               for sid in (sid_a, sid_b, sid_c) for t in reg.history(sid))
    # nothing vacant any more -> nothing offered
    assert SlotSteward(loop, env / "config", clock=clock).run()["slots"] == []


def test_failed_holdout_moves_on_to_the_next_candidate_within_the_attempt_limit(env, monkeypatch):
    rt, loop, reg, clock, sid_a = _setup(env)
    sid_b, _ = _validated_candidate(reg, B, oos_sharpe=3.0)
    sid_c, _ = _validated_candidate(reg, C, oos_sharpe=2.5)
    _degrade(reg, sid_a)
    real = loop._champion_challenger

    def offer(c):
        if c["strategy_id"] == sid_b:   # simulate B failing its one-time holdout confirmation
            reg.transition(sid_b, State.REJECTED, Actor.CRITIC, "failed one-time holdout confirmation (test)")
            return {"event": "holdout_failed"}
        return real(c)
    monkeypatch.setattr(loop, "_champion_challenger", offer)
    slot = SlotSteward(loop, env / "config", clock=clock).run()["slots"][0]
    assert slot["result"] == "replaced" and slot["champion"] == sid_c
    assert [t["event"] for t in slot["tried"]] == ["holdout_failed", "promoted_to_paper"]


def test_no_candidate_leaves_the_slot_empty_no_trade(env):
    rt, loop, reg, clock, sid_a = _setup(env)
    _degrade(reg, sid_a)
    slot = SlotSteward(loop, env / "config", clock=clock).run()["slots"][0]
    assert slot["result"] == "no_eligible_candidate" and slot["system_output"] == "NO TRADE"
    assert _champion(reg) is None


def test_blocked_promotion_keeps_the_slot_empty(env):
    rt, loop, reg, clock, sid_a = _setup(env)
    sid_b, _ = _validated_candidate(reg, B, oos_sharpe=3.0)
    _degrade(reg, sid_a)
    loop.promotion_gate.kill_switch_mode = lambda: "HALT_NEW_ORDERS"     # gate re-checks the kill switch
    slot = SlotSteward(loop, env / "config", clock=clock).run()["slots"][0]
    assert slot["result"] == "no_candidate_passed" and slot["tried"][0]["event"] == "promotion_blocked"
    assert reg.get(sid_b).state == State.VALIDATED.value and _champion(reg) is None


def test_open_contest_decides_the_slot_not_the_steward(env):
    rt, loop, reg, clock, sid_a = _setup(env)
    sid_b, cand_b = _validated_candidate(reg, B, oos_sharpe=3.0)
    assert loop.offer_for_paper(cand_b)["event"] == "challenger_in_contest"
    sid_c, _ = _validated_candidate(reg, C, oos_sharpe=4.0)
    _degrade(reg, sid_a)
    slot = SlotSteward(loop, env / "config", clock=clock).run()["slots"][0]
    assert slot["result"] == "contest_open" and reg.get(sid_c).state == State.VALIDATED.value
    # the contest ends ABORTED (champion left paper trading): the challenger still in paper holds the slot
    cc = loop.champion_challenger
    cc.kill_switch_mode = lambda: "NORMAL"
    res = cc.evaluate_due()
    assert res["decided"] == 1 and _champion(reg) == sid_b
    assert reg.get(sid_a).state == State.RETIRED.value


def test_stale_suspensions_are_retired_and_recent_ones_kept(env):
    rt, loop, reg, clock, sid_a = _setup(env)
    _degrade(reg, sid_a)
    st = SlotSteward(loop, env / "config", clock=clock)
    assert st.run(datetime.now(UTC) + timedelta(days=5))["retired"] == []
    assert reg.get(sid_a).state == State.SUSPENDED.value
    assert st.run(datetime.now(UTC) + timedelta(days=31))["retired"] == [sid_a]
    assert reg.get(sid_a).state == State.RETIRED.value


def test_scheduled_handler_and_cli(env, capsys):
    rt, loop, reg, clock, sid_a = _setup(env)
    from aiq.cli import main
    assert "strategy_replacement" in rt["orchestrator"].handlers
    assert main(["degradation"]) == 0 and capsys.readouterr().out.strip() == "[]"
    _degrade(reg, sid_a)
    assert main(["degradation", "replace"]) == 0
    assert '"no_eligible_candidate"' in capsys.readouterr().out


def test_schedule_contains_the_replacement_task():
    import yaml

    from tests.conftest import REPO
    kinds = {s["kind"] for s in yaml.safe_load((REPO / "config/schedules/default.yaml").read_text())["schedules"]}
    assert {"paper_audit", "strategy_replacement", "champion_challenger"} <= kinds


def test_holdout_spent_candidates_are_never_offered(env):
    rt, loop, reg, clock, sid_a = _setup(env)
    sid_b, _ = _validated_candidate(reg, B, oos_sharpe=3.0)
    sid_c, _ = _validated_candidate(reg, C, oos_sharpe=2.5)
    reg.record_holdout_access("BTCUSDT:1d", sid_b, "cfg", Actor.CRITIC, "test: spent earlier")
    _degrade(reg, sid_a)
    st = SlotSteward(loop, env / "config", clock=clock)
    assert [c["strategy_id"] for c in st.candidates("BTCUSDT")] == [sid_c]
    assert st.run()["slots"][0]["champion"] == sid_c


def test_risk_and_owner_suspensions_are_never_retired(env):
    rt, loop, reg, clock, sid_a = _setup(env)
    reg.transition(sid_a, State.SUSPENDED, Actor.RISK, "kill switch / data outage (test)")
    st = SlotSteward(loop, env / "config", clock=clock)
    assert st.run(datetime.now(UTC) + timedelta(days=400))["retired"] == []
    assert reg.get(sid_a).state == State.SUSPENDED.value


def test_owner_reinstatement_gets_the_slot_back_without_a_second_strategy(env):
    rt, loop, reg, clock, sid_a = _setup(env)
    sid_b, _ = _validated_candidate(reg, B, oos_sharpe=3.0)
    _degrade(reg, sid_a)
    reg.transition(sid_a, State.PAPER_TRADING, Actor.OWNER, "owner reinstated after review (test)")
    slot = SlotSteward(loop, env / "config", clock=clock).run()["slots"][0]
    assert slot["result"] == "paper_strategy_reinstated" and _champion(reg) == sid_a
    assert reg.get(sid_b).state == State.VALIDATED.value


def test_concurrent_filler_cannot_take_an_already_claimed_slot(env, monkeypatch):
    """Two fillers of one empty slot: the second finds the slot claimed under its lock and is not promoted."""
    rt, loop, reg, clock, sid_a = _setup(env)
    sid_b, cand_b = _validated_candidate(reg, B, oos_sharpe=3.0)
    sid_c, _ = _validated_candidate(reg, C, oos_sharpe=2.5)
    _degrade(reg, sid_a)
    real_eval = loop.promotion_gate.evaluate
    calls = {"n": 0}

    def evaluate(c):     # while B is between its checks, the other filler (C) wins the slot
        d = real_eval(c)
        if c["strategy_id"] == sid_b:
            calls["n"] += 1
            if calls["n"] == 2:
                with reg.sf.begin() as s:
                    s.add(ChampionRow(slot="BTCUSDT", strategy_id=sid_c, oos_sharpe=2.5))
        return d
    monkeypatch.setattr(loop.promotion_gate, "evaluate", evaluate)
    ev = loop.offer_for_paper(cand_b)
    assert ev["event"] == "slot_filled_concurrently" and reg.get(sid_b).state == State.VALIDATED.value
    assert _champion(reg) == sid_c


def test_contest_never_hands_the_slot_to_a_suspended_winner(env):
    rt, loop, reg, clock, sid_a = _setup(env)
    sid_b, cand_b = _validated_candidate(reg, B, oos_sharpe=3.0)
    assert loop.offer_for_paper(cand_b)["event"] == "challenger_in_contest"
    cc = loop.champion_challenger
    contest = cc.open_contest("BTCUSDT")
    # the auditor suspends the champion and vacates between the decision and its application
    _degrade(reg, sid_a)
    cc._apply(contest, "CHAMPION_RETAINED", {})
    assert _champion(reg) is None
    assert reg.get(sid_b).state == State.RETIRED.value
