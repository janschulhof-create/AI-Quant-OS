"""Exchange-neutral execution models: symbol rules, order requests, venue orders and fills, adapter errors.

Quantities and prices are floats rounded with `Decimal` at the exchange precision boundary, so a quantity that is
sent is always an exact multiple of the symbol's step size."""
from __future__ import annotations

import hashlib
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from ..config import load_yaml


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP_MARKET = "STOP_MARKET"   # protective sell stop: triggers when price trades at/below stop


class VenueStatus(StrEnum):
    NEW = "NEW"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


TERMINAL = {VenueStatus.FILLED, VenueStatus.CANCELED, VenueStatus.REJECTED, VenueStatus.EXPIRED}


class SymbolRules(BaseModel):
    symbol: str
    base_asset: str
    quote_asset: str
    tick_size: float = Field(gt=0)
    step_size: float = Field(gt=0)
    min_qty: float = Field(gt=0)
    min_notional: float = Field(ge=0)

    def floor_qty(self, qty: float) -> float:
        """Floor to the step size. A relative tolerance of 1e-6 step absorbs float accumulation noise (e.g. a sum of
        partial fills that is 4e-15 below a whole step), which would otherwise leave unsellable dust."""
        step = Decimal(str(self.step_size))
        return float((Decimal(str(qty)) / step + Decimal("1e-6")).to_integral_value(ROUND_DOWN) * step)

    def round_price(self, price: float) -> float:
        tick = Decimal(str(self.tick_size))
        return float((Decimal(str(price)) / tick).to_integral_value(ROUND_HALF_UP) * tick)

    def qty_ok(self, qty: float) -> bool:
        return qty >= self.min_qty and abs(self.floor_qty(qty) - qty) <= 1e-12

    def price_ok(self, price: float) -> bool:
        return abs(self.round_price(price) - price) <= 1e-9


def load_markets(path: Path) -> tuple[dict[str, SymbolRules], dict]:
    cfg = load_yaml(path)
    rules = {s: SymbolRules(symbol=s, quote_asset=cfg["quote_asset"], **v) for s, v in cfg["symbols"].items()}
    return rules, cfg.get("rate_limits", {})


class OrderRequest(BaseModel):
    client_order_id: str = Field(min_length=8, max_length=36, pattern=r"^[A-Za-z0-9_-]+$")  # Binance: <=36 chars
    symbol: str
    side: Literal["buy", "sell"]
    type: OrderType
    quantity: float = Field(gt=0)
    limit_price: float | None = Field(default=None, gt=0)
    stop_price: float | None = Field(default=None, gt=0)
    attached_stop_price: float | None = Field(default=None, gt=0)   # venue-side protective stop for buy fills
    oco_with: str | None = None     # sell exit linked one-cancels-other to this open protective stop (shared units)


class VenueOrder(BaseModel):
    venue_order_id: int
    client_order_id: str
    symbol: str
    side: Literal["buy", "sell"]
    type: OrderType
    quantity: float
    limit_price: float | None
    stop_price: float | None
    status: VenueStatus
    filled_qty: float
    cum_quote: float
    created_at: datetime            # venue acceptance time
    updated_at: datetime
    parent_client_order_id: str | None = None
    oco_with: str | None = None

    @property
    def avg_price(self) -> float:
        return self.cum_quote / self.filled_qty if self.filled_qty > 0 else 0.0


class VenueFill(BaseModel):
    fill_id: str
    seq: int
    venue_order_id: int
    client_order_id: str
    symbol: str
    side: Literal["buy", "sell"]
    qty: float
    price: float
    fee: float              # charged in the quote asset
    ts: datetime


class Bar(BaseModel):
    """A CLOSED bar. `ts` is the open time (UTC); `close_time` = ts + timeframe."""
    symbol: str
    timeframe: str
    ts: datetime
    close_time: datetime
    open: float
    high: float
    low: float
    close: float
    quote_volume: float


# ---- adapter errors (mirror the failure classes of a real exchange API) --------------------------------------
class VenueError(RuntimeError):
    pass


class VenueNetworkError(VenueError):
    """Timeout / connection reset. The request may or may not have reached the venue: always look it up."""


class RateLimited(VenueError):
    def __init__(self, retry_after: float):
        super().__init__(f"rate limited, retry after {retry_after}s")
        self.retry_after = retry_after


class OrderRejected(VenueError):
    """Deterministic rejection (precision, min notional, insufficient balance). Never retried."""


class DuplicateClientOrderId(VenueError):
    def __init__(self, existing: VenueOrder):
        super().__init__(f"duplicate client order id {existing.client_order_id}")
        self.existing = existing


class OrderNotFound(VenueError):
    pass


class ExchangeAdapter(Protocol):
    """What the execution service needs from a venue. Implemented by `PaperVenue` only; a real exchange adapter
    must be added as a separate, owner-approved component and is refused by `build_venue` unless authorised."""
    simulated: bool

    def rules(self) -> dict[str, SymbolRules]: ...
    def place_order(self, req: OrderRequest, now: datetime) -> VenueOrder: ...
    def cancel_order(self, client_order_id: str, now: datetime) -> VenueOrder: ...
    def get_order(self, client_order_id: str) -> VenueOrder: ...
    def amend_quantity(self, client_order_id: str, new_qty: float, now: datetime) -> VenueOrder: ...
    def open_orders(self) -> list[VenueOrder]: ...
    def orders_since(self, venue_order_id: int) -> list[VenueOrder]: ...
    def snapshot(self) -> dict: ...
    def fills_since(self, seq: int) -> list[VenueFill]: ...
    def balances(self) -> dict[str, tuple[float, float]]: ...   # asset -> (free, locked)


def client_order_id(*parts: object) -> str:
    """Deterministic idempotent client id: the same decision always yields the same id (<= 36 chars)."""
    return "aiq-" + hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:32]
