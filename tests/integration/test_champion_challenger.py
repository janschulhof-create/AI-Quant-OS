"""Champion–Challenger forward contests (SYNTHETIC data and a stepped clock: engineering simulations, not
prospective performance evidence)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from aiq.backtesting.costs import CostModel
from aiq.market_data.store import load_dataset
from aiq.portfolio.champion_challenger import (
    ABORTED,
    CHALLENGER_WINS,
    CHAMPION_RETAINED,
    DATA_INCOMPLETE,
    INSUFFICIENT,
    NOT_DUE,
    ChampionChallenger,
    ContestDecisionRow,
    ContestRow,
)
from aiq.registry.lifecycle import Actor, State
from aiq.research.loop import ChampionRow
from aiq.research.spec import ComposedStrategy, Entry, Exit, StrategySpec
from tests.conftest import signed_reinstatement
from tests.integration.test_research_loop import Clock, _rt, _validated_candidate, _write_dataset, make_env


@pytest.fixture
def env(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch)


OPEN_AT = datetime(2024, 1, 1, 12, tzinfo=UTC)   # inside the SYNTHETIC series (2018-01-01 + 2900 days)


def _side(spec: StrategySpec, oos_sharpe: float = 1.0) -> dict:
    p = spec.default_params()
    return {"strategy_id": spec.strategy_id(), "spec": spec.structure(), "params": p,
            "config_hash": ComposedStrategy(spec, **p).config_hash(), "oos_sharpe": oos_sharpe}


def _paper(reg, spec):
    sid = spec.strategy_id()
    reg.register_strategy(sid, "composed:test", spec.describe(), "test", "synthetic test", ["synthetic"])
    for st, actor in ((State.SPECIFIED, Actor.RESEARCH), (State.IMPLEMENTED, Actor.RESEARCH),
                      (State.BACKTESTED, Actor.RESEARCH), (State.VALIDATED, Actor.CRITIC),
                      (State.PAPER_TRADING, Actor.CRITIC)):
        reg.transition(sid, st, actor, "test setup")
    return sid


def _cc(env, reg, clock, drop: tuple[str, str] | None = None):
    def bars(symbol, tf, now, lookback):
        df, _ = load_dataset(env / "data", symbol, tf)
        if drop:
            df = df[(df.index < pd.Timestamp(drop[0], tz="UTC")) | (df.index >= pd.Timestamp(drop[1], tz="UTC"))]
        return df
    return ChampionChallenger(reg, env / "config", CostModel(fee_bps=10, half_spread_bps=2, slippage_bps=3),
                              bars=bars, clock=clock, kill_switch_mode=lambda: "NORMAL")


TREND = StrategySpec(entry=Entry.price_above_ma, exit=Exit.signal_off, symbol="BTCUSDT", timeframe="1d")
RARE = StrategySpec(entry=Entry.rsi_oversold, exit=Exit.rsi_recovery, symbol="BTCUSDT", timeframe="1d")


def _contest(env, champion=RARE, challenger=TREND, drop=None):
    _write_dataset(env / "data", "BTCUSDT", "1d", seed=3, drift=0.004, vol=0.01)  # SYNTHETIC strong uptrend
    clock = Clock()
    clock.now = OPEN_AT
    rt = _rt(clock)
    reg = rt["registry"]
    _paper(reg, champion), _paper(reg, challenger)
    with reg.sf.begin() as s:
        s.add(ChampionRow(slot="BTCUSDT", strategy_id=champion.strategy_id(), oos_sharpe=1.0))
    cc = _cc(env, reg, clock, drop)
    c = cc.open("BTCUSDT", _side(champion), _side(challenger, 2.5))
    return cc, c, clock, reg


def _champion(reg):
    with reg.sf() as s:
        return s.get(ChampionRow, "BTCUSDT").strategy_id


def test_no_early_success_before_the_scheduled_date(env):
    cc, c, clock, reg = _contest(env)
    for days in (10, 45, 89):
        clock.now = OPEN_AT + timedelta(days=days)
        assert cc.evaluate(c)["status"] == NOT_DUE
    assert _champion(reg) == RARE.strategy_id()
    assert reg.get(TREND.strategy_id()).state == State.PAPER_TRADING.value


def test_better_challenger_wins_at_the_scheduled_date_and_takes_the_slot(env):
    cc, c, clock, reg = _contest(env)
    clock.now = c.scheduled_end + timedelta(days=1)
    r = cc.evaluate(c)
    assert r["status"] == CHALLENGER_WINS, r
    assert r["p_value"] < 0.05 and r["days"] >= 60
    assert _champion(reg) == TREND.strategy_id()
    assert reg.get(RARE.strategy_id()).state == State.RETIRED.value
    assert reg.get(TREND.strategy_id()).state == State.PAPER_TRADING.value   # paper only, never a live state
    # decided once: a second evaluation returns the recorded verdict, no second final row
    assert cc.evaluate(c)["status"] == CHALLENGER_WINS
    with reg.sf() as s:
        finals = [d for d in s.query(ContestDecisionRow).all() if d.final is not None]
    assert len(finals) == 1


def test_weaker_challenger_is_retired_and_champion_retained(env):
    cc, c, clock, reg = _contest(env, champion=TREND, challenger=RARE)
    clock.now = c.scheduled_end + timedelta(days=1)
    assert cc.evaluate(c)["status"] == CHAMPION_RETAINED
    assert _champion(reg) == TREND.strategy_id()
    assert reg.get(RARE.strategy_id()).state == State.RETIRED.value


def test_failed_prospective_validation_blocks_a_win(env, monkeypatch):
    cc, c, clock, reg = _contest(env)
    monkeypatch.setattr(cc, "_prospective", lambda sid: "FAIL")
    clock.now = c.scheduled_end + timedelta(days=1)
    r = cc.evaluate(c)
    assert r["status"] == CHAMPION_RETAINED and any("prospective" in u for u in r["unmet"])


def test_missing_data_waits_then_is_insufficient_never_extended(env):
    gap = ("2024-02-01", "2024-03-15")   # 43 missing days inside the window
    cc, c, clock, reg = _contest(env, drop=gap)
    clock.now = c.scheduled_end + timedelta(days=2)
    assert cc.evaluate(c)["status"] == DATA_INCOMPLETE          # within the grace period: no decision
    clock.now = c.scheduled_end + timedelta(days=20)
    r = cc.evaluate(c)
    assert r["status"] == INSUFFICIENT and r["sample_unmet"]
    assert _champion(reg) == RARE.strategy_id()                 # champion retained, challenger retired
    assert reg.get(TREND.strategy_id()).state == State.RETIRED.value


def test_early_exit_of_a_contestant_aborts_without_a_win(env):
    cc, c, clock, reg = _contest(env)
    reg.transition(TREND.strategy_id(), State.SUSPENDED, Actor.AUDITOR, "test: deterioration")
    clock.now = OPEN_AT + timedelta(days=5)
    assert cc.evaluate(c)["status"] == ABORTED
    assert _champion(reg) == RARE.strategy_id()
    assert reg.get(RARE.strategy_id()).state == State.PAPER_TRADING.value
    assert reg.get(TREND.strategy_id()).state == State.RETIRED.value   # never an orphan that could be reinstated


def test_suspended_champion_leaves_the_challenger_as_uncontested_champion(env):
    cc, c, clock, reg = _contest(env)
    reg.transition(RARE.strategy_id(), State.SUSPENDED, Actor.AUDITOR, "test: deterioration")
    clock.now = OPEN_AT + timedelta(days=5)
    r = cc.evaluate(c)
    assert r["status"] == ABORTED and "no contest win" in r["reason"]
    assert _champion(reg) == TREND.strategy_id()
    assert reg.get(RARE.strategy_id()).state == State.RETIRED.value
    with reg.sf() as s:
        assert s.get(ChampionRow, "BTCUSDT").oos_sharpe == 2.5   # the holder's own OOS Sharpe, not the old one


def test_contest_loads_the_whole_window_plus_warm_up(env):
    cc, c, clock, reg = _contest(env)
    seen = []
    inner = cc.bars
    cc.bars = lambda symbol, tf, now, lookback: seen.append(lookback) or inner(symbol, tf, now, lookback)
    clock.now = c.scheduled_end + timedelta(days=1)
    cc.evaluate(c)
    assert seen and min(seen) >= 91 + 1000


def test_no_decision_while_the_kill_switch_is_not_normal(env):
    cc, c, clock, reg = _contest(env)
    cc.kill_switch_mode = lambda: "HALT_NEW_ORDERS"
    clock.now = c.scheduled_end + timedelta(days=1)
    assert cc.evaluate(c)["status"] == "OPERATIONAL_HOLD"
    clock.now = c.scheduled_end + timedelta(days=15)
    r = cc.evaluate(c)
    assert r["status"] == INSUFFICIENT and any("kill switch" in u for u in r["sample_unmet"])
    assert _champion(reg) == RARE.strategy_id()


def test_a_verdict_interrupted_before_the_role_change_is_completed_later(env, monkeypatch):
    cc, c, clock, reg = _contest(env)
    clock.now = c.scheduled_end + timedelta(days=1)
    real_apply = cc._apply
    monkeypatch.setattr(cc, "_apply", lambda *a: (_ for _ in ()).throw(RuntimeError("crash after verdict")))
    out = cc.evaluate_due()
    assert out["evaluated"][0]["status"] == "ERROR"
    assert reg.get(RARE.strategy_id()).state == State.PAPER_TRADING.value     # verdict final, roles not yet
    monkeypatch.setattr(cc, "_apply", real_apply)
    out = cc.evaluate_due()
    assert out["evaluated"][0]["status"] == CHALLENGER_WINS
    assert _champion(reg) == TREND.strategy_id() and reg.get(RARE.strategy_id()).state == State.RETIRED.value
    assert cc.evaluate_due()["evaluated"] == []                              # applied once, nothing left


def test_persistent_evaluation_errors_end_as_insufficient_after_grace(env):
    cc, c, clock, reg = _contest(env)
    cc.bars = lambda *a: (_ for _ in ()).throw(RuntimeError("feed unavailable"))
    clock.now = c.scheduled_end + timedelta(days=1)
    assert cc.evaluate_due()["evaluated"][0]["status"] == "ERROR"
    clock.now = c.scheduled_end + timedelta(days=15)
    assert cc.evaluate_due()["evaluated"][0]["status"] == INSUFFICIENT
    assert reg.get(TREND.strategy_id()).state == State.RETIRED.value
    assert _champion(reg) == RARE.strategy_id()
    attempts = cc.contests("BTCUSDT")[0]["attempts"]
    assert [a["status"] for a in attempts] == ["ERROR", INSUFFICIENT]     # failures are ledgered too


def test_one_open_contest_per_slot_and_records_are_append_only(env):
    cc, c, clock, reg = _contest(env)
    with pytest.raises(PermissionError, match="open contest"):
        cc.open("BTCUSDT", _side(RARE), _side(TREND))
    with pytest.raises(PermissionError), reg.sf.begin() as s:
        s.get(ContestRow, c.id).scheduled_end = OPEN_AT
    clock.now = OPEN_AT + timedelta(days=1)
    cc.evaluate(c)
    with pytest.raises(PermissionError), reg.sf.begin() as s:
        s.delete(s.query(ContestDecisionRow).first())


def test_modified_configuration_voids_the_contest(env, monkeypatch):
    cc, c, clock, reg = _contest(env)
    monkeypatch.setattr(ComposedStrategy, "config_hash", lambda self: "changed")
    clock.now = c.scheduled_end + timedelta(days=1)
    out = cc.evaluate_due()
    assert out["decided"] == 1 and out["evaluated"][0]["status"] == "INVALIDATED_MODIFIED"
    assert _champion(reg) == RARE.strategy_id()                 # no win; the slot is not blocked forever
    assert reg.get(TREND.strategy_id()).state == State.RETIRED.value


def test_loop_opens_a_contest_instead_of_replacing_the_champion(env):
    _write_dataset(env / "data", "BTCUSDT", "1d", seed=3, drift=0.004, vol=0.01)  # SYNTHETIC trend
    rt = _rt(Clock())
    loop, reg = rt["loop"], rt["registry"]
    sid1, c1 = _validated_candidate(reg, TREND)
    assert loop._champion_challenger(c1)["event"] == "promoted_to_paper"
    tsmom = StrategySpec(entry=Entry.tsmom, exit=Exit.signal_off, symbol="BTCUSDT", timeframe="1d")
    sid2, c2 = _validated_candidate(reg, tsmom, oos_sharpe=3.0)
    ev = loop._champion_challenger(c2)
    assert ev["event"] == "challenger_in_contest" and ev["champion"] == sid1, ev
    assert reg.get(sid1).state == reg.get(sid2).state == State.PAPER_TRADING.value
    assert _champion(reg) == sid1                               # historical evidence alone never replaces it
    contests = loop.champion_challenger.contests("BTCUSDT")
    assert len(contests) == 1 and contests[0]["status"] == "OPEN"
    # a further challenger waits for the running contest and does not consume its holdout access
    sid3, c3 = _validated_candidate(reg, StrategySpec(entry=Entry.ma_cross, exit=Exit.signal_off, symbol="BTCUSDT",
                                                      timeframe="1d"), oos_sharpe=4.0)
    before = reg.holdout_access_count("BTCUSDT:1d")
    assert loop._champion_challenger(c3)["event"] == "contest_in_progress"
    assert reg.holdout_access_count("BTCUSDT:1d") == before


def test_loop_checks_contest_preconditions_before_the_holdout(env, monkeypatch, owner):
    _write_dataset(env / "data", "BTCUSDT", "1d", seed=3, drift=0.004, vol=0.01)  # SYNTHETIC trend
    rt = _rt(Clock())
    loop, reg = rt["loop"], rt["registry"]
    sid1, c1 = _validated_candidate(reg, TREND)
    assert loop._champion_challenger(c1)["event"] == "promoted_to_paper"
    reg.transition(sid1, State.SUSPENDED, Actor.AUDITOR, "test")       # slot still names it
    tsmom = StrategySpec(entry=Entry.tsmom, exit=Exit.signal_off, symbol="BTCUSDT", timeframe="1d")
    sid2, c2 = _validated_candidate(reg, tsmom, oos_sharpe=3.0)
    before = reg.holdout_access_count("BTCUSDT:1d")
    assert loop._champion_challenger(c2)["event"] == "champion_not_in_paper"
    signed_reinstatement(reg, owner, sid1)
    monkeypatch.setattr(loop.champion_challenger, "protocol", lambda: (_ for _ in ()).throw(ValueError("bad")))
    assert loop._champion_challenger(c2)["event"] == "contest_unavailable"
    assert reg.holdout_access_count("BTCUSDT:1d") == before            # neither consumed the holdout


def test_challenger_is_retired_if_its_contest_cannot_be_opened(env, monkeypatch):
    _write_dataset(env / "data", "BTCUSDT", "1d", seed=3, drift=0.004, vol=0.01)  # SYNTHETIC trend
    rt = _rt(Clock())
    loop, reg = rt["loop"], rt["registry"]
    sid1, c1 = _validated_candidate(reg, TREND)
    loop._champion_challenger(c1)
    tsmom = StrategySpec(entry=Entry.tsmom, exit=Exit.signal_off, symbol="BTCUSDT", timeframe="1d")
    sid2, c2 = _validated_candidate(reg, tsmom, oos_sharpe=3.0)
    monkeypatch.setattr(loop.champion_challenger, "open", lambda *a: (_ for _ in ()).throw(PermissionError("race")))
    assert loop._champion_challenger(c2)["event"] == "contest_open_failed"
    assert reg.get(sid2).state == State.RETIRED.value                 # never paper-trading outside a contest
    assert _champion(reg) == sid1


def test_non_champions_trade_with_staged_capital(env):
    from aiq.portfolio.champion_challenger import staged_strategies
    cc, c, clock, reg = _contest(env)
    syms = {RARE.strategy_id(): "BTCUSDT", TREND.strategy_id(): "BTCUSDT", "promoted-no-contest-yet": "BTCUSDT",
            "eth-first-champion": "ETHUSDT"}
    assert staged_strategies(reg.sf, syms) == {TREND.strategy_id(), "promoted-no-contest-yet"}
    clock.now = c.scheduled_end + timedelta(days=1)
    assert cc.evaluate(c)["status"] == CHALLENGER_WINS
    assert TREND.strategy_id() not in staged_strategies(reg.sf, syms)     # full budget after winning
