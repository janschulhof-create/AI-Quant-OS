"""ENGINEERING SIMULATION, not trading evidence and not a prospective result: replay the hardened paper trading
stack with SEVERAL strategies and MIXED timeframes over REAL development-split data, and check execution invariants.

- Isolated temporary database; the probe strategies are NOT validated and are moved to PAPER_TRADING only inside that
  scratch database so the engine accepts them.
- Data: processed, checksum-verified Binance archives, development split only (no validation/holdout bars).
- The engine steps on the finest grid (4h) at bar close + `latency` seconds. Fills are strictly causal: an order
  accepted after a bar opened fills on the next bar, so paper fills lag the idealised backtester by one bar.
- Scripted scenarios (labelled in the output): a process restart (fresh objects on the same database) and an
  emergency FLATTEN that is engaged and later released inside the scratch database.
- Invariants checked after every step: reconciliation OK, every held unit not already being sold is covered by a
  protective stop, no fill earlier than its order's acceptance, no duplicate client order ids or fill ids.
- Output: docs/evidence/paper/multi_strategy_replay.json

usage: uv run python scripts/paper_multi_replay.py [START] [END] [LATENCY_SECONDS]
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from aiq.backtesting.costs import CostModel, ExecutionConstraints
from aiq.backtesting.engine import run_backtest
from aiq.backtesting.metrics import compute_metrics
from aiq.config import REPO_ROOT, Settings, load_yaml
from aiq.execution.paper_runtime import build_paper
from aiq.market_data.live_feed import FrameFeed
from aiq.market_data.models import BARS_PER_YEAR
from aiq.market_data.store import load_dataset
from aiq.registry.db import Registry, make_session_factory
from aiq.registry.lifecycle import Actor, State
from aiq.research.spec import ComposedStrategy, StrategySpec
from aiq.risk.engine import Mode

start = pd.Timestamp(sys.argv[1] if len(sys.argv) > 1 else "2022-01-01", tz="UTC")
end = pd.Timestamp(sys.argv[2] if len(sys.argv) > 2 else "2022-12-31", tz="UTC")
latency = int(sys.argv[3]) if len(sys.argv) > 3 else 60
rcfg = load_yaml(REPO_ROOT / "config" / "research.yaml")
assert end <= pd.Timestamp(rcfg["splits"]["development"]["end"], tz="UTC"), "development split only"

PROBES = [  # (strategy id, symbol, timeframe, params)
    ("probe:btc-1d-ma50", "BTCUSDT", "1d", {"e_n": 50}),
    ("probe:eth-1d-ma50", "ETHUSDT", "1d", {"e_n": 50}),
    ("probe:btc-4h-ma100", "BTCUSDT", "4h", {"e_n": 100}),
]
frames, datasets = {}, {}
for _, sym, tf, _ in PROBES:
    if (sym, tf) not in frames:
        df, ds = load_dataset(REPO_ROOT / "data", sym, tf)
        frames[(sym, tf)] = df[df.index <= end]
        datasets[f"{sym}:{tf}"] = ds

tmp = Path(tempfile.mkdtemp(prefix="aiq-multi-"))
url = f"sqlite:///{tmp / 'multi.db'}"
settings = Settings(database_url=url, data_dir=tmp, config_dir=REPO_ROOT / "config")
sf = make_session_factory(url)
reg = Registry(sf)
specs = {}
for sid, sym, tf, params in PROBES:
    reg.register_strategy(sid, "composed", f"ENGINEERING PROBE ONLY (not validated) {sid}", "replay", "n/a", [])
    for st in (State.SPECIFIED, State.IMPLEMENTED, State.BACKTESTED):
        reg.transition(sid, st, Actor.RESEARCH, "scratch db: engineering probe")
    reg.transition(sid, State.VALIDATED, Actor.CRITIC, "scratch db: engineering probe")
    reg.transition(sid, State.PAPER_TRADING, Actor.CRITIC, "scratch db: engineering probe")
    specs[sid] = ({"entry": "price_above_ma", "exit": "signal_off", "filter": "none", "sizing": "binary",
                   "symbol": sym, "timeframe": tf}, params)
feed = FrameFeed(frames)


def build():
    return build_paper(settings, sf, reg, feed=feed, sleeper=lambda s: None)


p = build()
grid = pd.date_range(start, end, freq="4h", inclusive="left")
t_enrol = (grid[0] + pd.Timedelta(seconds=latency)).to_pydatetime()
for sid, (spec, params) in specs.items():
    p["engine"].enrol(sid, spec, params, t_enrol)

restart_at = grid[len(grid) // 2]
flatten_on, flatten_off = pd.Timestamp("2022-02-07 16:00", tz="UTC"), pd.Timestamp("2022-02-09", tz="UTC")
violations: list[dict] = []
dust: list[dict] = []
recon_ok = steps = 0
t0 = time.time()
for ts in grid[1:]:
    now = (ts + pd.Timedelta(seconds=latency)).to_pydatetime()
    if ts == restart_at:
        p = build()                                   # scripted process restart on the same database
    if ts == flatten_on:
        p["kill"].engage(Mode.FLATTEN, "risk_guardian", "SCRIPTED SCENARIO in scratch replay")
    if ts == flatten_off:
        p["kill"].release("owner", "SCRIPTED SCENARIO in scratch replay (not a real owner action)")
    rep = p["engine"].step(now)
    steps += 1
    recon_ok += bool(rep.get("reconciliation", {}).get("ok"))
    if p["kill"].mode is not Mode.CANCEL_AND_HALT:
        book = p["tracker"].book()
        for sid, (spec, _) in specs.items():
            held = book["strategy_positions"].get(sid, {}).get(spec["symbol"], 0.0)
            working = p["service"].open_order_for(sid, spec["symbol"])
            covered = sum(o.quantity - o.filled_qty for o in working if o.type == "STOP_MARKET")
            selling = sum(o.quantity - o.filled_qty for o in working if o.side == "sell" and o.type != "STOP_MARKET")
            rules = p["service"].rules[spec["symbol"]]
            unprotected = rules.floor_qty(held - selling - covered)
            px = feed.frames[(spec["symbol"], spec["timeframe"])]["close"].asof(pd.Timestamp(now))
            if unprotected >= rules.min_qty and unprotected * px >= rules.min_notional:
                violations.append({"ts": str(now), "strategy": sid, "unprotected_qty": unprotected})
            elif unprotected >= rules.min_qty:
                dust.append({"ts": str(now), "strategy": sid, "qty": unprotected})
elapsed = time.time() - t0

svc, tracker = p["service"], p["tracker"]
orders = {o.client_order_id: o for o in svc.orders()}
fills = tracker.fills()
causality = [f.fill_id for f in fills
             if pd.Timestamp(f.ts).tz_localize(None) < pd.Timestamp(orders[f.client_order_id].accepted_at).tz_localize(None)]
audit = p["auditor"].audit((grid[-1] + pd.Timedelta("4h") + pd.Timedelta(seconds=latency)).to_pydatetime())
costs = CostModel(**rcfg["costs"])
per_strategy = {}
for sid, (spec, params) in specs.items():
    sym, tf = spec["symbol"], spec["timeframe"]
    df = frames[(sym, tf)]
    e = next(r for r in p["engine"].enrollments() if r.strategy_id == sid)
    fs = pd.Timestamp(e.forward_start)
    fs = fs.tz_localize("UTC") if fs.tzinfo is None else fs
    strat = ComposedStrategy(StrategySpec(**spec), **params)
    bt = run_backtest(df, strat.target_exposure(df), costs, ExecutionConstraints(), 100_000.0, start=fs)
    m = compute_metrics(bt, BARS_PER_YEAR[tf])
    sf_fills = tracker.fills(sid)
    per_strategy[sid] = {
        "symbol": sym, "timeframe": tf, "forward_start": str(fs),
        "paper_execution_SIMULATED": audit["strategies"][sid]["paper_execution"],
        "paper_fills_by_purpose": pd.Series([orders[f.client_order_id].purpose for f in sf_fills]).value_counts()
        .to_dict() if sf_fills else {},
        "theoretical_backtest_100pct_exposure": {k: m[k] for k in ("net_return", "sharpe", "max_drawdown",
                                                                   "n_trades")},
    }
by_status = pd.Series([o.status for o in orders.values()]).value_counts().to_dict()
out = {
    "label": ("ENGINEERING SIMULATION on real development-split data (2022). Probe strategies are NOT validated. "
              "Simulated fills. NOT a prospective paper trading result and NOT trading evidence."),
    "generated_at": datetime.now(UTC).isoformat(), "datasets": datasets, "window": [str(grid[0]), str(end)],
    "latency_seconds_after_bar_close": latency, "steps": steps, "elapsed_seconds": round(elapsed, 1),
    "scripted_scenarios": {"process_restart_at": str(restart_at),
                           "flatten_engaged": str(flatten_on), "flatten_released": str(flatten_off)},
    "invariants": {
        "reconciliation_ok_steps": recon_ok,
        "unprotected_position_violations": violations[:20], "unprotected_violation_count": len(violations),
        "unprotected_dust_below_exchange_minimum": dust[:20], "dust_step_count": len(dust),
        "fills_before_acceptance": causality,
        "duplicate_client_order_ids": len(orders) - len(set(orders)),
        "duplicate_fill_ids": len(fills) - len({f.fill_id for f in fills}),
    },
    "orders_by_status": by_status, "fills": len(fills),
    "account_SIMULATED": audit.get("account"),
    "strategies": per_strategy,
    "kill_switch_events": p["kill"].events(),
    "incidents": [e for e in svc.events() if e["severity"] == "incident"],
    "notes": [
        "Paper sizing is capped by the risk engine (0.25% planned risk per trade, 3xATR stops, inverse-volatility "
        "allocation, aggregate planned risk <= daily loss limit), so paper exposure is a fraction of the "
        "theoretical 100%-exposure backtest; returns are not expected to match.",
        "Strict causality: decisions at bar close + latency fill at the open of the bar after next; the idealised "
        "backtester fills at the next open.",
    ],
}
dst = REPO_ROOT / "docs" / "evidence" / "paper" / "multi_strategy_replay.json"
dst.write_text(json.dumps(out, indent=2, default=str))
print(json.dumps({k: out[k] for k in ("steps", "elapsed_seconds", "invariants", "orders_by_status", "fills",
                                      "account_SIMULATED")}, indent=2, default=str))
