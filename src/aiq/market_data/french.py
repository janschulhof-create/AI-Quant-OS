"""Stock portfolios of the Kenneth R. French data library as study panels (docs/STUDY_PROTOCOL_V2.md sections 10 and 11).

US industries, built by the library from CRSP: value-weighted daily returns of all NYSE, AMEX and NASDAQ stocks per industry,
including companies that were later delisted. Only the ARCHIVED December-2024 edition is used: it ends before the sealed
holdout. The library is copyrighted by Eugene F. Fama and Kenneth R. French: its files stay in the gitignored data directory and
are never committed.

The library has returns, not prices, so the panel holds growth indices of returns IN EXCESS of the T-bill rate. Cash then earns
exactly zero and every Sharpe ratio is an excess-return Sharpe. There are no opening prices either: `open` equals `close`, so an
order decided at one close is filled at the NEXT listed close, a full trading day later in the US files.

Regions outside the US (built from Bloomberg, in US dollars) exist only in the current edition, which runs into the sealed
holdout. Their rows after `last_day` are dropped as text, by their date alone, before any number in them is read. These
files list every weekday: on a local holiday a region shows only the currency move, and a fill then happens at the last local
price.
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
REGIONS = "french_regions"
REGIONS_URL = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp"      # replaced by a new edition every few weeks
VALUE_WEIGHTED = "Average Value Weighted Returns -- Daily"
FACTORS = "french_factors"
FACTOR_EXTRAS = ("roll", "cost", "traded", "holding")
UNLIMITED = 1e15                 # no volume in the library; orders of the simulated 100,000 USD are tiny for an industry


def _fetch(cfg: dict, raw: Path, download: bool, base_url: str = BASE_URL) -> dict[str, bytes]:
    out = {}
    raw.mkdir(parents=True, exist_ok=True)
    with bv._client() as client:
        for name, sha in cfg["files"].items():
            path = raw / name
            blob = path.read_bytes() if path.exists() else b""
            if hashlib.sha256(blob).hexdigest() != sha:
                if not download:
                    raise FileNotFoundError(f"{path} missing or changed; run without --offline")
                blob = bv._get(client, f"{base_url}/{name}")
                if hashlib.sha256(blob).hexdigest() != sha:
                    raise bv.DataIntegrityError(f"{name}: not the file named in the study configuration")
                bv._atomic_write(path, blob)
            out[name] = blob
    return out


def parse_daily(blob: bytes, section: str | None = None, last_day: str | None = None) -> pd.DataFrame:
    """Daily table in PERCENT, missing values as NaN. `section`: title line above the table when a file has several.
    `last_day` (YYYY-MM-DD): later rows are skipped without reading their numbers. Rows of the sealed holdout always are."""
    sealed = (HOLDOUT_START - pd.Timedelta(days=1)).strftime("%Y%m%d")
    limit = min(last_day.replace("-", ""), sealed) if last_day else sealed
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        lines = z.read(z.namelist()[0]).decode("latin1").splitlines()
    start = 0
    if section is not None:
        found = [i for i, line in enumerate(lines) if line.strip() == section]
        if len(found) != 1:
            raise bv.DataIntegrityError(f"section {section!r} found {len(found)} times")
        start = found[0] + 1
    head = next(i for i in range(start, len(lines)) if lines[i].strip().startswith(","))
    cols = [c.strip() for c in lines[head].split(",")[1:]]
    days, rows = [], []
    for line in lines[head + 1:]:
        cells = line.split(",")
        if not (len(cells[0].strip()) == 8 and cells[0].strip().isdigit()):
            break                                               # blank line: end of this table
        if cells[0].strip() > limit:
            continue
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


def regions(blobs: dict[str, bytes], cfg: dict) -> pd.DataFrame:
    """Size and book-to-market portfolios of all regions side by side, only the configured size groups."""
    parts = []
    for region, file in cfg["regions"].items():
        df = parse_daily(blobs[file], VALUE_WEIGHTED, cfg["last_day"])
        df = df[[c for c in df.columns if c.split()[0] in cfg["size_groups"]]]
        if df.shape[1] != cfg["portfolios_per_region"]:
            raise bv.DataIntegrityError(f"{file}: {df.shape[1]} portfolios instead of {cfg['portfolios_per_region']}")
        parts.append(df.add_prefix(f"{region} "))
    if any(not p.index.equals(parts[0].index) for p in parts):
        raise bv.DataIntegrityError("the regions cover different days")
    return pd.concat(parts, axis=1)


def factors_panel(tables: dict[str, pd.DataFrame], world: pd.DataFrame, cfg: dict) -> Panel:
    """Long-short stock portfolios as markets of the long-short engine. `tables`: per region the daily factor table in percent;
    `world`: that of the markets outside the US. A factor return is long minus short, so it is already free of the T-bill rate.
    Costs: `holding` (borrowing the stocks sold short) is paid every day; `cost` (both legs) is paid on every change of the
    position and, through `roll`, twice on the first weekday of each July on the share of the stocks assumed to be replaced
    (`replaced_each_july`), because the library builds the portfolios anew at the end of June."""
    if tuple(cfg["extras"]) != FACTOR_EXTRAS:
        raise ValueError(f"data.extras must be {list(FACTOR_EXTRAS)}")
    start = pd.Timestamp(cfg["first_day"], tz="UTC")
    for df in (*tables.values(), world):
        if df.index[-1] >= HOLDOUT_START:
            raise bv.DataIntegrityError("the file reaches into the sealed holdout (2025-01-01 ->)")
        if df.isna().any().any() or (df[["Mkt-RF", *cfg["factors"]]].abs() > 50).any().any():
            raise bv.DataIntegrityError("missing or implausible daily return")
    days = pd.bdate_range(start, max(df.index[-1] for df in tables.values()), name="ts")
    # US exchanges traded on some Saturdays long ago; nothing in the files used here falls on one, and none may be lost silently
    if any(not df.index[df.index >= start].isin(days).all() for df in (*tables.values(), world)):
        raise bv.DataIntegrityError("a return falls on a weekend")
    ret = pd.DataFrame({f"{region} {f}": df[f] / 100 for region, df in tables.items() for f in cfg["factors"]}).reindex(days)
    traded = ret.notna()
    begun = traded.cumsum() > 0
    close = (100 * (1 + ret.fillna(0.0)).cumprod()).where(begun)
    first_july = (days.month == 7) & (np.r_[0, days.month[:-1]] != 7)
    roll = pd.DataFrame({c: first_july * float(cfg["replaced_each_july"][c.split()[1]]) for c in ret.columns}, index=days)
    cost = pd.DataFrame({c: 2 * cfg["cost_per_leg"][c.split()[0]] for c in ret.columns}, index=days)
    for until, factor in sorted(cfg["early_cost_factors"].items(), reverse=True):
        early = days < pd.Timestamp(until, tz="UTC")
        cost[early] = pd.DataFrame({c: 2 * cfg["cost_per_leg"][c.split()[0]] * factor for c in ret.columns}, index=days[early])
    extra = {"roll": roll, "cost": cost.where(begun), "traded": traded.astype(float),
             "holding": pd.DataFrame(cfg["borrow_per_year"] / 261, index=days, columns=ret.columns).where(begun)}
    volume = pd.DataFrame(UNLIMITED, index=days, columns=ret.columns).where(begun)
    us = (tables["US"]["Mkt-RF"] / 100).reindex(days)
    both = pd.DataFrame({"us": us, "other": (world["Mkt-RF"] / 100).reindex(days)})
    both["other"] = both["other"].where(days < world.index[0], both["other"].fillna(0.0))
    level = 100 * (1 + us.fillna(0.0)).cumprod()
    everywhere = 100 * (1 + both.assign(us=us.fillna(0.0)).mean(axis=1)).cumprod()      # the US alone until the others begin
    bench = pd.DataFrame({"open": level, "close": level, "world": everywhere})
    return Panel(close.copy(), close, volume, bench, panel_hash([close, close, volume, bench, *extra.values()]),
                 {"data_config": cfg}, extra)


def _build_factors(data_dir: Path, cfg: dict, download: bool) -> Panel:
    raw = data_dir / "raw" / FACTORS
    us = _fetch({"files": cfg["us_file"]}, raw, download)
    others = _fetch({"files": cfg["files"]}, raw, download, REGIONS_URL)
    tables = {"US": parse_daily(next(iter(us.values())), last_day=cfg["last_day"])}
    tables |= {region: parse_daily(others[file], last_day=cfg["last_day"]) for region, file in cfg["regions"].items()}
    return factors_panel(tables, parse_daily(others[cfg["world_file"]], last_day=cfg["last_day"]), cfg)


def build(data_dir: Path, cfg: dict, name: str, download: bool = True) -> dict:
    source = cfg["source"]
    if source == FACTORS:
        panel = _build_factors(data_dir, cfg, download)
        moves = panel.close.pct_change(fill_method=None)
        return store(panel, data_dir, name, {
            "dataset_id": panel.dataset_id, "source": source, "instruments": panel.close.shape[1], "days": len(panel.close),
            "start": str(panel.close.index[0]), "end": str(panel.close.index[-1]),
            "largest_abs_daily_return": float(moves.abs().max().max()), "split_pairs": [], "left_out": {}, "data_config": cfg})
    blobs = _fetch(cfg, data_dir / "raw" / source, download, REGIONS_URL if source == REGIONS else BASE_URL)
    ind = regions(blobs, cfg) if source == REGIONS else parse_daily(blobs[cfg["industries_file"]], VALUE_WEIGHTED)
    panel = to_panel(ind, parse_daily(blobs[cfg["factors_file"]], last_day=cfg.get("last_day")), cfg)
    return store(panel, data_dir, name, {
        "dataset_id": panel.dataset_id, "source": source, "instruments": panel.close.shape[1], "days": len(panel.close),
        "start": str(panel.close.index[0]), "end": str(panel.close.index[-1]),
        "largest_abs_daily_return": float(np.abs(panel.close.pct_change().to_numpy()[1:]).max()),
        "split_pairs": [], "left_out": {}, "data_config": cfg})
