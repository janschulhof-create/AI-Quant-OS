"""Mandatory prospective validation (owner instructions 2026-12-14). All price data here are SYNTHETIC.

The tests compress months into seconds with a stepped clock. They are ENGINEERING SIMULATIONS of the protocol's
mechanics, not prospective performance of any strategy, and nothing here is evidence that a strategy works."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from sqlalchemy.exc import IntegrityError

from aiq.backtesting.costs import CostModel
from aiq.config import REPO_ROOT
from aiq.registry.db import make_session_factory
from aiq.research.spec import ComposedStrategy, Entry, Exit, StrategySpec
from aiq.strategies.base import Strategy
from aiq.validation.prospective import (
    CONTINUE,
    DATA_INCOMPLETE,
    FAIL,
    INSUFFICIENT,
    INVALIDATED,
    NOT_DUE,
    PASS,
    TERMINATED,
    ProspectiveDecisionRow,
    ProspectiveError,
    ProspectiveRegistrationRow,
    ProspectiveValidator,
    _aware,
    alpha_weight,
    canonical_digest,
    composed_manifest,
    first_bar_open_after,
    freeze_manifest,
    production_check,
    prospective_status,
)

CFG = REPO_ROOT / "config"
SPEC = StrategySpec(entry=Entry.price_above_ma, exit=Exit.signal_off, symbol="BTCUSDT", timeframe="1d")
FREEZE = datetime(2027, 1, 10, 15, 30, tzinfo=UTC)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def bars(start, days, drift, vol=0.01, seed=1, gap: tuple[int, int] | None = None, cycle: float = 0.0):
    """SYNTHETIC daily OHLCV from `start` (incl. warm-up before the prospective start). `cycle` adds a 120-day
    up/down drift cycle so a trend rule trades."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(pd.Timestamp(start).floor("D"), periods=days, freq="1D")
    wave = cycle * np.sin(2 * np.pi * np.arange(days) / 120)
    close = 100 * np.exp(np.cumsum(drift + wave + vol * rng.standard_normal(days)))
    df = pd.DataFrame({"open": np.r_[close[0], close[:-1]], "high": close * 1.01, "low": close * 0.99,
                       "close": close, "volume": 1e9, "quote_volume": 1e11}, index=idx)
    if gap:
        df = df.drop(df.index[gap[0]:gap[1]])
    return df


class FollowYesterday(Strategy):
    """Test-only causal rule: long after an up day. Paired with SYNTHETIC autocorrelated returns it has an edge."""
    name, family, rationale, known_weaknesses, source = "follow_yesterday", "test", "test", [], "test"
    default_params: dict = {}
    param_grid: dict = {}

    def _exposure(self, df):
        return (df["close"].pct_change() > 0).astype(float)


def ar_bars(start, days, phi=0.6, vol=0.01, seed=3):
    """SYNTHETIC daily bars with AR(1) returns (positive autocorrelation)."""
    rng = np.random.default_rng(seed)
    e = vol * rng.standard_normal(days)
    r = np.zeros(days)
    for i in range(1, days):
        r[i] = phi * r[i - 1] + e[i]
    idx = pd.date_range(pd.Timestamp(start).floor("D"), periods=days, freq="1D")
    close = 100 * np.exp(np.cumsum(r))
    return pd.DataFrame({"open": np.r_[close[0], close[:-1]], "high": close * 1.01, "low": close * 0.99,
                         "close": close, "volume": 1e9, "quote_volume": 1e11}, index=idx)


@pytest.fixture
def env(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'p.db'}")
    clock = Clock(FREEZE)
    strat = ComposedStrategy(SPEC, **SPEC.default_params())
    man = composed_manifest(SPEC.strategy_id(), SPEC.model_dump(mode="json"), strat.params, CFG)
    return sf, clock, ProspectiveValidator(sf, clock=clock), strat, man


def _df(drift, seed=1, gap=None):
    # 300 warm-up days before the freeze, then 400 days after it
    return bars(FREEZE - timedelta(days=300), 700, drift, seed=seed, gap=gap)


def simulate_daily(pv, clock, reg, df, until):
    """ENGINEERING SIMULATION (accelerated): step the clock one day at a time and let the platform observe the bars
    that have closed by then, as the daily auditor does. Gives timely ingestion timestamps for synthetic bars."""
    while clock.t < until:
        clock.t = min(until, clock.t + timedelta(days=1))
        pv.observe(reg, df)


