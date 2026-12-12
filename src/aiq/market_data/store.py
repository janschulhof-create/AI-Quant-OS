"""Processed dataset storage (Parquet) with content-addressed dataset versions.

Raw archives live in data/raw/ (immutable); processed data in data/processed/. A dataset version id is
the SHA-256 of the canonical processed bytes, so any change in content yields a new id.
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pandas as pd

from . import binance_vision
from .models import OHLCV_COLUMNS, TIMEFRAME_FREQ
from .quality import validate_ohlcv


def dataset_hash(df: pd.DataFrame) -> str:
    h = hashlib.sha256()
    h.update(df.index.asi8.tobytes())
    for col in OHLCV_COLUMNS:
        h.update(df[col].to_numpy().tobytes())
    return h.hexdigest()


def processed_path(data_dir: Path, symbol: str, timeframe: str) -> Path:
    return data_dir / "processed" / binance_vision.SOURCE_ID / symbol / f"{timeframe}.parquet"


def build_dataset(data_dir: Path, symbol: str, timeframe: str, download: bool = True) -> dict:
    raw_dir = data_dir / "raw"
    files = binance_vision.download_archives(symbol, timeframe, raw_dir) if download else []
    df = binance_vision.load_raw(symbol, timeframe, raw_dir)
    # Quarantine (drop, never shift or interpolate) bars whose open time is not on the timeframe grid.
    # Known case: 43 BTCUSDT 1h bars offset by 28m14.789s after Binance's 2018-02-08/09 outage.
    freq = pd.Timedelta(TIMEFRAME_FREQ[timeframe])
    off_grid = (df.index - df.index.normalize()) % freq != pd.Timedelta(0)
    quarantined = [str(t) for t in df.index[off_grid]]
    df = df[~off_grid]
    report = validate_ohlcv(df, symbol, timeframe)
    if report.fatal:
        raise binance_vision.DataIntegrityError(f"fatal data quality issues: {report.to_dict()}")
    df = df[OHLCV_COLUMNS]
    ds_id = dataset_hash(df)
    path = processed_path(data_dir, symbol, timeframe)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path)
    manifest = {
        "dataset_id": ds_id, "source": binance_vision.SOURCE_ID, "symbol": symbol, "timeframe": timeframe,
        "timestamp_semantics": "bar open time, UTC", "built_at": datetime.now(UTC).isoformat(),
        "quality": report.to_dict(),
        "quarantined_off_grid_bars": quarantined, "raw_files": files or "not re-verified (download=False)",
    }
    path.with_suffix(".manifest.json").write_text(json.dumps(manifest, indent=2, default=str))
    return manifest


def load_dataset(data_dir: Path, symbol: str, timeframe: str) -> tuple[pd.DataFrame, str]:
    """Load processed data and recompute its version id (detects tampering with the stored file)."""
    path = processed_path(data_dir, symbol, timeframe)
    if not path.exists():
        raise FileNotFoundError(f"dataset missing: {path}. Run `aiq data build` first.")
    df = pd.read_parquet(path)
    manifest = json.loads(path.with_suffix(".manifest.json").read_text())
    ds_id = dataset_hash(df)
    if ds_id != manifest["dataset_id"]:
        raise binance_vision.DataIntegrityError(f"dataset hash mismatch for {path}")
    return df, ds_id


def query(data_dir: Path, sql: str) -> pd.DataFrame:
    """Ad-hoc analytics over processed Parquet with DuckDB, e.g. FROM 'data/processed/**/*.parquet'."""
    with duckdb.connect() as con:
        return con.execute(sql).df()
