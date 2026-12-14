"""End-to-end deterministic research workflow (Phase 1, no LLM involvement).

For each strategy x symbol x timeframe:
  register -> grid search on DEVELOPMENT (plateau selection, all trials ledgered)
  -> anchored walk-forward inside development -> single evaluation on VALIDATION (out-of-sample)
  -> cost stress, benchmarks, look-ahead check, deflated Sharpe -> Critic verdict -> lifecycle transition.
The HOLDOUT is never touched here. If nothing passes, the system output is NO TRADE.
"""
from __future__ import annotations

import json
import math
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from ..backtesting.costs import CostModel, ExecutionConstraints
from ..backtesting.engine import run_backtest
from ..backtesting.metrics import compute_metrics, deflated_sharpe
from ..config import load_yaml
from ..market_data.models import BARS_PER_YEAR
from ..market_data.store import load_dataset
from ..optimization.grid import run_grid
from ..registry.db import DuplicateHypothesis, Registry, make_session_factory
from ..registry.lifecycle import Actor, State
from ..registry.promotion import gates_digest
from ..strategies.library import BENCHMARKS, STRATEGIES
from ..validation.critic import evaluate_gates
from ..validation.lookahead import check_lookahead
from ..validation.splits import ResearchSplits

GRID_BUDGET = 64


@dataclass
class Job:
    strategy: str
    symbol: str
    timeframe: str


def _bt(df, strat, window, costs, cash):
    target = strat.target_exposure(df)
    return run_backtest(df, target, costs, ExecutionConstraints(), cash, window.start, window.end)


def research_one(job: Job, data_dir: str, research_cfg: dict) -> dict:
    """Library strategy job (runs in a worker process). Returns evidence and trial records."""
    cls = STRATEGIES[job.strategy]
    meta = {"family": cls.family, "source": cls.source, "rationale": cls.rationale,
            "weaknesses": cls.known_weaknesses, "code_hash": cls.code_hash()}
    return evaluate_strategy(cls, cls.param_grid, job.__dict__, data_dir, research_cfg, meta)


