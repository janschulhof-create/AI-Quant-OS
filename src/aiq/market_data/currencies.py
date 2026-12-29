"""Currency futures with real exchange rates as a study panel (docs/STUDY_PROTOCOL_V2.md section 15).

Returns come from the futures files of study v2-005 (futures.py), so interest differences and rolls are included. The only new
input is `real_rate`: the log price of a currency in dollars, corrected for consumer prices in both countries, as known that day:
- exchange rate: the average of the last COMPLETE month (Federal Reserve H.10), used from the first day of the next one;
- consumer prices: the yearly index (World Bank) of a year counts as known from the first of April of the next year.
Both files run into the sealed holdout. Later rows are dropped by their date alone, before any number in them is read.
"""
from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path

import numpy as np
import pandas as pd

from . import binance_vision as bv
from . import futures
from .panel import HOLDOUT_START, store

SOURCE = "currencies"
REPO_URL = "https://raw.githubusercontent.com/datasets"
CPI_KNOWN_FROM_MONTH = 4         # of the next year


def fetch_prices(cfg: dict, raw: Path, download: bool) -> dict[str, bytes]:
    """The two pinned files, `rates` and `cpi`, each checked by its SHA-256."""
    out = {}
    for key, f in cfg.items():
        path = raw / f["repo"] / f["commit"] / Path(f["path"]).name
        blob = path.read_bytes() if path.exists() else b""
        if hashlib.sha256(blob).hexdigest() != f["sha256"]:
            if not download:
                raise FileNotFoundError(f"{path} missing or changed; run without --offline")
            with bv._client() as client:
                blob = bv._get(client, f"{REPO_URL}/{f['repo']}/{f['commit']}/{f['path']}")
            if hashlib.sha256(blob).hexdigest() != f["sha256"]:
                raise bv.DataIntegrityError(f"{f['path']}: not the file named in the study configuration")
            path.parent.mkdir(parents=True, exist_ok=True)
            bv._atomic_write(path, blob)
        out[key] = blob
    return out


def _table(blob: bytes, date: str, value: str, before: str) -> pd.DataFrame:
    """Rows = dates, columns = countries. A row dated `before` or later is skipped without reading its number."""
    cells: dict[str, dict[str, float]] = {}
    for row in csv.DictReader(io.StringIO(blob.decode("utf-8"))):
        if row[date] >= before or not row[value].strip():
            continue
        column = cells.setdefault(row["Country"], {})
        if row[date] in column:
            raise bv.DataIntegrityError(f"{row['Country']} {row[date]} is listed twice")
        column[row[date]] = float(row[value])
    out = pd.DataFrame(cells).sort_index()
    if (out <= 0).any().any() or not np.isfinite(out.to_numpy()[out.notna().to_numpy()]).all():
        raise bv.DataIntegrityError("rates and price levels must be above zero")
    return out


def real_rates(rates_csv: bytes, cpi_csv: bytes, cfg: dict, days: pd.DatetimeIndex) -> pd.DataFrame:
    """Log real price of each currency in dollars, per day, as known that day. Higher = dearer currency."""
    limit = min(days[-1] + pd.Timedelta(days=1), HOLDOUT_START)
    monthly = _table(rates_csv, "Date", "Exchange rate", limit.strftime("%Y-%m-01"))          # the running month is not complete
    cpi = _table(cpi_csv, "Year", "CPI", str(limit.year))
    month = pd.PeriodIndex(monthly.index, freq="M")
    if len(month) != month[-1].ordinal - month[0].ordinal + 1 or (pd.Index(cpi.index.astype(int)).diff()[1:] != 1).any():
        raise bv.DataIntegrityError("a month or a year is missing")
    today = pd.PeriodIndex(days.tz_localize(None), freq="M")
    rate_row = today - 1
    cpi_year = (days.year - 1 - (days.month < CPI_KNOWN_FROM_MONTH)).astype(str)
    prices = np.log(cpi).reindex(cpi_year)
    out = {}
    for name, c in cfg["countries"].items():
        per_dollar = monthly[c["rate"]]
        if "before" in c:                                    # the euro continues the German mark at the fixed conversion rate
            per_dollar = per_dollar.fillna(monthly[c["before"]] / c["conversion"])
        spot = pd.Series(-np.log(per_dollar.to_numpy()), index=month).reindex(rate_row).to_numpy()
        real = spot + prices[c["cpi"]].to_numpy() - prices["United States"].to_numpy()
        if "since" in c:                                     # price levels from before a currency reform do not fit the new money
            real[days < pd.Timestamp(c["since"], tz="UTC")] = np.nan
        out[f"FX {name}"] = real
    frame = pd.DataFrame(out, index=days).round(12)          # processors differ in the last digit of a logarithm
    return frame.where(frame.notna(), np.nan)                # one bit pattern for a missing value; both keep the id stable


def build(data_dir: Path, cfg: dict, name: str, download: bool = True) -> dict:
    if sorted(cfg["countries"]) != sorted(m for group in cfg["markets"].values() for m in group):
        raise ValueError("every currency needs its country and the other way round")
    frames, rates, stocks = futures.load_markets(data_dir, cfg, download)
    blobs = fetch_prices(cfg["price_files"], data_dir / "raw" / SOURCE, download)
    days = futures.panel_days(frames, cfg)
    real = real_rates(blobs["rates"], blobs["cpi"], cfg, days)
    panel = futures.to_panel(frames, rates, stocks, cfg, {"real_rate": real})
    return store(panel, data_dir, name, {
        "dataset_id": panel.dataset_id, "source": SOURCE, "instruments": panel.close.shape[1], "days": len(panel.close),
        "start": str(panel.close.index[0]), "end": str(panel.close.index[-1]),
        "split_pairs": [], "left_out": {}, "data_config": cfg})
