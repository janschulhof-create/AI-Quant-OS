"""Market-data integrity gate and provider failover. SYNTHETIC bars (software test only); HTTP via MockTransport."""
from datetime import UTC, datetime

import httpx
import numpy as np
import pandas as pd
import pytest

from aiq.market_data.integrity import IntegrityPolicy, check_bars
from aiq.market_data.live_feed import FeedUnavailable, FrameFeed
from aiq.market_data.rest_feed import BinancePublicRestFeed, CoinbaseReference, FailoverFeed

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
POL = IntegrityPolicy(min_bars=50, gap_window=50, max_bar_return=0.35, max_reference_deviation=0.02)


LAST = pd.Timestamp("2026-12-13 11:00", tz="UTC")


def bars(n=300, tf="1h", end=LAST):
    idx = pd.date_range(end=end, periods=n, freq=tf, tz="UTC", name="ts")
    c = 100_000 * np.exp(np.cumsum(np.random.default_rng(0).normal(0, 0.003, n)))
    return pd.DataFrame({"open": c, "high": c * 1.002, "low": c * 0.998, "close": c, "volume": 1.0, "quote_volume": c}, index=idx)


def test_clean_window_passes():
    assert check_bars(bars(), "1h", NOW, POL).ok


@pytest.mark.parametrize("corrupt, expected", [
    (lambda d: d.iloc[:20], "incomplete"),
    (lambda d: pd.concat([d, d.iloc[-1:]]), "duplicate"),
    (lambda d: d.drop(d.index[-10:-7]), "missing bars"),
    (lambda d: d.set_axis(d.index[:-1].append(pd.DatetimeIndex([d.index[-1] + pd.Timedelta("30min")]))), "grid"),
    (lambda d: d.set_axis(d.index + pd.Timedelta("2h")), "not yet closed"),
    (lambda d: d.assign(close=d["close"].where(d.index != d.index[-5], -1.0)), "non-positive"),
    (lambda d: d.assign(high=d["high"].where(d.index != d.index[-3], d["low"] * 0.5)), "OHLC"),
    (lambda d: d.assign(close=d["close"].where(d.index != d.index[-2], d["close"] * 3),
                        high=d["high"].where(d.index != d.index[-2], d["close"] * 3)), "inconsistent price"),
    (lambda d: d.iloc[::-1], "not increasing"),
])
def test_corrupted_windows_fail(corrupt, expected):
    res = check_bars(corrupt(bars()), "1h", NOW, POL)
    assert not res.ok and any(expected in i for i in res.issues), res.issues


def test_reference_deviation_fails_and_matching_reference_passes():
    d = bars()
    last = float(d["close"].iloc[-1])
    assert check_bars(d, "1h", NOW, POL, reference_close=last * 1.005).ok
    res = check_bars(d, "1h", NOW, POL, reference_close=last * 1.10)
    assert not res.ok and "reference" in res.issues[0]


def test_failover_uses_fallback_on_outage_and_on_bad_data_then_cools_down():
    good, bad = bars(), bars().drop(bars().index[-10:-7])
    primary, fallback = FrameFeed({("BTCUSDT", "1h"): bad}), FrameFeed({("BTCUSDT", "1h"): good})
    primary.name, fallback.name = "p", "f"
    t = [0.0]
    ff = FailoverFeed([primary, fallback], POL, cooldown_seconds=300, clock=lambda: t[0])
    ff.closed_bars("BTCUSDT", "1h", NOW, 300)
    assert ff.last_provider == "f" and "integrity" in ff.last_errors["p"]
    primary.down = True
    ff.closed_bars("BTCUSDT", "1h", NOW, 300)
    assert ff.last_provider == "f" and "outage" in ff.last_errors["p"]
    primary.down, primary.frames = False, {("BTCUSDT", "1h"): good}
    ff.closed_bars("BTCUSDT", "1h", NOW, 300)
    assert ff.last_errors["p"] == "cool-down after failure"      # outage cool-down
    t[0] = 301
    ff.closed_bars("BTCUSDT", "1h", NOW, 300)
    assert ff.last_provider == "p"
    fallback.down = True
    primary.frames = {("BTCUSDT", "1h"): bad}
    with pytest.raises(FeedUnavailable, match="no provider passed"):
        ff.closed_bars("BTCUSDT", "1h", NOW, 300)


def _binance_handler(d):
    def h(req: httpx.Request):
        assert req.url.host == "data-api.binance.vision" and "X-MBX-APIKEY" not in req.headers
        end = int(req.url.params.get("endTime", 10**15))
        limit = int(req.url.params["limit"])
        rows = [[int(ts.value // 10**6), str(r.open), str(r.high), str(r.low), str(r.close), str(r.volume),
                 int(ts.value // 10**6) + 3_599_999, str(r.quote_volume), 10, "0", "0", "0"]
                for ts, r in d.iterrows() if ts.value // 10**6 <= end][-limit:]
        return httpx.Response(200, json=rows)
    return h


def test_binance_public_rest_feed_pages_drops_open_bar_and_uses_no_credentials():
    # 1301 rows incl. the still-open bar starting at 12:00 -> 1300 closed bars over two pages
    d = bars(1301, end=pd.Timestamp("2026-12-13 12:00", tz="UTC"))
    feed = BinancePublicRestFeed(client=httpx.Client(transport=httpx.MockTransport(_binance_handler(d))))
    out = feed.closed_bars("BTCUSDT", "1h", NOW, 1300)
    assert len(out) == 1300 and out.index[-1] == pd.Timestamp("2026-12-13 11:00", tz="UTC")
    assert out.index.is_monotonic_increasing and not out.index.duplicated().any()
    assert check_bars(out, "1h", NOW, POL).ok


def test_rest_outage_becomes_feed_unavailable():
    feed = BinancePublicRestFeed(client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503))))
    with pytest.raises(FeedUnavailable):
        feed.closed_bars("BTCUSDT", "1h", NOW, 10)


def test_coinbase_reference_reads_the_matching_hour():
    start = pd.Timestamp("2026-12-13 11:00", tz="UTC")

    def h(req):
        assert req.url.path == "/products/BTC-USD/candles"
        return httpx.Response(200, json=[[int(start.timestamp()), 1, 3, 2, 101_234.5, 7]])
    ref = CoinbaseReference(client=httpx.Client(transport=httpx.MockTransport(h)))
    assert ref.close_at("BTCUSDT", start + pd.Timedelta("1h")) == 101_234.5
    assert ref.close_at("SOLUSDT", start) is None


def test_build_feed_from_repository_config(tmp_path):
    from aiq.config import Settings
    from aiq.execution.paper_runtime import build_feed
    f = build_feed(Settings())
    assert isinstance(f, FailoverFeed)
    assert [p.name for p in f.providers] == ["binance_public_rest", "binance_public_archive_daily"]
    assert f.reference is not None