class NoTrade(Strategy):
    """Test-only: never takes a position (NO TRADE)."""
    name, family, rationale, known_weaknesses, source = "no_trade", "test", "test", [], "test"
    default_params: dict = {}
    param_grid: dict = {}

    def _exposure(self, df):
        return pd.Series(0.0, index=df.index)


VDD = -0.30      # validation-period max drawdown frozen with the candidate (SYNTHETIC)
EDGE = ar_bars(FREEZE - timedelta(days=300), 700)       # SYNTHETIC autocorrelated returns: FollowYesterday has an edge


def test_observations_start_at_the_first_bar_opening_strictly_after_the_freeze(env):
    sf, clock, pv, _, man = env
    reg = pv.register(man)
    assert reg.frozen_at.replace(tzinfo=UTC) == FREEZE           # the registration clock, never a caller value
    assert reg.start.replace(tzinfo=UTC) == datetime(2027, 1, 11, tzinfo=UTC)
    assert first_bar_open_after(datetime(2027, 1, 11, tzinfo=UTC), "1d") == datetime(2027, 1, 12, tzinfo=UTC)
    assert pv.register(man).id == reg.id                         # same manifest: idempotent, no new version
    sched = reg.manifest["_schedule"]                            # scheduled dates are frozen with the protocol
    assert sched["start"].startswith("2027-01-11") and sched["scheduled_end"].startswith("2028-01-11")
    assert len(sched["look_window_ends"]) == 3