def evaluate_strategy(factory, param_grid: dict, job: dict, data_dir: str, research_cfg: dict, meta: dict,
                      signature: bool = False) -> dict:
    """Full validation evidence for ONE hypothesis: dev grid (plateau), anchored walk-forward, one OOS evaluation,
    cost stress, benchmarks, look-ahead check. `factory(**params)` builds the strategy. Never touches the holdout."""
    cls = factory
    job = type("JobView", (), job)
    df, ds_id = load_dataset(Path(data_dir), job.symbol, job.timeframe)
    splits = ResearchSplits(research_cfg)
    costs = CostModel(**research_cfg["costs"])
    cash = research_cfg["initial_cash"]
    ppy = BARS_PER_YEAR[job.timeframe]
    trials: list[dict] = []

    dev_df, dev_w = splits.history_until(df, "development")

    def dev_eval(cfg, hist=dev_df, window=dev_w, tag="dev"):
        try:
            strat = cls(**cfg)
        except ValueError as exc:
            trials.append({"kind": f"grid_{tag}", "params": cfg, "status": "invalid", "error": str(exc)})
            return None
        m = compute_metrics(_bt(hist, strat, window, costs, cash), ppy)
        trials.append({"kind": f"grid_{tag}", "params": strat.params, "config_hash": strat.config_hash(),
                       "status": "ok", "metrics": {k: m[k] for k in ("sharpe", "net_return", "max_drawdown",
                                                                     "n_trades", "profit_factor")},
                       "sharpe_ann": m["sharpe"]})
        return m["sharpe"]

    best, opt_diag, _scores = run_grid(param_grid, dev_eval, GRID_BUDGET)
    strat = cls(**best)

    # Anchored walk-forward inside development: select on data before each test year, test on that year.
    wf_returns = []
    for year in research_cfg["walk_forward"]["test_years"]:
        tr_end = pd.Timestamp(f"{year - 1}-12-31 23:59:59", tz="UTC")
        te = type(dev_w)(pd.Timestamp(f"{year}-01-01", tz="UTC"), pd.Timestamp(f"{year}-12-31 23:59:59", tz="UTC"))
        hist_tr = dev_df[dev_df.index <= tr_end]
        tr_w = type(dev_w)(dev_w.start, tr_end)
        fold_best, _, _ = run_grid(param_grid, lambda c, h=hist_tr, w=tr_w, y=year: dev_eval(c, h, w, f"wf{y}"), GRID_BUDGET)
        hist_te = dev_df[dev_df.index <= te.end]
        r = _bt(hist_te, cls(**fold_best), te, costs, cash).returns.iloc[1:]
        wf_returns.append(r)
    wf_r = pd.concat(wf_returns).to_numpy() if wf_returns else np.array([])
    wf = {"folds": len(wf_returns),
          "sharpe": float(wf_r.mean() / wf_r.std(ddof=1) * math.sqrt(ppy)) if len(wf_r) > 2 and wf_r.std() > 0 else 0.0}

    # Single out-of-sample evaluation on the validation split.
    val_df, val_w = splits.history_until(df, "validation")
    block = research_cfg["bootstrap_block_bars"][job.timeframe]
    bh = _bt(val_df, BENCHMARKS["bench_buy_and_hold"](), val_w, costs, cash)
    oos_res = _bt(val_df, strat, val_w, costs, cash)
    oos = compute_metrics(oos_res, ppy, benchmark=bh, bootstrap_block=block)
    trials.append({"kind": "oos_validation", "params": strat.params, "config_hash": strat.config_hash(),
                   "status": "ok", "metrics": oos})
    stress = {}
    for k in research_cfg["cost_stress_multipliers"]:
        m = compute_metrics(_bt(val_df, strat, val_w, costs.scaled(k), cash), ppy)
        stress[str(k)] = {"net_return": m["net_return"], "sharpe": m["sharpe"]}
    benches = {}
    for name in ("bench_cash", "bench_buy_and_hold", "bench_simple_sma"):
        m = compute_metrics(_bt(val_df, BENCHMARKS[name](), val_w, costs, cash), ppy)
        benches[name] = {"net_return": m["net_return"], "sharpe": m["sharpe"], "max_drawdown": m["max_drawdown"]}
    expo = BENCHMARKS["bench_constant_exposure"](exposure=oos["exposure"])
    m = compute_metrics(_bt(val_df, expo, val_w, costs, cash), ppy)
    benches["exposure_matched"] = {"net_return": m["net_return"], "sharpe": m["sharpe"], "exposure": oos["exposure"]}
    bh_m = compute_metrics(bh, ppy)
    vol_w = min(1.0, oos["ann_vol"] / bh_m["ann_vol"]) if bh_m["ann_vol"] > 0 else 0.0
    m = compute_metrics(_bt(val_df, BENCHMARKS["bench_constant_exposure"](exposure=vol_w), val_w, costs, cash), ppy)
    benches["vol_matched"] = {"net_return": m["net_return"], "sharpe": m["sharpe"], "exposure": vol_w}

    look = check_lookahead(strat, val_df)
    dev_sr_ann = [t["sharpe_ann"] for t in trials if t.get("kind") == "grid_dev" and t["status"] == "ok"]
    sig = None
    if signature:  # behavioural signature: weekly mean dev exposure, for "substantially identical" detection
        sig = strat.target_exposure(dev_df).loc[dev_w.start:].resample("7D").mean().round(4).tolist()
    return {"job": {"strategy": getattr(job, "strategy", "composed"), "symbol": job.symbol,
                    "timeframe": job.timeframe}, "dataset_id": ds_id, "strategy_meta": meta, "signature": sig,
            "selected_params": strat.params, "config_hash": strat.config_hash(), "optimization": opt_diag,
            "walk_forward": wf, "oos": oos, "cost_stress": stress, "benchmarks": benches, "lookahead": look,
            "dev_trial_sharpes_ann": dev_sr_ann, "trials": trials}


