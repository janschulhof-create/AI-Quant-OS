"""Independent Critic: deterministic validation gates producing a structured verdict.

The Critic never modifies the strategy it evaluates and cannot approve live deployment.
Its best possible verdict is APPROVED_FOR_PAPER."""
from __future__ import annotations

from enum import StrEnum


class Verdict(StrEnum):
    REJECTED = "REJECTED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    APPROVED_FOR_PAPER = "APPROVED_FOR_PAPER"


def _ge(v, thr):
    return v is not None and v == v and v >= thr  # NaN-safe


def evaluate_gates(ev: dict, gates: dict) -> dict:
    """ev: evidence dict assembled by the pipeline. Returns verdict + per-gate results."""
    h, s = gates["hard"], gates["soft"]
    oos = ev["oos"]
    hard = {
        "lookahead_free": ev["lookahead"]["passed"] is True,
        "oos_sharpe": _ge(oos["sharpe"], h["min_oos_sharpe"]),
        "oos_profit_factor": _ge(oos["profit_factor"], h["min_oos_profit_factor"]),
        "oos_net_return": oos["net_return"] > h["min_oos_net_return"],
        "net_return_2x_costs": ev["cost_stress"]["2.0"]["net_return"] > h["min_net_return_at_2x_costs"],
        "deflated_sharpe": _ge(ev["deflated_sharpe"], h["min_deflated_sharpe"]),
        "param_stability": _ge(ev["optimization"].get("neighbour_positive_share"), h["min_param_stability"]),
        "trade_concentration": (oos["top5_trade_pnl_share"] == oos["top5_trade_pnl_share"]
                                and oos["top5_trade_pnl_share"] <= h["max_top5_trade_profit_share"]),
        "walk_forward": _ge(ev["walk_forward"]["sharpe"], h["min_walk_forward_sharpe"]) and ev["walk_forward"]["folds"] > 0,
    }
    soft = {
        "min_oos_trades": oos["n_trades"] >= s["min_oos_trades"],
        "beats_buy_and_hold_sharpe": oos["sharpe"] > ev["benchmarks"]["bench_buy_and_hold"]["sharpe"],
        "beats_vol_matched_return": oos["net_return"] > ev["benchmarks"]["vol_matched"]["net_return"],
    }
    failed_hard = [k for k, v in hard.items() if not v]
    failed_soft = [k for k, v in soft.items() if not v]
    if failed_hard:
        verdict = Verdict.REJECTED
    elif failed_soft:
        verdict = Verdict.NEEDS_REVIEW
    else:
        verdict = Verdict.APPROVED_FOR_PAPER
    return {"verdict": verdict.value, "hard_gates": hard, "soft_gates": soft,
            "failed_hard": failed_hard, "failed_soft": failed_soft, "gates_version": gates.get("version")}
