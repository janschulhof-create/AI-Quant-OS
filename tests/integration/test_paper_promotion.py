"""Autonomous paper promotion through the deterministic gate (SYNTHETIC data; software test, not research evidence).

Every check of `registry.promotion.PaperPromotionGate` is exercised: a blocked candidate stays VALIDATED, never
consumes the one-time holdout access, and its decision is written to the tamper-evident ledger."""
from __future__ import annotations

from datetime import timedelta

import pytest
import yaml

from aiq.registry.lifecycle import Actor, State
from aiq.registry.promotion import DECISION_KIND, promotion_decisions
from aiq.risk.engine import Mode
from aiq.risk.persistence import PersistentKillSwitch
from tests.integration.test_research_loop import Clock, _rt, _validated_candidate, _write_dataset, make_env


@pytest.fixture
def env(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch)


def _spec(symbol="BTCUSDT", **kw):
    from aiq.research.spec import Entry, Exit, StrategySpec
    return StrategySpec(entry=kw.get("entry", Entry.price_above_ma), exit=Exit.signal_off, symbol=symbol,
                        timeframe="1d")


def _setup(env, clock=None):
    _write_dataset(env / "data", "BTCUSDT", "1d", seed=3, drift=0.004, vol=0.01)  # SYNTHETIC trend
    _write_dataset(env / "data", "ETHUSDT", "1d", seed=4, drift=0.004, vol=0.01)
    rt = _rt(clock or Clock())
    return rt, rt["loop"], rt["registry"]


def _blocked(loop, reg, cand, check):
    ev = loop._champion_challenger(cand)
    assert ev["event"] == "promotion_blocked", ev
    assert check in ev["failed"], ev
    assert reg.get(cand["strategy_id"]).state == State.VALIDATED.value
    assert reg.holdout_access_count(f"{cand['spec']['symbol']}:1d") == 0   # holdout not consumed
    dec = promotion_decisions(reg.sf, cand["strategy_id"])[-1]
    assert dec["eligible"] is False and check in dec["failed"]
    return ev


def test_valid_candidate_is_promoted_with_an_auditable_decision(env):
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    ev = loop._champion_challenger(cand)
    assert ev["event"] == "promoted_to_paper"
    assert reg.get(sid).state == State.PAPER_TRADING.value
    dec = promotion_decisions(reg.sf, sid)
    # evaluated before the holdout confirmation and again right before the transition
    assert len(dec) == 2 and all(d["eligible"] and d["failed"] == [] for d in dec)
    names = {c["name"] for c in dec[0]["checks"]}
    assert {"registry_state_validated", "critic_approved", "verdict_recorded", "verdict_fresh",
            "frozen_config_is_latest_version", "paper_capacity", "kill_switch_normal",
            "live_trading_impossible"} <= names
    tr = reg.history(sid)[-1]
    assert tr.to_state == "PAPER_TRADING" and tr.evidence["promotion_gate"]["eligible"] is True
    assert reg.verify_ledger()[0]


def test_rejected_or_unapproved_strategies_are_never_promoted(env):
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    reg.transition(sid, State.REJECTED, Actor.CRITIC, "test: rejected")
    ev = loop._champion_challenger(cand)
    assert ev["event"] == "promotion_blocked" and "registry_state_validated" in ev["failed"]
    assert reg.get(sid).state == State.REJECTED.value

    sid2, cand2 = _validated_candidate(reg, _spec("ETHUSDT"))
    _blocked(loop, reg, {**cand2, "verdict": "NEEDS_REVIEW"}, "critic_approved")
    _blocked(loop, reg, {**cand2, "failed_hard": ["min_oos_sharpe"]}, "critic_approved")
    _blocked(loop, reg, {**cand2, "status": "CRITIC_VETO"}, "no_critic_veto")


def _digest(env):
    from aiq.registry.promotion import config_digest
    return config_digest(env / "config" / "validation.yaml")


def test_latest_ledger_verdict_must_still_pass(env):
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    reg.record_experiment(sid, "cfg", "synthetic", "validation", "monitor_verdict",
                          {"decision": {"verdict": "REJECTED", "failed_hard": ["deflated_sharpe"]},
                           "validation_config_digest": _digest(env)})
    _blocked(loop, reg, cand, "verdict_recorded")


