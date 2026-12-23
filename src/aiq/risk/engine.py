"""Deterministic Risk Engine. Independent of any LLM. Every order intent is approved or rejected with
auditable reasons. Fails closed on missing data."""
from __future__ import annotations

import math
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

MAX_CLOCK_SKEW_SECONDS = 60      # a bar that closes later than this after `now` is bad data, not fresh data


def _finite(*xs: float | None) -> bool:
    return all(x is not None and math.isfinite(x) for x in xs)


class RiskLimits(BaseModel):
    version: int
    max_risk_per_trade_pct: float
    max_daily_loss_pct: float
    drawdown_suspension_pct: float
    max_position_pct: float
    max_aggregate_exposure_pct: float
    max_correlated_exposure_pct: float
    correlation_groups: dict[str, list[str]] = Field(default_factory=dict)
    max_data_age_seconds: dict[str, int]
    allow_leverage: bool = False
    allow_short: bool = False
    fee_bps: float
    slippage_allowance_bps: float
    min_notional: float


class OrderIntent(BaseModel):
    """Structured intent produced by a strategy/portfolio component. Never executed directly."""
    client_order_id: str = Field(min_length=8, max_length=64)
    strategy_id: str
    strategy_version: int
    environment: Literal["backtest", "paper", "live"]
    symbol: str
    side: Literal["buy", "sell"]
    quantity: float = Field(gt=0)
    limit_price: float | None = Field(default=None, gt=0)
    stop_price: float | None = Field(default=None, gt=0)
    timeframe: str


class PortfolioState(BaseModel):
    equity: float
    cash: float
    positions: dict[str, float]          # symbol -> base quantity (long-only => >= 0)
    prices: dict[str, float]             # symbol -> last price
    day_start_equity: float
    peak_equity: float


class MarketState(BaseModel):
    last_bar_close_time: dict[str, datetime]   # symbol -> close time of the latest completed bar


class Mode(StrEnum):
    NORMAL = "NORMAL"
    HALT_NEW_ORDERS = "HALT_NEW_ORDERS"         # suspend new risk-increasing orders
    CANCEL_AND_HALT = "CANCEL_AND_HALT"         # also cancel all pending orders
    FLATTEN = "FLATTEN"                          # only risk-reducing orders allowed, positions to be closed


class RiskDecision(BaseModel):
    approved: bool
    reasons: list[str]
    limits_version: int
    checked_at: datetime


class KillSwitch:
    """Global emergency switch. Engaging is always allowed; disengaging requires the owner."""

    def __init__(self) -> None:
        self.mode = Mode.NORMAL
        self.history: list[tuple[datetime, str, str, str]] = []

    def engage(self, mode: Mode, actor: str, reason: str) -> None:
        if mode is Mode.NORMAL:
            raise ValueError("use release() to return to NORMAL")
        self.mode = mode
        self.history.append((datetime.now(UTC), actor, mode.value, reason))

    def release(self, actor: str, reason: str) -> None:
        if actor != "owner":
            raise PermissionError("only the owner may release the kill switch")
        self.mode = Mode.NORMAL
        self.history.append((datetime.now(UTC), actor, Mode.NORMAL.value, reason))