def run_research(data_dir: Path, config_dir: Path, database_url: str, reports_dir: Path,
                 strategies: list[str] | None = None, symbols: list[str] | None = None,
                 timeframes: list[str] | None = None, workers: int = 4) -> dict:
    rcfg = load_yaml(config_dir / "research.yaml")
    gates = load_yaml(config_dir / "validation.yaml")
    reg = Registry(make_session_factory(database_url))
    jobs = [Job(s, sym, tf) for s in (strategies or list(STRATEGIES))
            for sym in (symbols or rcfg["universe"]["symbols"]) for tf in (timeframes or rcfg["universe"]["timeframes"])]
    started = datetime.now(UTC)
    if workers > 1:
        with ProcessPoolExecutor(workers) as ex:
            results = list(ex.map(research_one, jobs, [str(data_dir)] * len(jobs), [rcfg] * len(jobs)))
    else:
        results = [research_one(j, str(data_dir), rcfg) for j in jobs]

    # Multiple-testing context: every configuration tried in THIS run across all jobs (dev grid only).
    # Trial Sharpe dispersion is measured on ANNUALISED Sharpes (comparable across timeframes) and
    # converted to the per-period scale of each job before deflating (var_pp = var_ann / periods_per_year).
    all_sr = np.array([s for r in results for s in r["dev_trial_sharpes_ann"]])
    n_trials = len(all_sr)
    trial_var_ann = float(all_sr.var(ddof=1)) if n_trials > 1 else 0.0
    summary = [judge_and_record(reg, r, gates, n_trials, trial_var_ann) for r in results]
    approved = [s for s in summary if s["verdict"] == "APPROVED_FOR_PAPER"]
    ok, n = reg.verify_ledger()
    out = {"run_started": started.isoformat(), "run_finished": datetime.now(UTC).isoformat(),
           "protocol_version": rcfg["protocol_version"], "gates_version": gates["version"],
           "jobs": len(jobs), "n_dev_trials": n_trials, "ledger_verified": ok, "ledger_records": n,
           "holdout_accessed": False, "system_output": "PAPER_CANDIDATES" if approved else "NO TRADE",
           "results": summary}
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"research_run_{started.strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(out, indent=2, default=str))
    out["report_path"] = str(path)
    return out


def validation_selection_context(reg: Registry) -> tuple[int, float]:
    """Multiple-testing context of the VALIDATION split itself (audit 2026-12-12, STATISTICAL_INTEGRITY_AUDIT.md).

    Every strategy whose out-of-sample result was looked at is one more selection on the same validation data, so
    the validation split is no longer untouched evidence. Returns (number of distinct configurations evaluated on
    validation, variance of their annualised OOS Sharpes). The raw count is used, not an effective N: correlation
    between candidates can only reduce the effective number, so the raw count is the conservative choice."""
    from sqlalchemy import select

    from ..registry.db import ExperimentRow
    seen: dict[str, float] = {}
    with reg.sf() as s:
        for sid, ch, payload in s.execute(select(ExperimentRow.strategy_id, ExperimentRow.config_hash,
                                                 ExperimentRow.payload).where(ExperimentRow.kind == "oos_validation")):
            p = json.loads(payload)
            sr = (p.get("metrics") or {}).get("sharpe")
            if sr is not None and np.isfinite(sr):
                seen[f"{sid}|{ch}"] = float(sr)
    vals = np.array(list(seen.values()))
    return len(vals), float(vals.var(ddof=1)) if len(vals) > 1 else 0.0