def test_needs_review_revalidation_blocks_promotion(env):
    """Review H1: soft-gate failures (NEEDS_REVIEW) in the latest re-validation must block."""
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    reg.record_experiment(sid, "cfg", "synthetic", "validation", "monitor_verdict",
                          {"decision": {"verdict": "NEEDS_REVIEW", "failed_hard": []},
                           "validation_config_digest": _digest(env)})
    _blocked(loop, reg, cand, "verdict_recorded")


def test_verdict_for_another_config_does_not_count(env):
    """Review M1: an approval of other parameters is no evidence for this configuration."""
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    reg.record_experiment(sid, "OTHERCFG", "synthetic", "validation", "monitor_verdict",
                          {"decision": {"verdict": "APPROVED_FOR_PAPER", "failed_hard": []},
                           "validation_config_digest": _digest(env)})
    _blocked(loop, reg, cand, "verdict_recorded")


def test_modified_strategy_needs_new_validation(env):
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    reg.add_version(sid, "code", "cfg-reoptimised", {"ma": 77})   # material change after the verdict
    _blocked(loop, reg, cand, "frozen_config_is_latest_version")


def test_stale_or_future_verdict_blocks(env, monkeypatch):
    """Verdict age is measured on the ledger's own (real UTC) time base; both directions fail closed."""
    from datetime import UTC, datetime

    from aiq.registry import promotion
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    monkeypatch.setattr(promotion, "_ledger_now", lambda: datetime.now(UTC) + timedelta(days=31))
    _blocked(loop, reg, cand, "verdict_fresh")
    monkeypatch.setattr(promotion, "_ledger_now", lambda: datetime.now(UTC) - timedelta(days=1))
    _blocked(loop, reg, cand, "verdict_fresh")


def test_changed_or_unknown_thresholds_block_promotion(env):
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    reg.record_experiment(sid, "cfg", "synthetic", "validation", "critic_verdict",
                          {"decision": {"verdict": "APPROVED_FOR_PAPER", "failed_hard": []},
                           "validation_config_digest": "0" * 64})
    _blocked(loop, reg, cand, "thresholds_unchanged")
    reg.record_experiment(sid, "cfg", "synthetic", "validation", "critic_verdict",   # no digest recorded
                          {"decision": {"verdict": "APPROVED_FOR_PAPER", "failed_hard": []}})
    _blocked(loop, reg, cand, "thresholds_unchanged")


def test_ai_critic_veto_in_the_ledger_blocks(env):
    """Review M4: AI candidates keep status EVALUATED; the veto lives in the ai_critic_review record."""
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    reg.record_experiment(sid, "cfg", "synthetic", "validation", "ai_critic_review",
                          {"ai_id": "x", "review": {"veto": True, "veto_reason": "test"}})
    _blocked(loop, reg, cand, "no_critic_veto")


def test_malformed_safety_config_blocks_one_candidate_without_crashing(env):
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    cfg = env / "config" / "autonomy.yaml"
    a = yaml.safe_load(cfg.read_text())
    a["mandate"]["max_capital_usd"] = None
    cfg.write_text(yaml.safe_dump(a))
    _blocked(loop, reg, cand, "live_trading_impossible")


def test_invalid_promotion_policy_blocks_without_crashing(env):
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    (env / "config" / "promotion.yaml").write_text("version: 1\nrequire_kill_switch_normal: false\nextra: 1\n")
    loop._promotion_gate = None
    ev = loop._champion_challenger(cand)
    assert ev["event"] == "promotion_blocked" and ev["failed"] == ["gate_unavailable"]
    assert reg.get(sid).state == State.VALIDATED.value and reg.holdout_access_count("BTCUSDT:1d") == 0


