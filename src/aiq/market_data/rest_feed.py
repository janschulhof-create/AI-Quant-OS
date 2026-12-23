"""Public REST market-data providers (no credentials, no account) and provider failover.

- `BinancePublicRestFeed`: Binance's public market-data endpoint (`data-api.binance.vision/api/v3/klines`, market
  data only, no API key). Primary low-latency source for a deployment whose network allows it.
- `ArchiveBarFeed` (live_feed.py): checksum-verified daily archives, ~1 day latency. Fallback.
- `CoinbaseReference`: last 1h close from Coinbase Exchange's public candles (BTC-USD / ETH-USD). Used only as an
  independent cross-check of the last close (USDT vs USD basis tolerated by the integrity policy), never as a
  trading source.
- `FailoverFeed`: tries providers in order; a provider that fails (outage) or whose bars fail the integrity gate
  is skipped and put on a cool-down; the decision records which provider was used.

None of these needs or accepts exchange trading credentials.
"""
from __future__ import annotations

import time
from datetime import datetime

import httpx
import pandas as pd

from .integrity import IntegrityPolicy, check_bars
from .live_feed import BarFeed, FeedUnavailable, _closed
from .models import TIMEFRAME_FREQ

BINANCE_PUBLIC_URL = "https://data-api.binance.vision/api/v3/klines"
COINBASE_PUBLIC_URL = "https://api.exchange.coinbase.com/products/{product}/candles"
_MAX_LIMIT = 1000


def _client(timeout: float) -> httpx.Client:
    return httpx.Client(timeout=timeout, follow_redirects=False, headers={"User-Agent": "aiq-public-data/1"})


class BinancePublicRestFeed:
    name = "binance_public_rest"

    def __init__(self, client: httpx.Client | None = None, timeout: float = 10.0):
        self.client, self.timeout = client, timeout

    def fetch(self, symbol: str, timeframe: str, limit: int) -> pd.DataFrame:
        if timeframe not in TIMEFRAME_FREQ:
            raise ValueError(timeframe)
        c = self.client or _client(self.timeout)
        frames, end = [], None
        try:
            remaining = limit
            while remaining > 0:
                params = {"symbol": symbol, "interval": timeframe, "limit": min(_MAX_LIMIT, remaining)}
                if end is not None:
                    params["endTime"] = end
                r = c.get(BINANCE_PUBLIC_URL, params=params)
                r.raise_for_status()
                rows = r.json()
                if not isinstance(rows, list) or not rows:
                    break
                frames.append(pd.DataFrame(
                    {"open": [float(x[1]) for x in rows], "high": [float(x[2]) for x in rows],
                     "low": [float(x[3]) for x in rows], "close": [float(x[4]) for x in rows],
                     "volume": [float(x[5]) for x in rows], "quote_volume": [float(x[7]) for x in rows],
                     "trades": [int(x[8]) for x in rows]},
                    index=pd.DatetimeIndex(pd.to_datetime([int(x[0]) for x in rows], unit="ms", utc=True),
                                           name="ts")))
                remaining -= len(rows)
                end = int(rows[0][0]) - 1
                if len(rows) < params["limit"]:
                    break
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise FeedUnavailable(f"{self.name}: {type(exc).__name__}: {exc}") from exc
        finally:
            if self.client is None:
                c.close()
        if not frames:
            raise FeedUnavailable(f"{self.name}: empty response")
        return pd.concat(frames[::-1]).sort_index(kind="stable")

    def closed_bars(self, symbol: str, timeframe: str, now: datetime, lookback: int) -> pd.DataFrame:
        # one extra bar: the newest kline is usually still open and is dropped by _closed
        return _closed(self.fetch(symbol, timeframe, (lookback or _MAX_LIMIT) + 1), timeframe, now, lookback)


class CoinbaseReference:
    name = "coinbase_public_reference"
    PRODUCTS = {"BTCUSDT": "BTC-USD", "ETHUSDT": "ETH-USD"}

    def __init__(self, client: httpx.Client | None = None, timeout: float = 10.0):
        self.client, self.timeout = client, timeout

    def close_at(self, symbol: str, close_time: pd.Timestamp) -> float | None:
        """Close of the 1h candle that ends at `close_time` (same instant as the bar being checked)."""
        product = self.PRODUCTS.get(symbol)
        if product is None:
            return None
        start = close_time - pd.Timedelta("1h")
        c = self.client or _client(self.timeout)
        try:
            r = c.get(COINBASE_PUBLIC_URL.format(product=product),
                      params={"granularity": 3600, "start": start.isoformat(), "end": close_time.isoformat()})
            r.raise_for_status()
            for row in r.json():   # [time, low, high, open, close, volume]
                if pd.Timestamp(int(row[0]), unit="s", tz="UTC") == start:
                    return float(row[4])
            return None
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise FeedUnavailable(f"{self.name}: {type(exc).__name__}: {exc}") from exc
        finally:
            if self.client is None:
                c.close()


class FailoverFeed:
    """Primary/fallback providers with an integrity gate per provider and an outage cool-down."""

    def __init__(self, providers: list[BarFeed], policy: IntegrityPolicy, reference: CoinbaseReference | None = None,
                 cooldown_seconds: float = 300.0, clock=time.monotonic):
        if not providers:
            raise ValueError("at least one provider")
        self.providers, self.policy, self.reference = providers, policy, reference
        self.cooldown, self.clock = cooldown_seconds, clock
        self._down_until: dict[str, float] = {}
        self.last_provider: str | None = None
        self.last_errors: dict[str, str] = {}

    @property
    def name(self) -> str:
        return "failover(" + ",".join(p.name for p in self.providers) + ")"

    def _reference_close(self, symbol: str, df: pd.DataFrame, timeframe: str) -> float | None:
        if self.reference is None or not len(df):
            return None
        try:
            return self.reference.close_at(symbol, df.index[-1] + pd.Timedelta(TIMEFRAME_FREQ[timeframe]))
        except FeedUnavailable as exc:      # reference outage does not block trading; it is recorded
            self.last_errors[self.reference.name] = str(exc)
            return None

    def closed_bars(self, symbol: str, timeframe: str, now: datetime, lookback: int) -> pd.DataFrame:
        self.last_errors = {}
        t = self.clock()
        for p in self.providers:
            if self._down_until.get(p.name, 0.0) > t:
                self.last_errors[p.name] = "cool-down after failure"
                continue
            try:
                df = p.closed_bars(symbol, timeframe, now, lookback)
            except FeedUnavailable as exc:
                self._down_until[p.name] = t + self.cooldown
                self.last_errors[p.name] = str(exc)
                continue
            res = check_bars(df, timeframe, now, self.policy, self._reference_close(symbol, df, timeframe))
            if not res.ok:
                self.last_errors[p.name] = "integrity: " + "; ".join(res.issues)
                continue
            self.last_provider = p.name
            return df
        self.last_provider = None
        raise FeedUnavailable("no provider passed availability and integrity checks: "
                              + "; ".join(f"{k}: {v}" for k, v in self.last_errors.items()))
