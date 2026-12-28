"""Historical spot klines from Binance's public data archive (data.binance.vision).

Served from the archive's S3 origin. Every archive is verified against Binance's published
SHA-256 CHECKSUM file before it is accepted. Raw archives are stored unmodified.

Timestamp semantics: column 0 is the bar OPEN time. Archives up to 2024 use milliseconds,
archives from 2025-01 onwards use microseconds; both are normalised to UTC pandas timestamps.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import os
import re
import tempfile
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path

try:  # POSIX advisory lock; the orchestrator and CLI run in Linux containers
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX hosts fall back to no cross-process lock
    fcntl = None  # type: ignore[assignment]

import httpx
import pandas as pd

BASE_URL = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
SOURCE_ID = "binance_spot_public_archive"
RAW_COLUMNS = ["open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume",
               "trades", "taker_buy_base", "taker_buy_quote", "ignore"]
_KEY_RE = re.compile(r"<Key>([^<]+)</Key>")
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{5,20}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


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


FUNDING, PERP_BARS = "funding", "perp_1d"     # pseudo-timeframes: funding rates / daily bars of the USDT-margined perpetual


def archive_prefix(symbol: str, timeframe: str) -> str:
    if timeframe == FUNDING:
        return f"data/futures/um/monthly/fundingRate/{symbol}/"
    if timeframe == PERP_BARS:
        return f"data/futures/um/monthly/klines/{symbol}/1d/"
    return f"data/spot/monthly/klines/{symbol}/{timeframe}/"


def list_monthly_archives(symbol: str, timeframe: str, client: httpx.Client | None = None) -> list[str]:
    if not _SYMBOL_RE.match(symbol):
        raise ValueError(f"invalid symbol {symbol!r}")
    prefix = archive_prefix(symbol, timeframe)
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


def _atomic_write(path: Path, data: bytes) -> None:
    """Write via a temporary file in the same directory and os.replace, so readers never see a partial file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def _parse_checksum(raw: bytes | str) -> str | None:
    """Return the SHA-256 hex digest from a CHECKSUM file body, or None if it is empty or malformed."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    parts = text.split()
    if not parts:
        return None
    digest = parts[0].strip().lower()
    return digest if _SHA256_RE.match(digest) else None


@contextlib.contextmanager
def _download_lock(out_dir: Path) -> Iterator[None]:
    """Serialise concurrent downloads of one symbol/timeframe (e.g. manual data-build vs data_refresh)."""
    if fcntl is None:  # pragma: no cover
        yield
        return
    with open(out_dir / ".download.lock", "a+b") as lockf:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lockf, fcntl.LOCK_UN)


def _expected_checksum(client: httpx.Client, key: str, checksum_path: Path) -> str:
    if checksum_path.exists():
        cached = _parse_checksum(checksum_path.read_bytes())
        if cached is not None:
            return cached
        # empty or truncated cache (e.g. an interrupted earlier write): treat as missing and fetch again
    body = _get(client, f"{BASE_URL}/{key}.CHECKSUM")
    expected = _parse_checksum(body)
    if expected is None:
        raise DataIntegrityError(f"invalid CHECKSUM file for {key}")
    _atomic_write(checksum_path, body)
    return expected


def list_symbols(quote: str = "USDT", client: httpx.Client | None = None,
                 prefix: str = "data/spot/monthly/klines/") -> list[str]:
    """Every pair the archive has ever published for `quote`, INCLUDING delisted pairs (no survivorship bias)."""
    marker, found = "", set()
    own = client is None
    client = client or _client()
    try:
        for _ in range(100):
            body = _get(client, f"{BASE_URL}?delimiter=/&prefix={prefix}&marker={marker}").decode()
            page = re.findall(rf"<Prefix>{prefix}([^<]+)/</Prefix>", body)
            found.update(page)
            if "<IsTruncated>true" not in body:
                return sorted(s for s in found if s.endswith(quote) and _SYMBOL_RE.match(s))
            nxt = re.findall(r"<NextMarker>([^<]+)</NextMarker>", body)
            if not nxt or nxt[0] == marker:
                break
            marker = nxt[0]
    finally:
        if own:
            client.close()
    raise DataIntegrityError("symbol listing did not terminate")


def archive_month(name: str) -> str:
    """'BTCUSDT-1d-2024-12.zip' -> '2024-12'."""
    return name.removesuffix(".zip")[-7:]


def download_archives(symbol: str, timeframe: str, raw_dir: Path, last_month: str | None = None) -> list[dict]:
    """Download (or reuse) every monthly archive, verifying checksums. Returns file manifest entries.
    `last_month` ('YYYY-MM', inclusive): later archives (e.g. the sealed holdout) are never requested.

    Files are written atomically and one process at a time per symbol/timeframe, so a concurrent
    run never reads a partially written archive or CHECKSUM file.
    """
    out_dir = raw_dir / SOURCE_ID / symbol / timeframe
    out_dir.mkdir(parents=True, exist_ok=True)
    entries: list[dict] = []
    with _client() as client, _download_lock(out_dir):
        for key in list_monthly_archives(symbol, timeframe, client):
            name = key.rsplit("/", 1)[1]
            if last_month is not None and archive_month(name) > last_month:
                continue
            path = out_dir / name
            expected = _expected_checksum(client, key, out_dir / (name + ".CHECKSUM"))
            if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                blob = _get(client, f"{BASE_URL}/{key}")
                actual = hashlib.sha256(blob).hexdigest()
                if actual != expected:
                    raise DataIntegrityError(f"checksum mismatch for {name}: {actual} != {expected}")
                _atomic_write(path, blob)
            entries.append({"file": name, "sha256": expected})
    return entries


def _to_utc(values: pd.Series) -> pd.DatetimeIndex:
    v = values.astype("int64")
    # >= 1e15 means microseconds (2025+ archives); otherwise milliseconds.
    us = v.where(v >= 10**15, v * 1000)
    return pd.DatetimeIndex(pd.to_datetime(us, unit="us", utc=True))


def _read_csv(path: Path) -> bytes:
    with zipfile.ZipFile(path) as zf:
        names = [n for n in zf.namelist() if n.endswith(".csv")]
        if len(names) != 1:
            raise DataIntegrityError(f"{path.name}: expected one csv, got {names}")
        return zf.read(names[0])


def parse_funding(path: Path) -> pd.Series:
    """Funding rates indexed by settlement time (UTC). A rate is known when it settles."""
    df = pd.read_csv(io.BytesIO(_read_csv(path)))
    if not {"calc_time", "last_funding_rate"} <= set(df.columns):
        raise DataIntegrityError(f"{path.name}: unexpected columns {list(df.columns)}")
    return pd.Series(df["last_funding_rate"].to_numpy(dtype=float), index=_to_utc(df["calc_time"]), name="funding")


def parse_archive(path: Path, taker_buy: bool = False) -> pd.DataFrame:
    df = pd.read_csv(io.BytesIO(_read_csv(path)), header=None)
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
    if taker_buy:
        out["taker_buy_quote"] = df["taker_buy_quote"].astype(float)
    out.index = _to_utc(df["open_time"])
    out.index.name = "ts"
    return out


def load_raw(symbol: str, timeframe: str, raw_dir: Path) -> pd.DataFrame:
    files = sorted((raw_dir / SOURCE_ID / symbol / timeframe).glob("*.zip"))
    if not files:
        raise FileNotFoundError(f"no raw archives for {symbol} {timeframe}")
    return pd.concat([parse_archive(f) for f in files]).sort_index(kind="stable")