def test_kill_switch_engaged_during_holdout_check_blocks(env, monkeypatch):
    """Review L2: the gate is evaluated again right before the transition."""
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    account = yaml.safe_load((env / "config" / "paper.yaml").read_text())["account"]
    import aiq.research.loop as loop_mod
    real = loop_mod.run_backtest

    def engage_then_run(*a, **k):
        PersistentKillSwitch(reg.sf, scope=f"paper:{account}").engage(Mode.HALT_NEW_ORDERS, "test", "drill")
        return real(*a, **k)
    monkeypatch.setattr(loop_mod, "run_backtest", engage_then_run)
    ev = loop._champion_challenger(cand)
    assert ev["event"] == "promotion_blocked" and "kill_switch_normal" in ev["failed"] and ev["after_holdout"]
    assert reg.get(sid).state == State.VALIDATED.value


def test_stale_verdict_blocks_until_revalidated(env, monkeypatch):
    from datetime import UTC, datetime

    from aiq.registry import promotion
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    monkeypatch.setattr(promotion, "_ledger_now", lambda: datetime.now(UTC) + timedelta(days=40))
    _blocked(loop, reg, cand, "verdict_fresh")
    # a fresh re-validation (as the strategy monitor records it) makes it eligible again
    monkeypatch.setattr(promotion, "_ledger_now", lambda: datetime.now(UTC))
    reg.record_experiment(sid, "cfg", "synthetic", "validation", "monitor_verdict",
                          {"decision": {"verdict": "APPROVED_FOR_PAPER", "failed_hard": []},
                           "validation_config_digest": _digest(env)})
    assert loop._champion_challenger(cand)["event"] == "promoted_to_paper"


def test_engaged_kill_switch_blocks_promotion(env):
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    account = yaml.safe_load((env / "config" / "paper.yaml").read_text())["account"]
    PersistentKillSwitch(reg.sf, scope=f"paper:{account}").engage(Mode.HALT_NEW_ORDERS, "test", "drill")
    _blocked(loop, reg, cand, "kill_switch_normal")


def test_paper_capacity_is_enforced_including_challengers(env):
    _, loop, reg = _setup(env)
    cfg = env / "config" / "promotion.yaml"
    pol = yaml.safe_load(cfg.read_text())
    pol["max_paper_strategies"] = 1
    cfg.write_text(yaml.safe_dump(pol))
    loop._promotion_gate = None
    from aiq.research.spec import Entry
    sid1, c1 = _validated_candidate(reg, _spec())
    assert loop._champion_challenger(c1)["event"] == "promoted_to_paper"
    sid2, c2 = _validated_candidate(reg, _spec("ETHUSDT"))
    _blocked(loop, reg, c2, "paper_capacity")
    # a challenger for the SAME slot trades next to the champion during its contest, so it needs capacity too
    sid3, c3 = _validated_candidate(reg, _spec(entry=Entry.tsmom), oos_sharpe=3.0)
    ev = loop._champion_challenger(c3)
    assert ev["event"] == "promotion_blocked" and "paper_capacity" in ev["failed"]
    assert reg.get(sid3).state == State.VALIDATED.value and reg.holdout_access_count("BTCUSDT:1d") == 1
    assert reg.get(sid1).state == State.PAPER_TRADING.value


def test_live_safety_violation_blocks_promotion(env):
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    cfg = env / "config" / "autonomy.yaml"
    a = yaml.safe_load(cfg.read_text())
    a["live_venue_available"] = True
    cfg.write_text(yaml.safe_dump(a))
    _blocked(loop, reg, cand, "live_trading_impossible")


def test_decisions_are_in_the_tamper_evident_ledger(env):
    _, loop, reg = _setup(env)
    _, cand = _validated_candidate(reg, _spec())
    _blocked(loop, reg, {**cand, "verdict": "REJECTED"}, "critic_approved")
    loop._champion_challenger(cand)
    kinds = [d for d in promotion_decisions(reg.sf)]
    assert [d["eligible"] for d in kinds] == [False, True, True]
    assert reg.verify_ledger()[0]
    assert DECISION_KIND == "paper_promotion_decision"



def test_cli_lists_decisions(env, capsys):
    import json

    from aiq import cli
    _, loop, reg = _setup(env)
    sid, cand = _validated_candidate(reg, _spec())
    loop._champion_challenger(cand)
    capsys.readouterr()
    assert cli.main(["promotion", sid]) == 0
    out = capsys.readouterr().out
    rows = json.loads(out[out.index("["):])
    assert len(rows) == 2 and all(r["strategy_id"] == sid and r["eligible"] for r in rows)