def judge_and_record(reg: Registry, r: dict, gates: dict, n_trials: int, trial_var_ann: float,
                     strategy_id: str | None = None, rule: str | None = None,
                     extra_contexts: list[tuple[str, int, float]] | None = None) -> dict:
    """Register (dedupe), ledger every trial, apply the Critic gates and move the lifecycle. Returns a summary row.

    `n_trials` / `trial_var_ann` describe the multiple-testing context the deflated Sharpe must account for."""
    j = r["job"]
    sid = strategy_id or f"{j['strategy']}:{j['symbol']}:{j['timeframe']}"
    meta = r["strategy_meta"]
    try:
        reg.register_strategy(sid, meta["family"], rule or f"{j['strategy']} {j['symbol']} {j['timeframe']}",
                              meta["source"], meta["rationale"], meta["weaknesses"])
    except DuplicateHypothesis as exc:
        return {"strategy_id": sid, "verdict": "SKIPPED", "reason": str(exc)}
    state = State(reg.get(sid).state)
    if state not in (State.DISCOVERED, State.SPECIFIED, State.IMPLEMENTED, State.BACKTESTED):
        return {"strategy_id": sid, "verdict": "SKIPPED", "reason": f"already {state.value}"}
    vid = reg.add_version(sid, meta["code_hash"], r["config_hash"], r["selected_params"])
    # Resumable after a crash: continue from the current state (re-ledgering only makes the DSR stricter).
    if reg.get(sid).state == State.DISCOVERED.value:
        reg.transition(sid, State.SPECIFIED, Actor.RESEARCH, "specification registered", version_id=vid)
    if reg.get(sid).state == State.SPECIFIED.value:
        reg.transition(sid, State.IMPLEMENTED, Actor.RESEARCH, "implementation available", version_id=vid)
    for t in r["trials"]:
        reg.record_experiment(sid, t.get("config_hash", "invalid"), r["dataset_id"],
                              "validation" if t["kind"] == "oos_validation" else "development", t["kind"],
                              {**t, "symbol": j["symbol"], "timeframe": j["timeframe"]})
    if reg.get(sid).state == State.IMPLEMENTED.value:
        reg.transition(sid, State.BACKTESTED, Actor.RESEARCH, "development grid + walk-forward completed",
                       {"optimization": r["optimization"], "walk_forward": r["walk_forward"]}, vid)
    o = r["oos"]
    trial_var = trial_var_ann / BARS_PER_YEAR[j["timeframe"]]
    contexts = {"dev_trials": (n_trials, trial_var)}
    for name, n_ctx, var_ann_ctx in extra_contexts or []:
        # the strategy itself is one more look at validation
        contexts[name] = (n_ctx + 1, var_ann_ctx / BARS_PER_YEAR[j["timeframe"]])
    dsr_by = {k: deflated_sharpe(o["sharpe_per_period"], o["bars"], o["skew"], o["kurtosis"], n, v)
              for k, (n, v) in contexts.items()}
    binding = min(dsr_by, key=dsr_by.get)  # never weaker than the dev-trial context alone
    r["deflated_sharpe"] = dsr_by[binding]
    r["dsr_contexts"] = {k: {"n": contexts[k][0], "dsr": dsr_by[k]} for k in contexts} | {"binding": binding}
    r["n_trials_run"] = n_trials
    decision = evaluate_gates(r, gates)
    evidence = {k: r[k] for k in ("oos", "cost_stress", "benchmarks", "lookahead", "walk_forward",
                                  "optimization", "deflated_sharpe", "dsr_contexts", "n_trials_run", "dataset_id")}
    evidence["decision"] = decision
    evidence["validation_config_digest"] = gates_digest(gates)  # the thresholds this verdict was judged under
    evidence["symbol"], evidence["timeframe"] = j["symbol"], j["timeframe"]
    reg.record_experiment(sid, r["config_hash"], r["dataset_id"], "validation", "critic_verdict", evidence)
    if decision["verdict"] == "APPROVED_FOR_PAPER":
        reg.transition(sid, State.VALIDATED, Actor.CRITIC, "all gates passed", evidence, vid)
    elif decision["verdict"] == "REJECTED":
        reg.transition(sid, State.REJECTED, Actor.CRITIC, "failed hard gates: " + ", ".join(decision["failed_hard"]),
                       evidence, vid)
    return {"strategy_id": sid, "verdict": decision["verdict"], "params": r["selected_params"],
            "failed_hard": decision["failed_hard"], "failed_soft": decision["failed_soft"],
            "hard_gates": decision["hard_gates"],
            "oos_sharpe": o["sharpe"], "oos_sharpe_ci95": o.get("sharpe_ci95"),
            "oos_net_return": o["net_return"], "oos_max_dd": o["max_drawdown"],
            "oos_pf": o["profit_factor"], "oos_trades": o["n_trades"], "oos_exposure": o["exposure"],
            "cost_2x_net_return": r["cost_stress"]["2.0"]["net_return"],
            "dsr": r["deflated_sharpe"], "dsr_contexts": r["dsr_contexts"], "wf_sharpe": r["walk_forward"]["sharpe"],
            "param_stability": r["optimization"].get("neighbour_positive_share"),
            "bh_sharpe": r["benchmarks"]["bench_buy_and_hold"]["sharpe"],
            "bh_net_return": r["benchmarks"]["bench_buy_and_hold"]["net_return"],
            "lookahead_passed": r["lookahead"]["passed"], "dataset_id": r["dataset_id"][:12],
            "config_hash": r["config_hash"]}
