"""ENGINEERING CHECK, not trading evidence: replay the paper engine bar by bar over REAL development-split data and
compare it with the deterministic backtester on the same strategy and bars.

- Uses an isolated, temporary database (never the project registry). The probe strategy is NOT validated; it is
  moved to PAPER_TRADING only inside that scratch database so the engine accepts it.
- Data: processed Binance archive (checksum-verified), development split only (no validation/holdout bars).
- Output: docs/evidence/paper/parity_replay_<symbol>_<tf>.json

usage: uv run python scripts/paper_parity_replay.py [SYMBOL] [TIMEFRAME] [START] [END]
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from aiq.backtesting.costs import CostModel, ExecutionConstraints
from aiq.backtesting.engine import run_backtest
from aiq.config import REPO_ROOT, Settings, load_yaml
from aiq.execution.paper_runtime import build_paper
from aiq.market_data.live_feed import FrameFeed
from aiq.market_data.models import TIMEFRAME_FREQ
from aiq.market_data.store import load_dataset
from aiq.registry.db import Registry, make_session_factory
from aiq.registry.lifecycle import Actor, State
from aiq.research.spec import ComposedStrategy, StrategySpec

sym, tf = (sys.argv[1:3] + ["BTCUSDT", "1d"][len(sys.argv[1:3]):])[:2]
start = pd.Timestamp(sys.argv[3] if len(sys.argv) > 3 else "2021-01-01", tz="UTC")
end = pd.Timestamp(sys.argv[4] if len(sys.argv) > 4 else "2022-12-31", tz="UTC")
rcfg = load_yaml(REPO_ROOT / "config" / "research.yaml")
dev_end = pd.Timestamp(rcfg["splits"]["development"]["end"], tz="UTC")
assert end <= dev_end, "parity replay is restricted to the development split"

df, ds_id = load_dataset(REPO_ROOT / "data", sym, tf)
df = df[df.index <= end]
spec = {"entry": "price_above_ma", "exit": "signal_off", "filter": "none", "sizing": "binary", "symbol": sym,
        "timeframe": tf}
params = {"e_n": 50}
strat = ComposedStrategy(StrategySpec(**spec), **params)

tmp = Path(tempfile.mkdtemp(prefix="aiq-parity-"))
url = f"sqlite:///{tmp / 'parity.db'}"
settings = Settings(database_url=url, data_dir=tmp, config_dir=REPO_ROOT / "config")
sf = make_session_factory(url)
reg = Registry(sf)
sid = "probe:parity-price-above-ma-50"
reg.register_strategy(sid, "composed", "ENGINEERING PROBE ONLY (not validated)", "parity replay", "n/a", [])
for st in (State.SPECIFIED, State.IMPLEMENTED, State.BACKTESTED):
    reg.transition(sid, st, Actor.RESEARCH, "scratch db: engineering probe")
reg.transition(sid, State.VALIDATED, Actor.CRITIC, "scratch db: engineering probe")
reg.transition(sid, State.PAPER_TRADING, Actor.CRITIC, "scratch db: engineering probe")
feed = FrameFeed({(sym, tf): df})
p = build_paper(settings, sf, reg, feed=feed, sleeper=lambda s: None)
freq = pd.Timedelta(TIMEFRAME_FREQ[tf])
idx = df.index[(df.index >= start - freq) & (df.index <= end - freq)]
p["engine"].enrol(sid, spec, params, (idx[0] + freq + pd.Timedelta(seconds=30)).to_pydatetime())
recon_ok = 0
for ts in idx[1:]:
    rep = p["engine"].step((ts + freq + pd.Timedelta(seconds=30)).to_pydatetime())
    recon_ok += bool(rep.get("reconciliation", {}).get("ok"))
steps = len(idx) - 1

# backtester on the same window, same costs (unconstrained exposure)
costs = CostModel(**rcfg["costs"])
bt = run_backtest(df, strat.target_exposure(df), costs, ExecutionConstraints(), 100_000.0, start=idx[1] + freq)
bt_in = (bt.exposure > 0.01)

fills = p["tracker"].fills(sid)
orders = {o.client_order_id: o for o in p["service"].orders()}
impact = (costs.half_spread_bps + costs.slippage_bps) / 1e4
price_err, stop_fills = [], 0
for f in fills:
    o = orders[f.client_order_id]
    ts = pd.Timestamp(f.ts).tz_localize("UTC") if pd.Timestamp(f.ts).tzinfo is None else pd.Timestamp(f.ts)
    if o.type == "MARKET":
        ref = df.loc[ts, "open"] * (1 + impact if f.side == "buy" else 1 - impact)
        price_err.append(abs(f.price / ref - 1) * 1e4)
    else:
        stop_fills += 1
# paper in-position per bar from snapshots
with sf() as s:
    from sqlalchemy import select

    from aiq.portfolio.tracker import PortfolioSnapshotRow
    snaps = list(s.scalars(select(PortfolioSnapshotRow).order_by(PortfolioSnapshotRow.ts)))
paper_in = pd.Series({pd.Timestamp(r.ts).tz_localize("UTC").floor(freq) - freq: r.positions.get(sym, 0.0) > 0
                      for r in snaps})
common = paper_in.index.intersection(bt_in.index)
agree = float((paper_in.loc[common] == bt_in.loc[common]).mean()) if len(common) else float("nan")
eq = pd.Series({pd.Timestamp(r.ts): r.equity for r in snaps})
out = {
    "label": "ENGINEERING CHECK on real development-split data; probe strategy is NOT validated; SIMULATED fills",
    "generated_at": datetime.now(UTC).isoformat(), "dataset_id": ds_id, "symbol": sym, "timeframe": tf,
    "window": [str(idx[1]), str(end)], "steps": steps, "reconciliation_ok_steps": recon_ok,
    "paper": {"fills": len(fills), "market_fills": len(price_err), "stop_fills": stop_fills,
              "max_fill_price_error_bps_vs_next_open_model": float(max(price_err)) if price_err else None,
              "final_equity": float(eq.iloc[-1]), "return": float(eq.iloc[-1] / 100_000 - 1),
              "avg_gross_exposure": float(np.mean([sum(q * r.prices.get(k, 0) for k, q in r.positions.items())
                                                   / r.equity for r in snaps]))},
    "backtest": {"fills": len(bt.fills), "return": float(bt.equity.iloc[-1] / 100_000 - 1),
                 "avg_exposure": float(bt.exposure.mean())},
    "in_position_agreement": agree,
    "notes": ["Paper positions are capped by the risk engine (0.25% planned risk per trade with a 3xATR stop), so "
              "paper exposure is a fraction of the backtester's 100% exposure; returns are not expected to match.",
              "Disagreement in in-position bars comes from protective stop-outs (paper) and risk-capped sizing."],
    "kill_switch_events": p["kill"].events(),
    "incidents": [e for e in p["service"].events() if e["severity"] == "incident"],
}
dst = REPO_ROOT / "docs" / "evidence" / "paper" / f"parity_replay_{sym}_{tf}.json"
dst.parent.mkdir(parents=True, exist_ok=True)
dst.write_text(json.dumps(out, indent=2, default=str))
print(json.dumps({k: out[k] for k in ("steps", "reconciliation_ok_steps", "paper", "backtest",
                                      "in_position_agreement")}, indent=2))
