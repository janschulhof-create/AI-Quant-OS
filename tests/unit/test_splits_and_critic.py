import pandas as pd
import pytest

from aiq.config import load_yaml
from aiq.registry.lifecycle import Actor
from aiq.validation.critic import evaluate_gates
from aiq.validation.splits import HoldoutLocked, ResearchSplits
from tests.conftest import REPO, synthetic_ohlcv

CFG = load_yaml(REPO / "config" / "research.yaml")
GATES = load_yaml(REPO / "config" / "validation.yaml")


def test_splits_never_expose_future_data():
    df = synthetic_ohlcv(n=3000, start="2018-01-01")
    sp = ResearchSplits(CFG)
    dev, w = sp.history_until(df, "development")
    assert dev.index.max() <= pd.Timestamp("2022-12-31 23:59:59", tz="UTC")
    val, _ = sp.history_until(df, "validation")
    assert val.index.max() <= pd.Timestamp("2024-12-31 23:59:59", tz="UTC")


def test_holdout_requires_ledgered_access(registry):
    df = synthetic_ohlcv(n=3500, start="2018-01-01")
    sp = ResearchSplits(CFG)
    with pytest.raises(HoldoutLocked):
        sp.history_until(df, "holdout")
    with pytest.raises(HoldoutLocked):
        sp.history_until(df, "holdout", registry=registry, actor=Actor.RESEARCH, purpose="peek", dataset_key="k")
    sp.history_until(df, "holdout", registry=registry, actor=Actor.CRITIC, purpose="final", dataset_key="k",
                     strategy_id="s", config_hash="c")
    assert registry.holdout_access_count("k") == 1


def _evidence(**over):
    ev = {"lookahead": {"passed": True},
          "oos": {"sharpe": 1.5, "profit_factor": 1.6, "net_return": 0.3, "n_trades": 40, "top5_trade_pnl_share": 0.3},
          "cost_stress": {"2.0": {"net_return": 0.2}}, "deflated_sharpe": 0.97,
          "optimization": {"neighbour_positive_share": 0.9}, "walk_forward": {"sharpe": 0.8, "folds": 3},
          "benchmarks": {"bench_buy_and_hold": {"sharpe": 1.0}, "vol_matched": {"net_return": 0.1}}}
    for k, v in over.items():
        ev[k] = {**ev[k], **v} if isinstance(v, dict) else v
    return ev


def test_critic_verdicts():
    assert evaluate_gates(_evidence(), GATES)["verdict"] == "APPROVED_FOR_PAPER"
    assert evaluate_gates(_evidence(oos={"n_trades": 5}), GATES)["verdict"] == "NEEDS_REVIEW"
    d = evaluate_gates(_evidence(lookahead={"passed": False}), GATES)
    assert d["verdict"] == "REJECTED" and "lookahead_free" in d["failed_hard"]
    assert evaluate_gates(_evidence(deflated_sharpe=float("nan")), GATES)["verdict"] == "REJECTED"
    assert evaluate_gates(_evidence(cost_stress={"2.0": {"net_return": -0.01}}), GATES)["verdict"] == "REJECTED"