def test_no_decision_before_a_pre_registered_window_closes_but_the_attempt_is_recorded(env):
    sf, clock, pv, strat, man = env
    reg = pv.register(man)
    clock.t = FREEZE + timedelta(days=60)
    out = pv.evaluate(reg, strat, _df(0.004), CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert out["status"] == CONTINUE and out["evaluated"] == [] and out["next_look"]["look"] == 0
    assert pv.decisions(reg.id) == []
    assert [a.status for a in pv.attempts(reg.id)] == [NOT_DUE]   # persistent record of every attempt


def test_a_profitable_strategy_cannot_pass_before_its_scheduled_evaluation(env):
    sf, clock, pv, _, man = env
    reg = pv.register(man)
    start = reg.start.replace(tzinfo=UTC)
    end0, end1 = start + timedelta(days=90), start + timedelta(days=180)
    simulate_daily(pv, clock, reg, EDGE, end0 - timedelta(hours=1))
    out = pv.evaluate(reg, FollowYesterday(), EDGE, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert out["status"] == CONTINUE and out["evaluated"] == []   # strongly profitable, but the window is open
    assert pv.final_status(reg) is None and pv.production_eligible(SPEC.strategy_id(), man)[0] is False
    # first look: very profitable (synthetic), but the autocorrelation-adjusted sample is below the minimum
    simulate_daily(pv, clock, reg, EDGE, end0 + timedelta(hours=1))
    out = pv.evaluate(reg, FollowYesterday(), EDGE, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    look0 = out["evaluated"][0]
    assert out["status"] == CONTINUE and look0["metrics"]["net_return"] > 0.1
    assert any("effective sample" in m for m in look0["sample_unmet"]), look0
    simulate_daily(pv, clock, reg, EDGE, end1 - timedelta(hours=1))
    out = pv.evaluate(reg, FollowYesterday(), EDGE, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert out["status"] == CONTINUE
    simulate_daily(pv, clock, reg, EDGE, end1 + timedelta(hours=1))
    out = pv.evaluate(reg, FollowYesterday(), EDGE, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert out["status"] == PASS and out["evaluated"][0]["look"] == 1, out["evaluated"]
    assert out["evaluated"][0]["ingestion"]["late"] == 0
    assert out["evidence_kind"] == "prospective_theoretical_post_freeze" and out["simulated_execution"] is True
    assert [a.status for a in pv.attempts(reg.id)].count(NOT_DUE) == 2


def test_elapsed_time_alone_is_insufficient(env):
    """A year passes and every look's window closes, but a NO TRADE strategy produces no evidence."""
    sf, clock, pv, _, man = env
    reg = pv.register(man)
    simulate_daily(pv, clock, reg, EDGE, FREEZE + timedelta(days=400))
    out = pv.evaluate(reg, NoTrade(), EDGE, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert [d["status"] for d in out["evaluated"]] == [CONTINUE, CONTINUE, INSUFFICIENT]
    assert out["status"] == INSUFFICIENT and "trades" in " ".join(out["evaluated"][-1]["sample_unmet"])
    assert pv.production_eligible(SPEC.strategy_id(), man)[0] is False


def test_insufficient_observations_prevent_approval_even_with_a_strong_edge(env):
    """ENGINEERING protocol variant (min_bars 1d = 1000 > 365 days): the sample requirement can't be met."""
    sf, clock, pv, _, man = env
    strict = {**man, "protocol": {**man["protocol"], "min_bars": {**man["protocol"]["min_bars"], "1d": 1000}}}
    reg = pv.register(strict)
    simulate_daily(pv, clock, reg, EDGE, FREEZE + timedelta(days=400))
    out = pv.evaluate(reg, FollowYesterday(), EDGE, CostModel(), running_manifest=strict, validation_max_drawdown=VDD)
    assert PASS not in [d["status"] for d in out["evaluated"]]
    assert out["status"] == INSUFFICIENT and out["evaluated"][-1]["unmet"] == []   # profitable, yet not approved


def test_strong_prospective_edge_passes_and_a_look_is_never_reevaluated(env):
    sf, clock, pv, strat, man = env
    reg = pv.register(man)
    simulate_daily(pv, clock, reg, EDGE, FREEZE + timedelta(days=400))
    out = pv.evaluate(reg, FollowYesterday(), EDGE, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert out["status"] == PASS, out["evaluated"]
    first = out["evaluated"][0]
    assert first["alpha"] == pytest.approx(0.05 * alpha_weight(1, man["protocol"]) / 3)   # 1st registration, 3 looks
    assert first["effective_n"] <= first["bars"]
    again = pv.evaluate(reg, strat, _df(-0.01), CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert again["status"] == PASS and again["decided"] is True    # decided looks are final
    assert prospective_status(sf(), SPEC.strategy_id()) == PASS
    ok, why = pv.production_eligible(SPEC.strategy_id(), man)
    assert not ok and "engineering simulation" in why             # a stepped clock is never production evidence


def test_retrospective_ingestion_is_not_prospective_evidence(env):
    """The same profitable bars, first seen by the platform only a year later (backfill), can never pass."""
    sf, clock, pv, _, man = env
    reg = pv.register(man)
    clock.t = FREEZE + timedelta(days=400)                        # no daily observation: everything arrives late
    out = pv.evaluate(reg, FollowYesterday(), EDGE, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert PASS not in [d["status"] for d in out["evaluated"]]
    assert out["status"] == INSUFFICIENT
    assert all(d["ingestion"]["late"] == d["ingestion"]["observed"] > 0 for d in out["evaluated"])


def test_each_look_uses_exactly_its_window_so_evaluation_time_cannot_be_chosen(tmp_path):
    """Evaluating right after the window end or 200 days later gives the same decision (no optional stopping)."""
    results = []
    for i, late in enumerate((1, 200)):
        sf = make_session_factory(f"sqlite:///{tmp_path / f'w{i}.db'}")
        clock = Clock(FREEZE)
        pv = ProspectiveValidator(sf, clock=clock)
        strat = ComposedStrategy(SPEC, **SPEC.default_params())
        man = composed_manifest(SPEC.strategy_id(), SPEC.model_dump(mode="json"), strat.params, CFG)
        reg = pv.register(man)
        df = _df(0.0005, seed=5)
        simulate_daily(pv, clock, reg, df, reg.start.replace(tzinfo=UTC) + timedelta(days=90 + late))
        out = pv.evaluate(reg, strat, df, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
        results.append(out["evaluated"][0])
    assert results[0]["window"] == results[1]["window"]
    assert results[0]["metrics"] == results[1]["metrics"] and results[0]["status"] == results[1]["status"]


def test_noise_continues_at_interim_looks_and_fails_at_the_last(env):
    sf, clock, pv, strat, man = env
    reg = pv.register(man)
    df = bars(FREEZE - timedelta(days=300), 1000, 0.0, vol=0.02, seed=11)
    simulate_daily(pv, clock, reg, df, FREEZE + timedelta(days=200))
    out = pv.evaluate(reg, strat, df, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert out["status"] in (CONTINUE, FAIL, INSUFFICIENT)
    if out["status"] == CONTINUE:
        simulate_daily(pv, clock, reg, df, FREEZE + timedelta(days=400))
        out = pv.evaluate(reg, strat, df, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
        assert out["status"] in (FAIL, INSUFFICIENT)
    assert pv.production_eligible(SPEC.strategy_id(), man)[0] is False


def test_drawdown_breach_is_a_binding_failure_at_any_look(env):
    sf, clock, pv, strat, man = env
    reg = pv.register(man)
    simulate_daily(pv, clock, reg, _df(0.006), FREEZE + timedelta(days=120))
    out = pv.evaluate(reg, strat, _df(0.006), CostModel(), running_manifest=man, validation_max_drawdown=-1e-4)
    assert out["status"] == FAIL and out["evaluated"][0]["risk_failures"]


def test_early_risk_suspension_can_never_produce_a_pass(env):
    """Terminated for safety while the (synthetic) returns are excellent: the verdict stays TERMINATED_SAFETY."""
    sf, clock, pv, _, man = env
    reg = pv.register(man)
    simulate_daily(pv, clock, reg, EDGE, FREEZE + timedelta(days=50))
    pv.terminate(reg, "auditor suspension: data integrity incident")
    simulate_daily(pv, clock, reg, EDGE, FREEZE + timedelta(days=400))
    out = pv.evaluate(reg, FollowYesterday(), EDGE, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert out["status"] == TERMINATED and out["decided"] is True
    assert [d.status for d in pv.decisions(reg.id)] == [TERMINATED]
    assert pv.production_eligible(SPEC.strategy_id(), man)[0] is False
    pv.terminate(reg, "again")                                    # idempotent; a final verdict is never replaced
    assert len(pv.decisions(reg.id)) == 1


def test_missing_bars_never_decide_and_do_not_consume_the_look(env):
    sf, clock, pv, strat, man = env
    reg = pv.register(man)
    gappy = _df(0.006, gap=(320, 325))
    simulate_daily(pv, clock, reg, gappy, FREEZE + timedelta(days=100))
    out = pv.evaluate(reg, strat, gappy, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert out["status"] == DATA_INCOMPLETE
    assert all(d.look is None for d in pv.decisions(reg.id))
    out = pv.evaluate(reg, strat, _df(0.006), CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert out["evaluated"][0]["look"] == 0 and out["evaluated"][0]["status"] != DATA_INCOMPLETE
    # the five bars that were missing arrived late: reported, never silently treated as timely
    assert out["evaluated"][0]["ingestion"]["late"] == 5


def test_parameter_change_invalidates_and_restarts_from_zero(env):
    sf, clock, pv, strat, man = env
    reg = pv.register(man)
    clock.t = FREEZE + timedelta(days=30)
    changed = {**man, "params": {**man["params"], "e_n": 999}}
    assert pv.verify_unchanged(reg, changed) is False
    assert pv.final_status(reg) == INVALIDATED
    new = pv.register(changed)
    assert new.version == 2 and new.start.replace(tzinfo=UTC) > reg.start.replace(tzinfo=UTC)
    assert pv.decisions(new.id) == []
    assert pv.production_eligible(SPEC.strategy_id(), man)[0] is False       # old manifest no longer current
    out = pv.evaluate(reg, strat, _df(0.006), CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert out["status"] == INVALIDATED


def test_model_artifact_change_invalidates_the_protocol(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'ml.db'}")
    clock = Clock(FREEZE)
    pv = ProspectiveValidator(sf, clock=clock)
    kw = dict(strategy_id="ml:gbm_btc_1d", kind="ml", timeframe="1d", code_digest="c" * 64,
              features={"symbol": "BTCUSDT", "lags": [1, 2, 3]}, params={"threshold": 0.55}, config_dir=CFG)
    man = freeze_manifest(**kw, model_artifacts={"model.joblib": "a" * 64})
    retrained = freeze_manifest(**kw, model_artifacts={"model.joblib": "b" * 64})
    assert man["strategy_version"] != retrained["strategy_version"]
    reg = pv.register(man)
    clock.t = FREEZE + timedelta(days=10)
    assert pv.verify_unchanged(reg, retrained) is False and pv.final_status(reg) == INVALIDATED
    new = pv.register(retrained)
    assert new.version == 2
    invalidation = [d for d in pv.decisions(reg.id) if d.status == INVALIDATED][0]
    assert pv.production_eligible("ml:gbm_btc_1d", man)[0] is False
    assert pv.production_eligible("ml:gbm_btc_1d", retrained)[0] is False        # new version starts from zero
    assert invalidation.detail["reason"]


def test_running_configuration_differing_from_the_manifest_is_caught_at_evaluation(env):
    sf, clock, pv, strat, man = env
    reg = pv.register(man)
    clock.t = FREEZE + timedelta(days=400)
    out = pv.evaluate(reg, strat, _df(0.006), CostModel(), running_manifest={**man, "code_digest": "x" * 64},
                      validation_max_drawdown=VDD)
    assert out["status"] == INVALIDATED


def test_alpha_is_shared_by_every_registration_opened(env):
    """Error spending over candidates: each registration's alpha is fixed when it is opened, from a sequence
    summing to family_alpha (valid for adaptive, repeated experimentation, restarts included)."""
    sf, clock, pv, strat, man = env
    for i in range(4):   # other candidates, deterministic and AI, frozen earlier
        pv.register({**man, "strategy_id": f"other:{i}", "kind": "ai" if i % 2 else "deterministic"})
    reg = pv.register(man)
    simulate_daily(pv, clock, reg, EDGE, FREEZE + timedelta(days=100))
    out = pv.evaluate(reg, FollowYesterday(), EDGE, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert out["evaluated"][0]["alpha"] == pytest.approx(0.05 * alpha_weight(5, man["protocol"]) / 3)
    assert out["evaluated"][0]["family_index"] == 5
    # fixed at registration: later registrations don't change it; total budget over all registrations <= 0.05
    for i in range(20):
        pv.register({**man, "strategy_id": f"late:{i}"})
    assert pv.current(SPEC.strategy_id()).alpha_budget == pytest.approx(0.05 * alpha_weight(5, man["protocol"]))
    assert sum(alpha_weight(i, man["protocol"]) for i in range(1, 200_000)) < 1.0


def test_concurrent_evaluators_preserve_a_single_decision_per_look(env):
    """Two validator processes (separate instances, same database) race for the same look and observations."""
    sf, clock, pv, _, man = env
    other = ProspectiveValidator(sf, clock=clock)
    reg = pv.register(man)
    assert other.register(man).id == reg.id
    simulate_daily(pv, clock, reg, EDGE, FREEZE + timedelta(days=100))
    assert other.observe(reg, EDGE) == 0                       # first-seen timestamps are never overwritten
    first = pv.evaluate(reg, FollowYesterday(), EDGE, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    # the loser of the race reaches the insert for the same look: the unique constraint keeps the winner's verdict
    start = pd.Timestamp(reg.start.replace(tzinfo=UTC))
    lost = other._decide_look(reg, 0, 3, start, start + pd.Timedelta(days=90), NoTrade(), EDGE, CostModel(),
                              man["acceptance"], man["protocol"], VDD, clock.t)
    assert lost["concurrent"] is True and lost["status"] == first["evaluated"][0]["status"]
    assert [d.look for d in pv.decisions(reg.id)] == [0]
    # registrations are serialised by a named lock; a duplicate version is also refused by the unique constraint
    with pytest.raises(IntegrityError), sf.begin() as s:
        s.add(ProspectiveRegistrationRow(strategy_id=reg.strategy_id, version=reg.version, kind="deterministic",
                                         timeframe="1d", manifest={}, manifest_digest="x", protocol_version=1,
                                         frozen_at=clock.t, start=clock.t, recorded_at=clock.t, family_index=99,
                                         alpha_budget=0.0, clock_simulated=True))
    with sf() as s:
        assert s.query(ProspectiveRegistrationRow).count() == 1


def test_restart_recovery_preserves_the_frozen_state(tmp_path):
    db = f"sqlite:///{tmp_path / 'restart.db'}"
    clock = Clock(FREEZE)
    strat = ComposedStrategy(SPEC, **SPEC.default_params())
    man = composed_manifest(SPEC.strategy_id(), SPEC.model_dump(mode="json"), strat.params, CFG)
    pv = ProspectiveValidator(make_session_factory(db), clock=clock)
    reg = pv.register(man)
    simulate_daily(pv, clock, reg, EDGE, FREEZE + timedelta(days=60))
    observed = len(EDGE[(EDGE.index >= pd.Timestamp(reg.start.replace(tzinfo=UTC)))
                        & (EDGE.index + pd.Timedelta(days=1) <= pd.Timestamp(clock.t))])
    del pv                                                       # process restart: new engine, new validator
    clock.t += timedelta(hours=6)
    pv2 = ProspectiveValidator(make_session_factory(db), clock=clock)
    again = pv2.register(man)                                    # re-registration after restart is idempotent
    assert again.id == reg.id and again.manifest_digest == reg.manifest_digest
    assert _aware(again.start) == _aware(reg.start) and _aware(again.frozen_at) == _aware(reg.frozen_at)
    assert again.manifest["_schedule"] == reg.manifest["_schedule"]
    assert canonical_digest({k: v for k, v in again.manifest.items() if k != "_schedule"}) == again.manifest_digest
    simulate_daily(pv2, clock, again, EDGE, FREEZE + timedelta(days=190))
    out = pv2.evaluate(again, FollowYesterday(), EDGE, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert out["evaluated"][0]["ingestion"]["late"] == 0 and observed > 0
    assert out["status"] == PASS and [d.look for d in pv2.decisions(again.id)] == [0, 1]


def test_a_terminal_failure_is_never_replaced_by_editing_the_configuration(env):
    """Review C1: after a FAIL, a tiny config change must not turn the verdict into a restart."""
    sf, clock, pv, strat, man = env
    reg = pv.register(man)
    simulate_daily(pv, clock, reg, _df(0.006), FREEZE + timedelta(days=120))
    out = pv.evaluate(reg, strat, _df(0.006), CostModel(), running_manifest=man, validation_max_drawdown=-1e-4)
    assert out["status"] == FAIL
    tweaked = {**man, "params": {**man["params"], "e_n": man["params"].get("e_n", 1) + 1e-7}}
    assert pv.verify_unchanged(reg, tweaked) is False
    assert pv.final_status(reg) == FAIL and INVALIDATED not in [d.status for d in pv.decisions(reg.id)]
    out = pv.evaluate(reg, strat, _df(0.006), CostModel(), running_manifest=tweaked, validation_max_drawdown=VDD)
    assert out["status"] == FAIL
    new = pv.register(tweaked)                    # a new version is a new, separately charged test ...
    assert new.version == 2 and new.previous_registration_id == reg.id
    assert new.alpha_budget < reg.alpha_budget    # ... with a smaller alpha; the FAIL stays on version 1
    assert pv.final_status(reg) == FAIL


def test_a_safety_termination_dominates_a_pass_and_a_late_pass_cannot_override_it(env):
    """Review H2: TERMINATED_SAFETY wins over a PASS recorded before or racing after it."""
    sf, clock, pv, _, man = env
    reg = pv.register(man)
    simulate_daily(pv, clock, reg, EDGE, FREEZE + timedelta(days=200))
    assert pv.evaluate(reg, FollowYesterday(), EDGE, CostModel(), running_manifest=man,
                       validation_max_drawdown=VDD)["status"] == PASS
    pv.terminate(reg, "auditor suspension after the PASS")
    assert pv.final_status(reg) == TERMINATED and prospective_status(sf(), SPEC.strategy_id()) == TERMINATED
    # race: an evaluator that loaded the registration before the termination tries to record a look decision
    reg2 = pv.register({**man, "strategy_id": "race"})
    simulate_daily(pv, clock, reg2, EDGE, clock.t + timedelta(days=200))
    pv.terminate(reg2, "suspended")
    start = pd.Timestamp(reg2.start.replace(tzinfo=UTC))
    late = pv._decide_look(reg2, 1, 3, start, start + pd.Timedelta(days=180), FollowYesterday(), EDGE, CostModel(),
                           man["acceptance"], man["protocol"], VDD, clock.t)
    assert late["status"] == TERMINATED and pv.final_status(reg2) == TERMINATED
    assert [d.look for d in pv.decisions(reg2.id) if d.look is not None] == []


def test_the_lifecycle_gate_is_bound_to_the_promoted_registry_version(tmp_path):
    """Review H3: a PASS of one configuration does not admit another version of the same strategy."""
    from aiq.registry.db import Registry, TransitionError
    from aiq.registry.lifecycle import Actor, State
    from tests.prospective_support import record_prospective_pass
    sf = make_session_factory(f"sqlite:///{tmp_path / 'g.db'}")
    reg = Registry(sf)
    reg.register_strategy("s1", "composed:test", "d", "test", "synthetic test", ["synthetic"])
    v1 = reg.add_version("s1", "code", "cfg-A", {})
    v2 = reg.add_version("s1", "code", "cfg-B", {})
    for st, actor in ((State.SPECIFIED, Actor.RESEARCH), (State.IMPLEMENTED, Actor.RESEARCH),
                      (State.BACKTESTED, Actor.RESEARCH), (State.VALIDATED, Actor.CRITIC),
                      (State.PAPER_TRADING, Actor.CRITIC)):
        reg.transition("s1", st, actor, "test setup", version_id=v2)
    record_prospective_pass(sf, "s1", config_hash="cfg-A")      # SYNTHETIC fixture: PASS of configuration A
    with pytest.raises(TransitionError, match="another configuration"):
        reg.transition("s1", State.LIVE_CANDIDATE, Actor.AUDITOR, "promote B", version_id=v2)
    with pytest.raises(TransitionError, match="registry version"):
        reg.transition("s1", State.LIVE_CANDIDATE, Actor.AUDITOR, "no version")
    reg.transition("s1", State.LIVE_CANDIDATE, Actor.AUDITOR, "promote A", version_id=v1)
    with sf() as s:
        assert production_check(s, "s1", config_hash="cfg-A")[0] is True


def test_bars_revised_after_first_observation_block_a_pass(env):
    """Review M2: the observed data are frozen by content digest; a later revision is reported and blocks a PASS."""
    sf, clock, pv, _, man = env
    reg = pv.register(man)
    simulate_daily(pv, clock, reg, EDGE, FREEZE + timedelta(days=200))
    revised = EDGE.copy()
    mask = (revised.index >= pd.Timestamp(reg.start.replace(tzinfo=UTC))) & \
        (revised.index < pd.Timestamp(reg.start.replace(tzinfo=UTC)) + pd.Timedelta(days=10))
    revised.loc[mask, "close"] *= 1.05
    out = pv.evaluate(reg, FollowYesterday(), revised, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert PASS not in [d["status"] for d in out["evaluated"]]
    assert out["evaluated"][0]["ingestion"]["revised_after_first_seen"] == 10


def test_incomplete_data_cannot_postpone_a_look_beyond_the_grace_period(env):
    """Review M3: missing data past the scheduled date + grace decide the look; the window is never extended."""
    sf, clock, pv, strat, man = env
    reg = pv.register(man)
    gappy = _df(0.006, gap=(320, 325))
    simulate_daily(pv, clock, reg, gappy, FREEZE + timedelta(days=400))
    out = pv.evaluate(reg, strat, gappy, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert [d["status"] for d in out["evaluated"]] == [CONTINUE, DATA_INCOMPLETE] or out["status"] in (
        INSUFFICIENT, FAIL, CONTINUE)
    assert all("still incomplete" in " ".join(d.get("sample_unmet", [])) for d in out["evaluated"][:1])


def test_unknown_validation_drawdown_blocks_a_pass(env):
    """Review M4: without the frozen validation drawdown the binding risk criterion can't be checked: no PASS."""
    sf, clock, pv, _, man = env
    reg = pv.register(man)
    simulate_daily(pv, clock, reg, EDGE, FREEZE + timedelta(days=400))
    out = pv.evaluate(reg, FollowYesterday(), EDGE, CostModel(), running_manifest=man)
    assert PASS not in [d["status"] for d in out["evaluated"]] and out["status"] == INSUFFICIENT


def test_records_from_a_simulated_clock_are_never_production_evidence(tmp_path):
    """Review M1: a caller-supplied clock away from wall-clock time can't write into a genuine registration, and
    a registration made under a simulated clock is never production evidence."""
    sf = make_session_factory(f"sqlite:///{tmp_path / 'c.db'}")
    real = ProspectiveValidator(sf)
    strat = ComposedStrategy(SPEC, **SPEC.default_params())
    man = composed_manifest(SPEC.strategy_id(), SPEC.model_dump(mode="json"), strat.params, CFG)
    reg = real.register(man)
    assert reg.clock_simulated is False
    replay = ProspectiveValidator(sf, clock=Clock(datetime.now(UTC) + timedelta(days=200)))
    bars_ = ar_bars(datetime.now(UTC) - timedelta(days=10), 220)
    with pytest.raises(ProspectiveError, match="simulated clock"):
        replay.observe(reg, bars_)
    with pytest.raises(ProspectiveError, match="simulated clock"):
        replay.evaluate(reg, FollowYesterday(), bars_, CostModel(), running_manifest=man, validation_max_drawdown=VDD)
    assert replay.verify_unchanged(reg, {**man, "params": {}}) is False and real.decisions(reg.id) == []
    sim = replay.register({**man, "strategy_id": "sim"})
    assert sim.clock_simulated is True
    with sf() as s:
        assert production_check(s, "sim")[0] is False


def test_an_advancing_clock_keeps_a_long_real_run_genuine():
    """Review 2/M3: the auditor's clock starts at the run's `now` and advances with wall-clock time."""
    from aiq.validation.prospective import advancing_clock
    real = advancing_clock(datetime.now(UTC))
    assert abs(real() - datetime.now(UTC)) < timedelta(seconds=5)
    sim = advancing_clock(FREEZE)
    assert abs(sim() - FREEZE) < timedelta(seconds=5)


def test_a_pass_is_stale_after_the_risk_policy_or_evaluation_configuration_changes(tmp_path):
    """Review 2/H2: the gate rebuilds the manifest from the CURRENT configuration; any change needs a new version."""
    import shutil

    from tests.prospective_support import record_prospective_pass
    cfg = tmp_path / "config"
    shutil.copytree(CFG, cfg)
    sf = make_session_factory(f"sqlite:///{tmp_path / 's.db'}")
    record_prospective_pass(sf, "s1", config_hash="cfg-A")            # SYNTHETIC fixture, frozen with repo config
    with sf() as s:
        assert production_check(s, "s1", config_hash="cfg-A", config_dir=cfg)[0] is True
    risk = sorted((cfg / "risk").glob("*.yaml"))[0]
    risk.write_text(risk.read_text() + "\n# edited\n")
    with sf() as s:
        ok, why = production_check(s, "s1", config_hash="cfg-A", config_dir=cfg)
    assert not ok and "changed since the prospective registration" in why


def test_error_spending_parameters_cannot_change_within_the_family(env):
    sf, clock, pv, _, man = env
    pv.register(man)
    other = {**man, "strategy_id": "x", "protocol": {**man["protocol"], "alpha_spending": {"kind": "zeta",
                                                                                          "exponent": 3.0}}}
    with pytest.raises(ProspectiveError, match="error-spending"):
        pv.register(other)


def test_validation_drawdown_is_read_from_the_research_key():
    """Review 2/H1: research stores the validation drawdown as `oos_max_dd`; enrolment must find it."""
    from aiq.execution.paper_engine import validation_drawdown
    assert validation_drawdown({"oos_max_dd": -0.18}) == -0.18
    assert validation_drawdown({"oos_max_drawdown": -0.2}) == -0.2
    for bad in ({}, {"oos_max_dd": None}, {"oos_max_dd": 0.1}, {"oos_max_dd": float("nan")}):
        assert validation_drawdown(bad) is None


def test_manifest_freezes_everything_and_ml_needs_artifacts():
    man = freeze_manifest(strategy_id="s", kind="deterministic", timeframe="1d", code_digest="c" * 64,
                          features={"f": 1}, params={"p": 1}, config_dir=CFG)
    for key in ("code_digest", "features", "params", "model_artifacts", "sizing", "risk_policy", "protocol",
                "acceptance"):
        assert key in man
    assert man["acceptance"]["min_forward_days"] == 90 and man["protocol"]["checkpoints_days"][0] >= 90
    with pytest.raises(ProspectiveError):
        freeze_manifest(strategy_id="m", kind="ml", timeframe="1d", code_digest="c", features={}, params={},
                        config_dir=CFG)


def test_protocol_cannot_be_shorter_than_the_paper_forward_minimum(tmp_path):
    import shutil
    cfg = tmp_path / "config"
    shutil.copytree(CFG, cfg)
    (cfg / "prospective.yaml").write_text((cfg / "prospective.yaml").read_text()
                                          .replace("checkpoints_days: [90, 180, 365]", "checkpoints_days: [30, 90]"))
    with pytest.raises(ProspectiveError):
        freeze_manifest(strategy_id="s", kind="deterministic", timeframe="1d", code_digest="c", features={},
                        params={}, config_dir=cfg)


def test_records_are_append_only(env):
    sf, clock, pv, strat, man = env
    reg = pv.register(man)
    with pytest.raises(PermissionError), sf.begin() as s:
        s.get(ProspectiveRegistrationRow, reg.id).start = FREEZE - timedelta(days=365)   # backfill attempt
    pv.verify_unchanged(reg, {**man, "params": {}})
    with pytest.raises(PermissionError), sf.begin() as s:
        s.delete(s.query(ProspectiveDecisionRow).first())


def test_lifecycle_refuses_production_path_without_a_prospective_pass(tmp_path):
    from aiq.registry.db import Registry, TransitionError
    from aiq.registry.lifecycle import Actor, State
    reg = Registry(make_session_factory(f"sqlite:///{tmp_path / 'r.db'}"))
    reg.register_strategy("s1", "composed:test", "d", "test", "synthetic test", ["synthetic"])
    for st, actor in ((State.SPECIFIED, Actor.RESEARCH), (State.IMPLEMENTED, Actor.RESEARCH),
                      (State.BACKTESTED, Actor.RESEARCH), (State.VALIDATED, Actor.CRITIC),
                      (State.PAPER_TRADING, Actor.CRITIC)):
        reg.transition("s1", st, actor, "test setup")
    with pytest.raises(TransitionError, match="prospective"):
        reg.transition("s1", State.LIVE_CANDIDATE, Actor.AUDITOR, "attempt without prospective evidence")
