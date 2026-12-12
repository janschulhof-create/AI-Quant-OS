from __future__ import annotations

from pydantic import BaseModel, Field


class CostModel(BaseModel):
    """Per-side execution cost assumptions, in basis points of notional.

    Defaults: 10 bps taker fee (Binance spot base tier, no BNB discount), 2 bps half-spread and 3 bps
    slippage for BTC/ETH majors. These are assumptions, stress-tested at 2x/3x during validation.
    """
    fee_bps: float = Field(10.0, ge=0)
    half_spread_bps: float = Field(2.0, ge=0)
    slippage_bps: float = Field(3.0, ge=0)

    def scaled(self, k: float) -> CostModel:
        return CostModel(fee_bps=self.fee_bps * k, half_spread_bps=self.half_spread_bps * k,
                         slippage_bps=self.slippage_bps * k)

    @property
    def price_impact(self) -> float:
        return (self.half_spread_bps + self.slippage_bps) / 1e4

    @property
    def fee_rate(self) -> float:
        return self.fee_bps / 1e4


class ExecutionConstraints(BaseModel):
    """Exchange-like constraints (illustrative values close to Binance BTCUSDT/ETHUSDT filters)."""
    min_notional: float = 10.0          # quote currency
    qty_step: float = 1e-5              # base asset lot step
    execution_delay_bars: int = Field(1, ge=1)  # signal at close t -> fill at open t+delay
    max_participation: float = Field(0.01, gt=0, le=1)  # max fraction of bar quote volume per trade
    rebalance_threshold: float = Field(0.02, ge=0)       # ignore weight changes smaller than this
