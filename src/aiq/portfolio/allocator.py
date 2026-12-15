"""Portfolio Management: deterministic capital allocation among paper strategies.

Inverse-volatility weights (each strategy's symbol realised volatility over a lookback), then hard caps from the
risk limits: per-symbol position cap, correlation-group cap and aggregate exposure cap. Weights are fractions of
account equity. The risk engine still checks every resulting order independently."""
from __future__ import annotations

import math

from ..risk.engine import RiskLimits


def inverse_vol_weights(vols: dict[str, float], symbols: dict[str, str], limits: RiskLimits) -> dict[str, float]:
    """vols: strategy_id -> annualised vol; symbols: strategy_id -> symbol. Returns strategy_id -> weight."""
    usable = {k: v for k, v in vols.items() if v is not None and math.isfinite(v) and v > 0}
    if not usable:
        return {k: 0.0 for k in vols}
    raw = {k: 1.0 / v for k, v in usable.items()}
    total = sum(raw.values())
    gross = limits.max_aggregate_exposure_pct / 100
    w = {k: gross * r / total for k, r in raw.items()}
    w = apply_caps(w, symbols, limits)
    return {k: w.get(k, 0.0) for k in vols}


def apply_caps(weights: dict[str, float], symbols: dict[str, str], limits: RiskLimits) -> dict[str, float]:
    """Hard caps from the risk limits: per symbol (shared pro rata), correlation group, aggregate exposure."""
    w = dict(weights)
    # per-symbol cap (several strategies on one symbol share it pro rata)
    cap = limits.max_position_pct / 100
    by_sym: dict[str, float] = {}
    for k, x in w.items():
        by_sym[symbols[k]] = by_sym.get(symbols[k], 0.0) + x
    for k in w:
        s = by_sym[symbols[k]]
        if s > cap:
            w[k] *= cap / s
    # correlation-group cap
    gcap = limits.max_correlated_exposure_pct / 100
    for members in limits.correlation_groups.values():
        ks = [k for k in w if symbols[k] in members]
        g = sum(w[k] for k in ks)
        if g > gcap:
            for k in ks:
                w[k] *= gcap / g
    gross = limits.max_aggregate_exposure_pct / 100
    total = sum(w.values())
    if total > gross:
        w = {k: x * gross / total for k, x in w.items()}
    return w
