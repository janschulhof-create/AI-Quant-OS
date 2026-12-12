"""Command line entry point: `aiq <command>`."""
from __future__ import annotations

import argparse
import json

from .config import Settings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="aiq", description="AI Quant OS")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("data-build", help="download, verify and build datasets")
    d.add_argument("--symbols", default="BTCUSDT,ETHUSDT")
    d.add_argument("--timeframes", default="1h,4h,1d")
    d.add_argument("--offline", action="store_true", help="rebuild from local raw archives only")
    r = sub.add_parser("research", help="run the deterministic end-to-end research workflow")
    r.add_argument("--strategies", default=None)
    r.add_argument("--symbols", default=None)
    r.add_argument("--timeframes", default=None)
    r.add_argument("--workers", type=int, default=4)
    sub.add_parser("verify-ledger", help="verify the tamper-evident experiment ledger")
    o = sub.add_parser("orchestrator", help="run the scheduler + durable task orchestrator until interrupted")
    o.add_argument("--concurrency", type=int, default=2)
    o.add_argument("--poll", type=float, default=5.0)
    sub.add_parser("status", help="task counts and LLM spend")
    a = ap.parse_args(argv)
    s = Settings()
    if a.cmd == "data-build":
        from .market_data.store import build_dataset
        for sym in a.symbols.split(","):
            for tf in a.timeframes.split(","):
                m = build_dataset(s.data_dir, sym, tf, download=not a.offline)
                print(json.dumps({"symbol": sym, "timeframe": tf, "dataset_id": m["dataset_id"],
                                  "rows": m["quality"]["rows"], "missing_bars": m["quality"]["missing_bars"]}))
    elif a.cmd == "research":
        from .orchestration.research_pipeline import run_research
        split = lambda v: v.split(",") if v else None
        out = run_research(s.data_dir, s.config_dir, s.database_url, s.reports_dir, split(a.strategies),
                           split(a.symbols), split(a.timeframes), a.workers)
        print(json.dumps({k: out[k] for k in ("system_output", "jobs", "n_dev_trials", "ledger_verified",
                                              "report_path")}, indent=2))
        for row in out["results"]:
            print(f"{row['strategy_id']:45s} {row['verdict']:20s} "
                  f"OOS SR={row.get('oos_sharpe', float('nan')):6.2f} fails={row.get('failed_hard', '')}")
    elif a.cmd == "verify-ledger":
        from .registry.db import Registry, make_session_factory
        ok, n = Registry(make_session_factory(s.database_url)).verify_ledger()
        print(json.dumps({"ledger_ok": ok, "records_or_first_bad_seq": n}))
        return 0 if ok else 2
    elif a.cmd == "orchestrator":
        import signal

        from .agents.runtime import build_runtime
        rt = build_runtime(s, concurrency=a.concurrency)
        signal.signal(signal.SIGTERM, lambda *_: rt["orchestrator"].stop())
        try:
            rt["orchestrator"].run_forever(a.poll, tick=rt["scheduler"].tick)
        except KeyboardInterrupt:
            rt["orchestrator"].stop()
    elif a.cmd == "status":
        from .agents.runtime import build_runtime
        rt = build_runtime(s)
        print(json.dumps({"tasks": rt["store"].counts(), "llm": rt["llm"].usage_summary(),
                          "llm_enabled": rt["llm"].enabled}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
