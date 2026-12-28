"""Point-in-time multi-asset daily panel for study protocol v2 (docs/STUDY_PROTOCOL_V2.md).

Built from every spot pair the archive ever published, including delisted ones. Rules:
- archives after `last_month` are never requested, so the sealed holdout is not even on disk for these pairs;
- pegged coins, leveraged tokens and the assets v1 already evaluated are excluded by name, never by performance;
- a pair that stops trading, or whose price is redenominated (token swap), ends there. If the ticker comes back it is a
  NEW instrument (`LUNA#2`), so no return is ever computed across a swap.
"""
from __future__ import annotations

import hashlib
import json
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from . import binance_vision as bv
from .quality import validate_ohlcv

FUNDING_PREFIX = "data/futures/um/monthly/fundingRate/"
EXTRAS = ("taker_buy_quote", "funding")
FIELDS = ("open", "close", "quote_volume")
HOLDOUT_START = pd.Timestamp("2025-01-01", tz="UTC")     # config/research.yaml; no configuration can move it here


@dataclass(frozen=True)
class Panel:
    """Wide frames (UTC days x instruments). NaN = the instrument had no bar that day."""
    open: pd.DataFrame
    close: pd.DataFrame
    quote_volume: pd.DataFrame
    benchmark: pd.DataFrame            # open / close of BTC, never tradable
    dataset_id: str
    build: dict = field(default_factory=dict)    # data rules it was built with, pairs split or left out
    extra: dict[str, pd.DataFrame] = field(default_factory=dict)    # optional inputs named in `data.extras`; same shape

    def until(self, ts: pd.Timestamp) -> Panel:
        """The panel as it was known at the close of `ts`."""
        keep = self.close.index <= ts
        return Panel(self.open[keep], self.close[keep], self.quote_volume[keep], self.benchmark[keep], self.dataset_id,
                     self.build, {k: v[keep] for k, v in self.extra.items()})


def tradable_symbols(symbols: list[str], cfg: dict) -> list[str]:
    q = cfg["quote"]
    bases = {s.removesuffix(q) for s in symbols if s.endswith(q)}
    banned = set(cfg["exclude_pegged"]) | set(cfg["exclude_traded_before"])

    def leveraged(b: str) -> bool:        # tokens come in pairs (XUP + XDOWN, XBULL + XBEAR); JUP or SYRUP do not
        for a, z in (("UP", "DOWN"), ("DOWN", "UP"), ("BULL", "BEAR"), ("BEAR", "BULL")):
            if b.endswith(a) and b.removesuffix(a) + z in bases:
                return True
        return False
    return sorted(b + q for b in bases if b not in banned and not leveraged(b))


def split_instruments(df: pd.DataFrame, max_gap_days: int, max_open_jump: float) -> list[pd.DataFrame]:
    """Cut a pair where it stopped trading for more than `max_gap_days` or its price was redenominated."""
    gap = df.index.to_series().diff().dt.days.sub(1).gt(max_gap_days).to_numpy()
    jump = np.log(df["open"] / df["close"].shift(1)).abs().gt(math.log(max_open_jump)).to_numpy()
    ids = np.cumsum(gap | jump)
    return [g for _, g in df.groupby(ids)]


def panel_hash(frames: list[pd.DataFrame]) -> str:
    h = hashlib.sha256()
    for f in frames:
        h.update(f.index.asi8.tobytes())
        h.update("|".join(f.columns).encode())
        h.update(np.ascontiguousarray(f.to_numpy(dtype=float)).tobytes())
    return h.hexdigest()


def perp_base(symbol: str, quote: str, spot: set[str] | frozenset[str] = frozenset()) -> str:
    """Coin behind a perpetual: '1000SHIBUSDT' -> 'SHIB', 'LUNA2USDT' -> 'LUNA'. The multiplier does not change a rate.
    A name that is itself a spot pair (`spot`, e.g. 1000SATSUSDT) is left as it is."""
    base = symbol.removesuffix(quote)
    if symbol in spot:
        return base
    for m in ("1000000", "10000", "1000", "1M"):
        if base.startswith(m) and len(base) > len(m):
            base = base.removeprefix(m)
            break
    return {"LUNA2": "LUNA"}.get(base, base)


