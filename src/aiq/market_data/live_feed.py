"""Bar feeds for paper trading.

`ArchiveBarFeed` is the REAL feed available to this deployment: the processed monthly datasets plus Binance's
public DAILY kline archives (checksum-verified, from the archive's S3 origin). Exchange REST/WebSocket APIs are not
reachable from the current network policy, so data arrives with roughly one day of latency. The paper engine and
the risk engine enforce freshness limits on top, so stale data produces NO TRADE instead of late orders.

`FrameFeed` serves a fixed DataFrame up to `now` and is used for software tests (synthetic data) and for
engine/backtester parity replays on development-split data. It is never used to report paper results.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import Protocol

import httpx
import pandas as pd

from . import binance_vision as bv
from .models import OHLCV_COLUMNS, TIMEFRAME_FREQ
from .store import load_dataset

_KEY_RE = re.compile(r"<Key>([^<]+\.zip)</Key>")


class FeedUnavailable(RuntimeError):
    pass


class BarFeed(Protocol):
    name: str

    def closed_bars(self, symbol: str, timeframe: str, now: datetime, lookback: int) -> pd.DataFrame: ...


def _closed(df: pd.DataFrame, timeframe: str, now: datetime, lookback: int) -> pd.DataFrame:
    freq = pd.Timedelta(TIMEFRAME_FREQ[timeframe])
    out = df[df.index + freq <= pd.Timestamp(now)]
    return out.iloc[-lookback:] if lookback else out


class FrameFeed:
    name = "frame_replay"

    def __init__(self, frames: dict[tuple[str, str], pd.DataFrame]):
        self.frames = frames
        self.down = False   # simulate a feed outage in tests

    def closed_bars(self, symbol: str, timeframe: str, now: datetime, lookback: int) -> pd.DataFrame:
        if self.down:
            raise FeedUnavailable("feed outage (simulated)")
        df = self.frames.get((symbol, timeframe))
        if df is None:
            raise FeedUnavailable(f"no data for {symbol} {timeframe}")
        return _closed(df, timeframe, now, lookback)


class ArchiveBarFeed:
    name = "binance_public_archive_daily"

    def __init__(self, data_dir: Path, client: httpx.Client | None = None, max_days: int = 62):
        self.data_dir, self.client, self.max_days = data_dir, client, max_days

    def _daily_dir(self, symbol: str, timeframe: str) -> Path:
        return self.data_dir / "raw" / bv.SOURCE_ID / "daily" / symbol / timeframe

    def _list_daily(self, c: httpx.Client, symbol: str, timeframe: str, after: str) -> list[str]:
        prefix = f"data/spot/daily/klines/{symbol}/{timeframe}/"
        body = bv._get(c, f"{bv.BASE_URL}?delimiter=/&prefix={prefix}&marker={prefix}{symbol}-{timeframe}-{after}",
                       attempts=3).decode()
        return sorted(_KEY_RE.findall(body))

    def refresh(self, symbol: str, timeframe: str, after: pd.Timestamp) -> list[Path]:
        """Download (or re-verify) daily archives for days after `after`. Every file is checked against Binance's
        published SHA-256 before it is used."""
        if not bv._SYMBOL_RE.match(symbol) or timeframe not in TIMEFRAME_FREQ:
            raise ValueError("invalid symbol/timeframe")
        out = self._daily_dir(symbol, timeframe)
        out.mkdir(parents=True, exist_ok=True)
        c = self.client or bv._client()
        try:
            keys = self._list_daily(c, symbol, timeframe, after.strftime("%Y-%m-%d"))[-self.max_days:]
            paths = []
            for key in keys:
                name = key.rsplit("/", 1)[1]
                path, ck = out / name, out / (name + ".CHECKSUM")
                if not ck.exists():
                    ck.write_bytes(bv._get(c, f"{bv.BASE_URL}/{key}.CHECKSUM", attempts=3))
                expected = ck.read_text().split()[0].strip().lower()
                if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                    blob = bv._get(c, f"{bv.BASE_URL}/{key}", attempts=3)
                    if hashlib.sha256(blob).hexdigest() != expected:
                        raise bv.DataIntegrityError(f"checksum mismatch for {name}")
                    path.write_bytes(blob)
                paths.append(path)
            return paths
        except (httpx.HTTPError, bv.DataIntegrityError) as exc:
            raise FeedUnavailable(f"daily archive refresh failed: {exc}") from exc
        finally:
            if self.client is None:
                c.close()

    def closed_bars(self, symbol: str, timeframe: str, now: datetime, lookback: int) -> pd.DataFrame:
        try:
            base, _ = load_dataset(self.data_dir, symbol, timeframe)
        except FileNotFoundError as exc:
            raise FeedUnavailable(str(exc)) from exc
        files = self.refresh(symbol, timeframe, base.index.max().normalize())
        parts = [base[OHLCV_COLUMNS]]
        for f in files:
            parts.append(bv.parse_archive(f)[OHLCV_COLUMNS])
        df = pd.concat(parts).sort_index(kind="stable")
        df = df[~df.index.duplicated(keep="last")]
        freq = pd.Timedelta(TIMEFRAME_FREQ[timeframe])
        df = df[(df.index - df.index.normalize()) % freq == pd.Timedelta(0)]   # same off-grid quarantine as datasets
        return _closed(df, timeframe, now, lookback)
