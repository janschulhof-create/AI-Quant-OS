import zipfile

import pandas as pd
import pytest

from aiq.config import Environment, Settings
from aiq.market_data.binance_vision import parse_archive
from aiq.market_data.quality import validate_ohlcv
from aiq.market_data.store import dataset_hash
from tests.conftest import synthetic_ohlcv


def _zip(tmp_path, rows):
    p = tmp_path / "X-1h-2025-01.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("X.csv", "\n".join(",".join(map(str, r)) for r in rows))
    return p


def test_parses_millisecond_and_microsecond_timestamps(tmp_path):
    ms = [1704067200000, 1, 2, 0.5, 1.5, 10, 1704070799999, 15, 3, 1, 1, 0]
    us = [1735689600000000, 1, 2, 0.5, 1.5, 10, 1735693199999999, 15, 3, 1, 1, 0]
    df = parse_archive(_zip(tmp_path, [ms, us]))
    assert list(df.index) == [pd.Timestamp("2024-01-01", tz="UTC"), pd.Timestamp("2025-01-01", tz="UTC")]


def test_quality_detects_gaps_duplicates_and_bad_ohlc():
    df = synthetic_ohlcv(n=50, freq="1h")
    assert not validate_ohlcv(df, "X", "1h").fatal
    gap = df.drop(df.index[10:13])
    rep = validate_ohlcv(gap, "X", "1h")
    assert rep.missing_bars == 3 and not rep.fatal  # gaps are reported, never filled
    dup = pd.concat([df, df.iloc[[5]]]).sort_index()
    assert validate_ohlcv(dup, "X", "1h").fatal
    bad = df.copy()
    bad.iloc[3, bad.columns.get_loc("high")] = bad["low"].iloc[3] * 0.5
    assert validate_ohlcv(bad, "X", "1h").ohlc_violations == 1
    off = df.copy()
    off.index = off.index + pd.Timedelta(minutes=7)
    assert validate_ohlcv(off, "X", "1h").misaligned_timestamps == len(off)


def test_dataset_hash_changes_with_content():
    df = synthetic_ohlcv(n=20)
    h = dataset_hash(df)
    df2 = df.copy()
    df2.iloc[4, 3] += 1e-9
    assert h == dataset_hash(df.copy()) and h != dataset_hash(df2)


def test_live_mode_fails_closed(monkeypatch):
    monkeypatch.setenv("AIQ_ENVIRONMENT", "live")
    with pytest.raises(ValueError):
        Settings(_env_file=None)
    monkeypatch.setenv("AIQ_ENVIRONMENT", "paper")
    monkeypatch.setenv("AIQ_LIVE_TRADING_ENABLED", "true")
    with pytest.raises(ValueError):
        Settings(_env_file=None)
    monkeypatch.delenv("AIQ_LIVE_TRADING_ENABLED")
    assert Settings(_env_file=None).environment is Environment.PAPER


def test_default_environment_is_research(monkeypatch):
    monkeypatch.delenv("AIQ_ENVIRONMENT", raising=False)
    s = Settings(_env_file=None)
    assert s.environment is Environment.RESEARCH and s.live_trading_enabled is False