def daily_funding(rates: pd.Series) -> pd.Series:
    """Sum of the rates settled during each UTC day; all of them are known at that day's close."""
    if rates.index.has_duplicates or not np.isfinite(rates.to_numpy()).all():
        raise bv.DataIntegrityError("duplicate or non-finite funding rates")
    return rates.groupby(rates.index.normalize()).sum()


def _last_day(cfg: dict) -> pd.Timestamp:
    end = pd.Timestamp(cfg["last_month"], tz="UTC") + pd.offsets.MonthEnd(1)
    if end >= HOLDOUT_START:
        raise bv.DataIntegrityError(f"last_month {cfg['last_month']} reaches into the sealed holdout (2025-01-01 ->)")
    return end


def assemble(series: dict[str, pd.DataFrame], benchmark: pd.DataFrame, cfg: dict) -> Panel:
    """`series`: bars per pair, with a column per entry of `data.extras`."""
    end = _last_day(cfg)
    extras = list(cfg.get("extras", []))
    if set(extras) - set(EXTRAS):
        raise ValueError(f"unknown extras {extras}")
    parts: dict[str, dict[str, pd.Series]] = {f: {} for f in (*FIELDS, *extras)}
    for sym in sorted(series):
        df = series[sym]
        if (df.index > end).any():
            raise bv.DataIntegrityError(f"{sym}: bars after {end.date()} (sealed holdout) must not be in the panel")
        for k, seg in enumerate(split_instruments(df, cfg["max_gap_days"], cfg["max_open_jump"]), 1):
            for f in parts:
                parts[f][f"{sym.removesuffix(cfg['quote'])}#{k}"] = seg[f]
    if (benchmark.index > end).any():
        raise bv.DataIntegrityError("benchmark contains sealed holdout bars")
    idx = pd.date_range(min(s.index[0] for s in parts["close"].values()), end, freq="1D", tz="UTC", name="ts")
    wide = [pd.DataFrame(parts[f]).reindex(idx) for f in FIELDS]
    bench = benchmark[["open", "close"]].reindex(idx)
    more = {f: pd.DataFrame(parts[f]).reindex(idx) for f in extras}
    return Panel(*wide, bench, panel_hash([*wide, bench, *more.values()]), {"data_config": cfg}, more)


def _paths(data_dir: Path, name: str = "study_v2") -> Path:
    return data_dir / "processed" / name