class RiskEngine:
    def __init__(self, limits: RiskLimits, kill_switch: KillSwitch | None = None, live_enabled: bool = False):
        self.limits = limits
        self.kill = kill_switch or KillSwitch()
        self.live_enabled = live_enabled
        self._seen_ids: set[str] = set()

    def evaluate(self, o: OrderIntent, p: PortfolioState, m: MarketState, now: datetime | None = None) -> RiskDecision:
        now = now or datetime.now(UTC)
        L = self.limits
        r: list[str] = []
        reducing = o.side == "sell"
        if o.environment == "live" and not self.live_enabled:
            r.append("live trading is not enabled")
        if o.client_order_id in self._seen_ids:
            r.append("duplicate client_order_id")
        if self.kill.mode is not Mode.NORMAL and not (reducing and self.kill.mode is Mode.FLATTEN):
            r.append(f"kill switch engaged: {self.kill.mode.value}")
        if not _finite(o.quantity, *(x for x in (o.stop_price, o.limit_price) if x is not None)):
            r.append("non-finite order quantity or price (fail closed)")   # model_copy() skips model validation
        price = p.prices.get(o.symbol)
        bar_t = m.last_bar_close_time.get(o.symbol)
        max_age = L.max_data_age_seconds.get(o.timeframe)
        if not _finite(price) or price <= 0:
            r.append("missing price (fail closed)")
        if bar_t is None or max_age is None:
            r.append("missing market data timestamp or freshness limit (fail closed)")
        elif (now - bar_t).total_seconds() > max_age:
            r.append(f"stale market data: {(now - bar_t).total_seconds():.0f}s > {max_age}s")
        elif (now - bar_t).total_seconds() < -MAX_CLOCK_SKEW_SECONDS:
            r.append("market data timestamp lies in the future (fail closed)")
        # NaN compares False with every limit, so non-finite inputs must be rejected explicitly
        if not _finite(p.equity) or p.equity <= 0:
            r.append("non-positive equity")
        if not _finite(p.cash, *p.positions.values()):
            r.append("non-finite cash or position (fail closed)")
        if not reducing:
            if not _finite(p.day_start_equity, p.peak_equity) or p.day_start_equity <= 0 or p.peak_equity <= 0:
                r.append("missing or non-positive equity reference (fail closed)")
            unpriced = sorted(s for s, q in p.positions.items()
                              if q and not (_finite(p.prices.get(s)) and p.prices[s] > 0))
            if unpriced:
                r.append(f"held positions without a valid price: {unpriced} (exposure unknown, fail closed)")
        if any("fail closed" in x or x == "non-positive equity" for x in r):
            return self._decide(r, now, o)
        held = p.positions.get(o.symbol, 0.0)
        notional = o.quantity * price
        if notional < L.min_notional:
            r.append(f"notional {notional:.2f} below minimum {L.min_notional}")
        if reducing:
            if o.quantity > held + 1e-12 and not L.allow_short:
                r.append("sell exceeds holdings (short selling disabled)")
        else:
            cost_rate = (L.fee_bps + L.slippage_allowance_bps) / 1e4
            if notional * (1 + cost_rate) > p.cash + 1e-9 and not L.allow_leverage:
                r.append("insufficient cash (leverage disabled)")
            daily_loss = (p.day_start_equity - p.equity) / p.day_start_equity * 100
            if daily_loss >= L.max_daily_loss_pct:
                r.append(f"daily loss {daily_loss:.2f}% >= {L.max_daily_loss_pct}%")
            dd = (p.peak_equity - p.equity) / p.peak_equity * 100
            if dd >= L.drawdown_suspension_pct:
                r.append(f"drawdown {dd:.2f}% >= suspension threshold {L.drawdown_suspension_pct}%")
            if o.stop_price is None or o.stop_price >= price:
                r.append("buy intents must carry a protective stop below the price for risk sizing")
            else:
                planned = o.quantity * (price - o.stop_price) + 2 * notional * cost_rate
                if planned / p.equity * 100 > L.max_risk_per_trade_pct + 1e-9:
                    r.append(f"planned risk {planned / p.equity * 100:.3f}% > {L.max_risk_per_trade_pct}% "
                             "(stop-loss fills are not guaranteed)")
            pos_pct = (held + o.quantity) * price / p.equity * 100
            if pos_pct > L.max_position_pct:
                r.append(f"position {pos_pct:.1f}% > {L.max_position_pct}%")
            total = sum(q * p.prices.get(s, 0.0) for s, q in p.positions.items()) + notional
            if total / p.equity * 100 > L.max_aggregate_exposure_pct:
                r.append("aggregate exposure limit exceeded")
            for g, members in L.correlation_groups.items():
                if o.symbol in members:
                    ge = sum(p.positions.get(s, 0.0) * p.prices.get(s, 0.0) for s in members) + notional
                    if ge / p.equity * 100 > L.max_correlated_exposure_pct:
                        r.append(f"correlated exposure in {g} exceeds {L.max_correlated_exposure_pct}%")
        return self._decide(r, now, o)

    def evaluate_reducing(self, o: OrderIntent, p: PortfolioState, now: datetime | None = None,
                          reserved_sells: float = 0.0, protective: bool = False) -> RiskDecision:
        """Strictly risk-REDUCING orders (long-only spot: a sell of at most the free holding). They cannot add
        exposure, reverse the position or sell more than is held, so they are not blocked by stale data, daily-loss
        or drawdown breakers, HALT_NEW_ORDERS or FLATTEN: protective stops and exits must stay possible exactly when
        risk is elevated. Under CANCEL_AND_HALT only protective stops are allowed (owner policy 2026-12-13: keep
        existing positions protected)."""
        now = now or datetime.now(UTC)
        r: list[str] = []
        if o.environment == "live" and not self.live_enabled:
            r.append("live trading is not enabled")
        if o.client_order_id in self._seen_ids:
            r.append("duplicate client_order_id")
        if o.side != "sell":
            r.append("only sells can be risk-reducing (long-only spot)")
        if not (o.quantity > 0) or o.quantity != o.quantity:
            r.append("quantity must be a positive number")
        if self.kill.mode is Mode.CANCEL_AND_HALT and not protective:
            r.append("kill switch engaged: CANCEL_AND_HALT (only protective stops may be placed)")
        held = p.positions.get(o.symbol, 0.0)
        if not _finite(held, reserved_sells) or held <= 0:
            r.append("no position to reduce")
        if o.quantity > held - reserved_sells + 1e-9:
            r.append(f"sell {o.quantity} exceeds free holding {held - reserved_sells} (would open a short)")
        return self._decide(r, now, o)

    def _decide(self, reasons: list[str], now: datetime, o: OrderIntent) -> RiskDecision:
        if not reasons:
            self._seen_ids.add(o.client_order_id)
        return RiskDecision(approved=not reasons, reasons=reasons or ["all checks passed"],
                            limits_version=self.limits.version, checked_at=now)

    def max_quantity_for_risk(self, price: float, stop: float, equity: float) -> float:
        """Position size such that stop distance + round-trip cost allowance equals max risk per trade."""
        cost_rate = (self.limits.fee_bps + self.limits.slippage_allowance_bps) / 1e4
        per_unit = (price - stop) + 2 * price * cost_rate
        return max(0.0, equity * self.limits.max_risk_per_trade_pct / 100 / per_unit)
