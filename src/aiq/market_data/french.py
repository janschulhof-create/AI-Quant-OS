"""US industry portfolios of the Kenneth R. French data library as a study panel (docs/STUDY_PROTOCOL_V2.md section 10).

Built by the library from CRSP: value-weighted daily returns of all NYSE, AMEX and NASDAQ stocks per industry, including companies
that were later delisted. Only the ARCHIVED December-2024 edition is used: it ends before the sealed holdout. The library is
copyrighted by Eugene F. Fama and Kenneth R. French: its files stay in the gitignored data directory and are never committed.

The library has returns, not prices, so the panel holds growth indices of returns IN EXCESS of the T-bill rate. Cash then earns
exactly zero and every Sharpe ratio is an excess-return Sharpe. There are no opening prices either: `open` equals `close`, so an
order decided at one close is filled at the NEXT day's close, a full trading day later.
"""
from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

from . import binance_vision as bv
from .panel import HOLDOUT_START, Panel, panel_hash, store

SOURCE = "french_industries"
BASE_URL = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp_202412"
UNLIMITED = 1e15                 # no volume in the library; orders of the simulated 100,000 USD are tiny for an industry


def _fetch(cfg: dict, raw: Path, download: bool) -> dict[str, bytes]:
    out = {}
    raw.mkdir(parents=True, exist_ok=True)
    with bv._client() as client:
        for name, sha in cfg["files"].items():
            path = raw / name
            blob = path.read_bytes() if path.exists() else b""
            if hashlib.sha256(blob).hexdigest() != sha:
                if not download:
                    raise FileNotFoundError(f"{path} missing or changed; run without --offline")
                blob = bv._get(client, f"{BASE_URL}/{name}")
                if hashlib.sha256(blob).hexdigest() != sha:
                    raise bv.DataIntegrityError(f"{name}: not the file named in the study configuration")
                bv._atomic_write(path, blob)
            out[name] = blob
    return out


def parse_daily(blob: bytes, section: str | None = None) -> pd.DataFrame:
    """Daily table in PERCENT, missing values as NaN. `section`: title line above the table when a file has several."""
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        lines = z.read(z.namelist()[0]).decode("latin1").splitlines()
    start = 0
    if section is not None:
        found = [i for i, line in enumerate(lines) if line.strip() == section]
        if len(found) != 1:
            raise bv.DataIntegrityError(f"section {section!r} found {len(found)} times")
        start = found[0] + 1
    head = next(i for i in range(start, len(lines)) if lines[i].startswith(","))
    cols = [c.strip() for c in lines[head].split(",")[1:]]
    days, rows = [], []
    for line in lines[head + 1:]:
        cells = line.split(",")
        if not (len(cells[0].strip()) == 8 and cells[0].strip().isdigit()):
            break                                               # blank line: end of this table
        days.append(cells[0].strip())
        rows.append([float(x) for x in cells[1:]])
    df = pd.DataFrame(rows, index=pd.DatetimeIndex(pd.to_datetime(days, format="%Y%m%d", utc=True), name="ts"), columns=cols)
    if not df.index.is_monotonic_increasing or df.index.has_duplicates:
        raise bv.DataIntegrityError("days are not unique and increasing")
    return df.mask(df <= -99)


def to_panel(industries: pd.DataFrame, factors: pd.DataFrame, cfg: dict) -> Panel:
    start = pd.Timestamp(cfg["first_day"], tz="UTC")
    for df in (industries, factors):
        if df.index[-1] >= HOLDOUT_START:
            raise bv.DataIntegrityError("the file reaches into the sealed holdout (2025-01-01 ->)")
    ind, fac = industries[industries.index >= start], factors[factors.index >= start]
    if not ind.index.equals(fac.index):
        raise bv.DataIntegrityError("industry and factor files cover different days")
    if ind.isna().any().any() or fac[["Mkt-RF", "RF"]].isna().any().any():
        raise bv.DataIntegrityError("missing returns after first_day")
    excess = ind.sub(fac["RF"], axis=0) / 100
    if (excess.abs() > 0.5).any().any():
        raise bv.DataIntegrityError("implausible daily return")
    close = 100 * (1 + excess).cumprod()
    market = 100 * (1 + fac["Mkt-RF"] / 100).cumprod()
    volume = pd.DataFrame(UNLIMITED, index=close.index, columns=close.columns)
    bench = pd.DataFrame({"open": market, "close": market})
    return Panel(close.copy(), close, volume, bench, panel_hash([close, close, volume, bench]), {"data_config": cfg})


def build(data_dir: Path, cfg: dict, name: str, download: bool = True) -> dict:
    blobs = _fetch(cfg, data_dir / "raw" / SOURCE, download)
    ind = parse_daily(blobs[cfg["industries_file"]], "Average Value Weighted Returns -- Daily")
    panel = to_panel(ind, parse_daily(blobs[cfg["factors_file"]]), cfg)
    return store(panel, data_dir, name, {
        "dataset_id": panel.dataset_id, "source": SOURCE, "instruments": panel.close.shape[1], "days": len(panel.close),
        "start": str(panel.close.index[0]), "end": str(panel.close.index[-1]),
        "largest_abs_daily_return": float(np.abs(panel.close.pct_change().to_numpy()[1:]).max()),
        "split_pairs": [], "left_out": {}, "data_config": cfg})