def build_panel(data_dir: Path, cfg: dict, workers: int = 12, download: bool = True, name: str = "study_v2") -> dict:
    """Download (checksum-verified), clean and store the panel. A pair with fatal quality issues is left out and listed."""
    _last_day(cfg)                                  # refuse before anything is downloaded
    raw, tf, last = data_dir / "raw", cfg["timeframe"], cfg["last_month"]
    if download:
        listed = bv.list_symbols(cfg["quote"])
    else:
        listed = sorted(p.name for p in (raw / bv.SOURCE_ID).iterdir() if (p / tf).is_dir())
    symbols = tradable_symbols(listed, cfg)
    bench_symbol = "BTC" + cfg["quote"]
    extras = list(cfg.get("extras", []))
    perps: dict[str, list[str]] = {}
    if "funding" in extras:
        found = (bv.list_symbols(cfg["quote"], prefix=FUNDING_PREFIX) if download else
                 sorted(p.name for p in (raw / bv.SOURCE_ID).iterdir() if (p / bv.FUNDING).is_dir()))
        for p in found:
            perps.setdefault(perp_base(p, cfg["quote"], set(symbols)) + cfg["quote"], []).append(p)

    def funding(sym: str) -> pd.Series:
        """Daily funding of the coin's perpetual(s); empty when it has none. One contract per day: the first with data."""
        out = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
        for perp in perps.get(sym, []):
            if download:
                bv.download_archives(perp, bv.FUNDING, raw, last_month=last)
            files = [f for f in sorted((raw / bv.SOURCE_ID / perp / bv.FUNDING).glob("*.zip"))
                     if bv.archive_month(f.name) <= last]
            if files:
                out = out.combine_first(daily_funding(pd.concat([bv.parse_funding(f) for f in files])))
        return out

    def load(sym: str) -> tuple[str, pd.DataFrame | None, str]:
        if download:
            bv.download_archives(sym, tf, raw, last_month=last)
        files = [f for f in sorted((raw / bv.SOURCE_ID / sym / tf).glob("*.zip")) if bv.archive_month(f.name) <= last]
        if not files:
            return sym, None, "listed after the study period"
        flow = {"taker_buy": True} if "taker_buy_quote" in extras else {}
        df = pd.concat([bv.parse_archive(f, **flow) for f in files]).sort_index(kind="stable")
        df = df[df.index == df.index.normalize()]
        # Base volume is not used by the study and is negative in the archive for BTT on five days in early 2019: checking
        # it would drop a large coin because of later data. Prices and quote volume are checked.
        rep = validate_ohlcv(df.assign(volume=df["quote_volume"]), sym, tf)
        if not rep.fatal and sym != bench_symbol and "funding" in extras:
            df["funding"] = funding(sym).reindex(df.index)
        return (sym, None, f"fatal quality issue: {rep.to_dict()}") if rep.fatal else (sym, df, "")

    with ThreadPoolExecutor(workers) as ex:
        loaded = list(ex.map(load, [*symbols, bench_symbol]))
    *pairs, (_, bench, why) = loaded
    if bench is None:
        raise bv.DataIntegrityError(f"benchmark unusable: {why}")
    panel = assemble({s: d for s, d, _ in pairs if d is not None}, bench, cfg)
    out = _paths(data_dir, name)
    out.mkdir(parents=True, exist_ok=True)
    for f in (*FIELDS, "benchmark"):
        getattr(panel, f).to_parquet(out / f"{f}.parquet")
    for f, frame in panel.extra.items():
        frame.to_parquet(out / f"{f}.parquet")
    manifest = {"dataset_id": panel.dataset_id, "source": bv.SOURCE_ID, "pairs_listed": len(listed),
                "pairs_after_exclusions": len(symbols), "pairs_used": sum(d is not None for _, d, _ in pairs),
                "instruments": panel.close.shape[1], "start": str(panel.close.index[0]), "end": str(panel.close.index[-1]),
                "split_pairs": sorted(c for c in panel.close.columns if not c.endswith("#1")),
                "left_out": {s: w for s, d, w in pairs if d is None and "after" not in w}, "data_config": cfg}
    if "funding" in panel.extra:
        manifest["instruments_with_funding"] = int(panel.extra["funding"].notna().any().sum())
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str))
    return manifest


def load_panel(data_dir: Path, name: str = "study_v2") -> Panel:
    out = _paths(data_dir, name)
    if not (out / "manifest.json").exists():
        raise FileNotFoundError(f"study panel missing in {out}; run `aiq study data`")
    manifest = json.loads((out / "manifest.json").read_text())
    extras = list(manifest["data_config"].get("extras", []))
    frames = [pd.read_parquet(out / f"{n}.parquet") for n in (*FIELDS, "benchmark", *extras)]
    ds_id = panel_hash(frames)
    if ds_id != manifest["dataset_id"]:
        raise bv.DataIntegrityError("study panel does not match its manifest")
    k = len(FIELDS) + 1
    return Panel(*frames[:k], ds_id, {k: manifest[k] for k in ("data_config", "split_pairs", "left_out")},
                 dict(zip(extras, frames[k:], strict=True)))
