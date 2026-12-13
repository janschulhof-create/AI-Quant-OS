# ruff: noqa: E402, E501, I001  (path setup must precede imports: this script targets the pre-fix code)
"""Reproduce the Phase 4 audit findings against the PRE-FIX code (origin/main af358ab). SYNTHETIC prices.

This script deliberately targets the OLD API. Run it from a worktree of the pre-fix commit:
  git worktree add /tmp/main-wt af358ab
  cd /tmp/main-wt && PYTHONPATH=/tmp/main-wt/src:/tmp/main-wt <repo>/.venv/bin/python <repo>/scripts/audit/reproduce_phase4_prefix.py
Output (recorded): docs/evidence/paper/prefix_reproduction.json
"""
import json
import os
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, os.getcwd())
import aiq
assert "/tmp/main-wt/" in aiq.__file__, aiq.__file__
from aiq.execution.models import Bar, OrderRequest, OrderType
from aiq.execution.paper_venue import FaultPlan
from aiq.execution.service import ExecOrderRow
from aiq.risk.engine import MarketState, Mode, OrderIntent
from tests.paper_support import PARAMS, SPEC, bar_close, hourly, make_paper_strategy, stack

T0 = datetime(2026, 1, 1, 10, tzinfo=UTC)
out = {"code": "origin/main af358ab (pre-fix)", "label": "SYNTHETIC prices, software reproduction only"}


def bar(i, o=100.0, low=99.0):
    ts = T0 + timedelta(hours=i)
    return Bar(symbol="BTCUSDT", timeframe="1h", ts=ts, close_time=ts + timedelta(hours=1), open=o, high=o + 1,
               low=low, close=o, quote_volume=1e9)


def fresh():
    p = stack(Path(tempfile.mkdtemp()), faults=FaultPlan())
    p["venue"].mark_price("BTCUSDT", T0, 100.0)
    return p


def intent(coid, qty=1.0, stop=97.0):
    return OrderIntent(client_order_id=coid, strategy_id="s1", strategy_version=1, environment="paper",
                       symbol="BTCUSDT", side="buy", quantity=qty, stop_price=stop, timeframe="1h")


# P0-1: a recorded PENDING_SUBMIT order is transmitted by sync() after a restart, even with the kill switch engaged
p = fresh()
with p["sf"].begin() as s:
    s.add(ExecOrderRow(client_order_id="aiq-crash-young", account="paper-default", environment="paper",
                       strategy_id="s1", strategy_version=1, purpose="rebalance", symbol="BTCUSDT", side="buy",
                       type="MARKET", requested_qty=1.0, quantity=1.0, status="PENDING_SUBMIT",
                       decision_ts=T0 - timedelta(seconds=60), created_at=T0 - timedelta(seconds=60), updated_at=T0))
p["kill"].engage(Mode.HALT_NEW_ORDERS, "risk_guardian", "repro")
p["service"].sync(T0)
out["P0-1"] = {"kill_switch": p["kill"].mode.value, "status_after_sync": p["service"].order("aiq-crash-young").status,
               "venue_open_orders": len(p["venue"].open_orders())}

# P0-2: an order accepted 4 minutes after a bar opened fills at that bar's (earlier) open
p = fresh()
p["venue"].place_order(OrderRequest(client_order_id="aiq-causal-1", symbol="BTCUSDT", side="buy",
                                    type=OrderType.MARKET, quantity=1.0), T0 + timedelta(minutes=4))
f = p["venue"].process_bar(bar(0, o=90.0))
out["P0-2"] = {"accepted_at": str(T0 + timedelta(minutes=4)),
               "fill_ts": str(f[0].ts) if f else None, "fill_price": f[0].price if f else None,
               "fill_before_acceptance": bool(f and f[0].ts < T0 + timedelta(minutes=4))}

# P1-4: two outstanding buys of 40% each are both approved (no reservation of pending orders)
p = fresh()
ps = p["tracker"].state({"BTCUSDT": 100.0}, T0)
ms = MarketState(last_bar_close_time={"BTCUSDT": T0 - timedelta(minutes=5)})
a = p["service"].submit(intent("aiq-res-a000", 400.0, 99.9), ps, ms, T0)
b = p["service"].submit(intent("aiq-res-b000", 400.0, 99.9), ps, ms, T0)
out["P1-4"] = {"first": a.status, "second": b.status, "pending_buy_notional_pct_of_equity": 80.0,
               "max_position_pct": 50.0}

# P0-3 + P1-5 on the engine: time from entry fill to protective stop; FLATTEN without a new bar
df = hourly()
p = stack(Path(tempfile.mkdtemp()), df, faults=FaultPlan())
sid = make_paper_strategy(p["reg"])
p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 99))
gaps = []
for i in range(100, 260):
    p["engine"].step(bar_close(df, i))
orders = p["service"].orders()
for f in p["tracker"].fills():
    o = p["service"].order(f.client_order_id)
    if f.side == "buy":
        stops = [x for x in orders if x.type == "STOP_MARKET" and pd.Timestamp(x.created_at) >= pd.Timestamp(f.ts)]
        if stops:
            gaps.append((pd.Timestamp(min(x.created_at for x in stops)) - pd.Timestamp(f.ts)).total_seconds())
out["P0-3"] = {"entry_fills": len(gaps), "seconds_from_entry_fill_to_stop_min": min(gaps) if gaps else None,
               "max": max(gaps) if gaps else None}
# get a position, then FLATTEN and step again WITHOUT a new bar
i = 260
while not p["tracker"].book()["positions"] and i < 390:
    p["engine"].step(bar_close(df, i))
    i += 1
if p["tracker"].book()["positions"]:
    p["kill"].engage(Mode.FLATTEN, "risk_guardian", "repro")
    p["engine"].step(bar_close(df, i - 1, eps_s=900))     # same bar, 15 min later
    sells = [o for o in p["service"].orders() if o.side == "sell" and o.type == "MARKET" and o.status in ("NEW",)]
    out["P1-5"] = {"position": p["tracker"].book()["positions"], "flatten_sell_orders_without_new_bar": len(sells)}

# P1-7: frozen enrolment config can be modified through the ORM
from aiq.execution.paper_engine import PaperEnrollmentRow
try:
    with p["sf"].begin() as s:
        s.get(PaperEnrollmentRow, sid).params = {"e_n": 20}
    out["P1-7"] = {"params_update_accepted": True, "params_now": p["engine"].enrollments()[0].params}
except Exception as exc:
    out["P1-7"] = {"params_update_accepted": False, "error": str(exc)}
print(json.dumps(out, indent=2, default=str))
