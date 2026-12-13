"""Per-provider connectivity, freshness and integrity check for every configured symbol x timeframe
(`aiq market-data-check`). Public data only. Used by operators and by the CI connectivity job."""
from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import yaml

from ..config import Settings
from .integrity import IntegrityPolicy, check_bars
from .live_feed import FeedUnavailable
from .models import TIMEFRAME_FREQ


def market_data_check(settings: Settings, providers: list[str] | None = None, now: datetime | None = None) -> dict:
    from ..execution.paper_runtime import build_feed, load_risk_limits
    now = now or datetime.now(UTC)
    feed = build_feed(settings)
    rcfg = yaml.safe_load((settings.config_dir / "research.yaml").read_text())["universe"]
    pcfg = yaml.safe_load((settings.config_dir / "paper.yaml").read_text())
    max_age = load_risk_limits(settings.config_dir).max_data_age_seconds
    policy: IntegrityPolicy = feed.policy
    out: dict = {"checked_at": now.isoformat(), "results": []}
    for p in feed.providers:
        if providers and p.name not in providers:
            continue
        for sym in rcfg["symbols"]:
            for tf in rcfg["timeframes"]:
                row = {"provider": p.name, "symbol": sym, "timeframe": tf}
                try:
                    df = p.closed_bars(sym, tf, now, int(pcfg["feed"]["lookback_bars"].get(tf, 1000)))
                    close_time = df.index[-1] + pd.Timedelta(TIMEFRAME_FREQ[tf])
                    age = (pd.Timestamp(now) - close_time).total_seconds()
                    ref = feed._reference_close(sym, df, tf)
                    res = check_bars(df, tf, now, policy, ref)
                    row.update(available=True, bars=len(df), last_bar=str(df.index[-1]), age_seconds=round(age),
                               fresh=age <= max_age.get(tf, 0), integrity_ok=res.ok, issues=res.issues,
                               reference_close=ref, last_close=float(df["close"].iloc[-1]))
                except FeedUnavailable as exc:
                    row.update(available=False, fresh=False, integrity_ok=False, issues=[str(exc)[:300]])
                row["tradable"] = bool(row.get("fresh") and row.get("integrity_ok"))
                out["results"].append(row)
    return out
