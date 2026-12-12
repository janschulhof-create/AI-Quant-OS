"""Historical spot klines from Binance's public data archive (data.binance.vision).

Served from the archive's S3 origin. Every archive is verified against Binance's published
SHA-256 CHECKSUM file before it is accepted. Raw archives are stored unmodified.

Timestamp semantics: column 0 is the bar OPEN time. Archives up to 2024 use milliseconds,
archives from 2025-01 onwards use microseconds; both are normalised to UTC pandas timestamps.
"""
from __future__ import annotations

import hashlib
import io
import re
import time
import zipfile
from pathlib import Path

import httpx
import pandas as pd

BASE_URL = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
SOURCE_ID = "binance_spot_public_archive"
RAW_COLUMNS = ["open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume",
               "trades", "taker_buy_base", "taker_buy_quote", "ignore"]
_KEY_RE = re.compile(r"<Key>([^<]+)</Key>")
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{5,20}$")


class DataIntegrityError(RuntimeError):
    pass


def _client() -> httpx.Client:
    return httpx.Client(timeout=60.0, follow_redirects=False)


def _get(client: httpx.Client, url: str, attempts: int = 4) -> bytes:
    last: Exception | None = None
    for i in range(attempts):  # bounded retries with backoff
        try:
            r = client.get(url)
            r.raise_for_status()
            return r.content
        except httpx.HTTPError as exc:
            last = exc
            time.sleep(min(2 ** i, 10))
    raise DataIntegrityError(f"download failed after {attempts} attempts: {url}: {last}")


def list_monthly_archives(symbol: str, timeframe: str, client: httpx.Client | None = None) -> list[str]:
    if not _SYMBOL_RE.match(symbol):
        raise ValueError(f"invalid symbol {symbol!r}")
    prefix = f"data/spot/monthly/klines/{symbol}/{timeframe}/"
    own = client is None
    client = client or _client()
    try:
        body = _get(client, f"{BASE_URL}?delimiter=/&prefix={prefix}").decode()
    finally:
        if own:
            client.close()
    if "<IsTruncated>true" in body:
        raise DataIntegrityError("archive listing truncated; pagination not implemented")
    return sorted(k for k in _KEY_RE.findall(body) if k.endswith(".zip"))


def download_archives(symbol: str, timeframe: str, raw_dir: Path) -> list[dict]:
    """Download (or reuse) every monthly archive, verifying checksums. Returns file manifest entries."""
    out_dir = raw_dir / SOURCE_ID / symbol / timeframe
    out_dir.mkdir(parents=True, exist_ok=True)
    entries: list[dict] = []
    with _client() as client:
        for key in list_monthly_archives(symbol, timeframe, client):
            name = key.rsplit("/", 1)[1]
            path = out_dir / name
            checksum_path = out_dir / (name + ".CHECKSUM")
            if not checksum_path.exists():
                checksum_path.write_bytes(_get(client, f"{BASE_URL}/{key}.CHECKSUM"))
            expected = checksum_path.read_text().split()[0].strip().lower()
            if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                blob = _get(client, f"{BASE_URL}/{key}")
                actual = hashlib.sha256(blob).hexdigest()
                if actual != expected:
                    raise DataIntegrityError(f"checksum mismatch for {name}: {actual} != {expected}")
                path.write_bytes(blob)
            entries.append({"file": name, "sha256": expected})
    return entries


def _to_utc(values: pd.Series) -> pd.DatetimeIndex:
    v = values.astype("int64")
    # >= 1e15 means microseconds (2025+ archives); otherwise milliseconds.
    us = v.where(v >= 10**15, v * 1000)
    return pd.DatetimeIndex(pd.to_datetime(us, unit="us", utc=True))


def parse_archive(path: Path) -> pd.DataFrame:
    with zipfile.ZipFile(path) as zf:
        names = [n for n in zf.namelist() if n.endswith(".csv")]
        if len(names) != 1:
            raise DataIntegrityError(f"{path.name}: expected one csv, got {names}")
        raw = zf.read(names[0])
    df = pd.read_csv(io.BytesIO(raw), header=None)
    if isinstance(df.iloc[0, 0], str):  # some archives carry a header row
        df = df.iloc[1:].reset_index(drop=True)
    if df.shape[1] != len(RAW_COLUMNS):
        raise DataIntegrityError(f"{path.name}: unexpected column count {df.shape[1]}")
    df.columns = RAW_COLUMNS
    out = pd.DataFrame({
        "open": df["open"].astype(float), "high": df["high"].astype(float),
        "low": df["low"].astype(float), "close": df["close"].astype(float),
        "volume": df["volume"].astype(float), "quote_volume": df["quote_volume"].astype(float),
        "trades": df["trades"].astype("int64"),
    })
    out.index = _to_utc(df["open_time"])
    out.index.name = "ts"
    return out


def load_raw(symbol: str, timeframe: str, raw_dir: Path) -> pd.DataFrame:
    files = sorted((raw_dir / SOURCE_ID / symbol / timeframe).glob("*.zip"))
    if not files:
        raise FileNotFoundError(f"no raw archives for {symbol} {timeframe}")
    return pd.concat([parse_archive(f) for f in files]).sort_index(kind="stable")
