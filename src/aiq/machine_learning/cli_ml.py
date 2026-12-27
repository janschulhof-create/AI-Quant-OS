"""`aiq ml ...` sub-commands (study, models, activate, rollback, drift)."""
from __future__ import annotations

import json
from argparse import Namespace

import pandas as pd

from ..config import Settings


def ml_cli(s: Settings, a: Namespace) -> int:
    from .registry import open_registry
    if a.action == "study":
        from ..research.loop import search_pause
        if why := search_pause(s.config_dir):
            print(json.dumps({"error": f"v1 validation looks are paused: {why}"}))
            return 1
    root = s.data_dir / "models"
    reg = open_registry(s)
    if a.action == "study":
        from .pipeline import run_ml_study
        split = lambda v: v.split(",") if v else None
        out = run_ml_study(s.data_dir, s.config_dir, s.database_url, s.reports_dir / "ml", root,
                           split(a.symbols), split(a.timeframes), a.workers)
        print(json.dumps({k: out[k] for k in ("system_output", "n_ml_configs", "n_validation_looks_this_run",
                                              "prior_validation_looks", "report_path")}, indent=2))
        for r in out["summary"]:
            print(f"{r['model']:34s} eligible={r['eligible']!s:5s} val SR={r['val_sharpe']:6.2f} "
                  f"(B&H {r['bh_sharpe']:5.2f}) DSR={r['dsr']:.2f} fails={r['failed']}")
        return 0
    if a.action == "models":
        rows = [{"model_key": k, "active": reg.active(k), "versions": reg.versions(k),
                 "log_verified": reg.verify(k)[0]} for k in reg.keys()]
        print(json.dumps(rows, indent=2))
        return 0
    if not a.model_key:
        raise SystemExit("--model-key is required")
    if a.action == "activate":
        if not a.version:
            raise SystemExit("--version is required")
        from pathlib import Path
        tok = Path(a.token_file).read_text() if getattr(a, "token_file", None) else None
        reg.activate(a.model_key, a.version, a.actor, a.reason or "manual activation",
                     scope=getattr(a, "scope", "research"), owner_token=tok)
    elif a.action == "rollback":
        print(json.dumps({"active_after_rollback": reg.rollback(a.model_key, a.actor, a.reason or "manual rollback")}))
    elif a.action == "drift":
        print(json.dumps(drift_check(s, reg, a.model_key, a.auto_rollback), indent=2))
        return 0
    print(json.dumps({"model_key": a.model_key, "active": reg.active(a.model_key)}))
    return 0


def drift_check_all(s: Settings, auto_rollback: bool = True) -> dict:
    """Scheduled task body: drift check of every ACTIVE model; rollback on a PSI alert (automated rollback)."""
    from .registry import open_registry
    reg = open_registry(s)
    return {k: drift_check(s, reg, k, auto_rollback) for k in reg.keys() if reg.active(k)}


def drift_check(s: Settings, reg, model_key: str, auto_rollback: bool = False) -> dict:
    """Operational drift check for an ACTIVE model, on bars after its activation only (never research data from
    the holdout window: before activation nothing after the validation end is read)."""
    from ..market_data.store import load_dataset
    from .drift import drift_report
    from .features import build_features
    version = reg.active(model_key)
    if version is None:
        return {"model_key": model_key, "status": "no_active_model",
                "note": "research drift (validation vs development) is in the ML study report"}
    man = reg.manifest(model_key, version)
    act_ts = max(pd.Timestamp(e["ts"]) for e in reg.events(model_key)
                 if e["event"] == "activate" and e["version"] == version)
    df, _ = load_dataset(s.data_dir, man["symbol"], man["timeframe"])
    X = build_features(df)[man["features"]]
    X = X[X.index > act_ts]
    if len(X) < 30:
        return {"model_key": model_key, "status": "insufficient_data", "rows": len(X)}
    if not man.get("drift_reference"):
        return {"model_key": model_key, "status": "no_reference"}
    rep = drift_report(man["drift_reference"], X)
    out = {"model_key": model_key, "version": version, **rep}
    if rep["status"] == "drift" and auto_rollback:
        out["rolled_back_to"] = reg.rollback(model_key, "system_guardian", f"PSI drift {rep['drifted']}")
    return out
