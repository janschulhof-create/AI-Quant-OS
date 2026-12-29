"""Futures markets of the public pysystemtrade repository as a study panel (docs/STUDY_PROTOCOL_V2.md section 13).

Daily prices of futures contracts since about 1970, collected by Rob Carver and published under the GPL-3 with his
backtesting library. One pinned commit is read; its prices end in March 2024, before the sealed holdout. The files stay in
the gitignored data directory and are never committed.

Per market and weekday the panel holds an index of the return of the held contract. A futures position needs no purchase
price, so this is already a return in excess of the T-bill rate. Rolling from one contract to the next earns nothing:
`adjusted_prices_csv` joins the contracts at the prices of the same day. There are no opening prices, so `open` equals
`close` and orders fill at the NEXT close. Extra inputs: `carry` (annualised price difference between two contracts, positive
when the later one is cheaper), `roll` (1 on the day the held contract changes), `cost` (half of the bid-ask spread plus
commission, as a share of the price) and `traded` (1 on days with a price).
"""
from __future__ import annotations

import hashlib
import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from . import binance_vision as bv
from .panel import HOLDOUT_START, Panel, panel_hash, store

SOURCE = "futures"
REPO_URL = "https://raw.githubusercontent.com/robcarver17/pysystemtrade"
CONFIG_FILES = ("csvconfig/instrumentconfig.csv", "csvconfig/spreadcosts.csv")
EXTRAS = ("carry", "roll", "cost", "traded")
UNLIMITED = 1e15                 # no volume in the source


def file_names(cfg: dict) -> list[str]:
    markets = sorted(m for group in cfg["markets"].values() for m in group)
    if len(set(markets)) != len(markets):
        raise ValueError("a market is listed twice")
    return [*CONFIG_FILES, *(f"{kind}/{m}.csv" for kind in ("adjusted_prices_csv", "multiple_prices_csv") for m in markets)]


def files_digest(blobs: dict[str, bytes]) -> str:
    lines = [f"{hashlib.sha256(blobs[n]).hexdigest()}  {n}" for n in sorted(blobs)]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def _fetch(cfg: dict, raw: Path, download: bool, workers: int = 12) -> dict[str, bytes]:
    """All files of the pinned commit; together they must have the digest named in the study configuration."""
    base = raw / cfg["commit"]

    def one(name: str) -> tuple[str, bytes]:
        path = base / name
        if path.exists():
            return name, path.read_bytes()
        if not download:
            raise FileNotFoundError(f"{path} missing; run without --offline")
        with bv._client() as client:
            blob = bv._get(client, f"{REPO_URL}/{cfg['commit']}/data/futures/{name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        bv._atomic_write(path, blob)
        return name, blob

    with ThreadPoolExecutor(workers) as ex:
        blobs = dict(ex.map(one, file_names(cfg)))
    if files_digest(blobs) != cfg["files_sha256"]:
        raise bv.DataIntegrityError("the files are not the ones named in the study configuration")
    return blobs


def _contract_years(contract: pd.Series) -> pd.Series:
    """Delivery month of a contract such as 20240600 in years."""
    n = contract.astype(float) // 100
    return n // 100 + (n % 100 - 1) / 12


def market(adjusted: bytes, multiple: bytes, first_day: pd.Timestamp) -> pd.DataFrame:
    """Daily frame of one market: ret (of the held contract), price, carry, roll. The last price of each weekday counts."""
    adj = pd.read_csv(io.BytesIO(adjusted), index_col=0, parse_dates=True).iloc[:, 0].rename("adj")
    mult = pd.read_csv(io.BytesIO(multiple), index_col=0, parse_dates=True)
    df = mult[["PRICE", "CARRY", "PRICE_CONTRACT", "CARRY_CONTRACT"]].join(adj, how="inner")
    if df.index.has_duplicates or not df.index.is_monotonic_increasing:
        raise bv.DataIntegrityError("times are not unique and increasing")
    if (df.index >= HOLDOUT_START.tz_localize(None)).any():
        raise bv.DataIntegrityError("the file reaches into the sealed holdout (2025-01-01 ->)")
    df = df[df["PRICE"].notna() & df["adj"].notna() & (df.index.day_of_week < 5)].copy()
    years = _contract_years(df["CARRY_CONTRACT"]) - _contract_years(df["PRICE_CONTRACT"])
    df["carry"] = ((df["PRICE"] - df["CARRY"]) / df["PRICE"] / years.where(years != 0)).astype(float)       # one time stamp
    df = df.groupby(df.index.normalize()).last().tz_localize("UTC")          # last known value of each column on that day
    df = df[df.index >= first_day]
    if (df["PRICE"] <= 0).any():
        raise bv.DataIntegrityError("price not above zero")
    out = pd.DataFrame({"ret": df["adj"].diff() / df["PRICE"].shift(1), "price": df["PRICE"], "carry": df["carry"]})
    out["roll"] = (df["PRICE_CONTRACT"] != df["PRICE_CONTRACT"].shift(1)).astype(float)
    out.iloc[0, out.columns.get_loc("roll")] = 0.0
    return out


def panel_days(frames: dict[str, pd.DataFrame], cfg: dict) -> pd.DatetimeIndex:
    end = max(f.index[-1] for f in frames.values())
    return pd.bdate_range(pd.Timestamp(cfg["first_day"], tz="UTC"), end, name="ts")


def to_panel(frames: dict[str, pd.DataFrame], rates: dict[str, pd.Series], benchmark: pd.Series, cfg: dict,
             more: dict[str, pd.DataFrame] | None = None) -> Panel:
    """`frames`: per "Class MARKET" the output of `market`; `rates`: cost per traded dollar; `benchmark`: daily excess return;
    `more`: further inputs with a column per market."""
    more = more or {}
    if tuple(cfg["extras"]) != (*EXTRAS, *more):
        raise ValueError(f"data.extras must be {[*EXTRAS, *more]}")
    days = panel_days(frames, cfg)
    names = sorted(frames)

    def wide(col: str) -> pd.DataFrame:
        return pd.DataFrame({n: frames[n][col] for n in names}).reindex(days)
    ret = wide("ret")
    if (ret.abs() > cfg["max_abs_return"]).any().any():
        bad = ret.abs().max()
        raise bv.DataIntegrityError(f"implausible daily return: {bad[bad > cfg['max_abs_return']].to_dict()}")
    traded = wide("price").notna()
    begun = traded.cumsum() > 0
    alive = begun & traded[::-1].cumsum()[::-1].gt(0)
    close = (100 * (1 + ret.fillna(0.0)).cumprod()).where(alive)             # a day without a price keeps the last value
    cost = pd.DataFrame({n: rates[n] for n in names}).reindex(days).ffill().where(alive)
    extra = {"carry": wide("carry"), "roll": wide("roll").fillna(0.0), "cost": cost, "traded": traded.astype(float),
             **{k: v[names].reindex(days) for k, v in more.items()}}
    volume = pd.DataFrame(UNLIMITED, index=days, columns=names).where(alive)
    level = 100 * (1 + benchmark.reindex(days).fillna(0.0)).cumprod()
    bench = pd.DataFrame({"open": level, "close": level})
    digest = panel_hash([close, close, volume, bench, *extra.values()])
    return Panel(close.copy(), close, volume, bench, digest, {"data_config": cfg}, extra)


def cost_rate(price: pd.Series, half_spread: float, commission: float, point: float, cfg: dict) -> pd.Series:
    """Cost of trading one dollar. The spread of 2024 in price points is used for all years, multiplied
    in earlier times by `early_cost_factors` ({"until this day": factor})."""
    rate = (half_spread + commission / point) / price
    factor = pd.Series(1.0, index=price.index)
    for until, f in sorted(cfg["early_cost_factors"].items(), reverse=True):
        factor[price.index < pd.Timestamp(until, tz="UTC")] = float(f)
    return (rate * factor).clip(lower=cfg["min_cost"])


def load_markets(data_dir: Path, cfg: dict, download: bool = True) -> tuple[dict, dict, pd.Series]:
    """Frames and cost rates per market, and the daily excess return of the US stock market."""
    from . import french
    blobs = _fetch(cfg, data_dir / "raw" / SOURCE, download)
    info = pd.read_csv(io.BytesIO(blobs[CONFIG_FILES[0]])).set_index("Instrument")
    spread = pd.read_csv(io.BytesIO(blobs[CONFIG_FILES[1]])).set_index("Instrument")["SpreadCost"]
    first = pd.Timestamp(cfg["first_day"], tz="UTC")
    frames, rates = {}, {}
    for group, markets in cfg["markets"].items():
        for m in markets:
            df = market(blobs[f"adjusted_prices_csv/{m}.csv"], blobs[f"multiple_prices_csv/{m}.csv"], first)
            if m in cfg["last_days"]:                         # trading was stopped; the move of that last day is still taken
                df = df[df.index <= pd.Timestamp(cfg["last_days"][m], tz="UTC")]
            frames[f"{group} {m}"] = df
            rates[f"{group} {m}"] = cost_rate(df["price"], float(spread[m]), float(info.at[m, "PerBlock"]),
                                              float(info.at[m, "Pointsize"]), cfg)
    us = cfg["benchmark_source"]
    blob = french._fetch(us, data_dir / "raw" / french.SOURCE, download)[us["factors_file"]]
    return frames, rates, french.parse_daily(blob)["Mkt-RF"] / 100


def build(data_dir: Path, cfg: dict, name: str, download: bool = True) -> dict:
    frames, rates, stocks = load_markets(data_dir, cfg, download)
    panel = to_panel(frames, rates, stocks, cfg)
    return store(panel, data_dir, name, {
        "dataset_id": panel.dataset_id, "source": SOURCE, "instruments": panel.close.shape[1], "days": len(panel.close),
        "start": str(panel.close.index[0]), "end": str(panel.close.index[-1]),
        "largest_abs_daily_return": float(np.nanmax(np.abs(panel.close.pct_change(fill_method=None).to_numpy()))),
        "split_pairs": [], "left_out": {}, "data_config": cfg})
