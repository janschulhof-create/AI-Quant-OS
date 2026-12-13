"""§9 ML baseline study: purged CV + bounded search on development data, walk-forward OOS on development,
ONE ledgered look at the validation split per final model, promotion decision vs simpler baselines after costs.

The holdout is never touched (data is truncated at the validation end before anything else happens)."""
from __future__ import annotations

import json
import math
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from ..backtesting.costs import CostModel
from ..backtesting.engine import run_backtest
from ..backtesting.metrics import compute_metrics, deflated_sharpe
from ..config import load_yaml
from ..market_data.models import BARS_PER_YEAR
from ..market_data.store import load_dataset
from ..strategies.library import BuyAndHold, ConstantExposure, SimpleSMA
from ..validation.lookahead import check_lookahead
from ..validation.splits import ResearchSplits
from .cv import purged_kfold, purged_walk_forward
from .drift import drift_report, reference_profile
from .evaluation import calibration_table, classification_metrics, permutation_importances
from .features import FEATURE_VERSION, FEATURES, build_features
from .hmm import HMM_FEATURES, CausalGaussianHMM
from .labels import forward_return_labels
from .models import SIMPLER, importances, make_model, sample_configs
from .strategy import MLSignalStrategy

KEEP = ("sharpe", "sharpe_ci95", "sharpe_per_period", "net_return", "cagr", "max_drawdown", "profit_factor",
        "n_trades", "exposure", "turnover_ann", "cost_drag", "bars", "skew", "kurtosis", "start", "end")


def _m(res, ppy, block=None) -> dict:
    m = compute_metrics(res, ppy, bootstrap_block=block)
    return {k: m[k] for k in KEEP if k in m}


def _proba(model, X) -> np.ndarray:
    return model.predict_proba(X)[:, 1]


def _hysteresis(p: pd.Series, entry: float, exit_: float) -> pd.Series:
    from ..strategies.indicators import stateful_long
    return stateful_long(p > entry, p < exit_)


def _dataset(df: pd.DataFrame, horizon: int, threshold: float, end) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    """Features/labels for rows whose label is fully inside the window ending at `end` (no boundary leakage)."""
    X = build_features(df)[FEATURES]
    lab = forward_return_labels(df, horizon, threshold)
    ok = X.notna().all(axis=1) & lab.y.notna() & (lab.t1 <= end)
    return X[ok], lab.y[ok].astype(int), lab.t1[ok]


def _select_config(fam, cfgs, X, y, t1, ml_cfg, emb, seed) -> dict:
    """Purged-CV selection of one configuration on the given (training) rows only."""
    best = None
    for cfg in cfgs:
        ll = []
        for tr, te in purged_kfold(t1, ml_cfg["cv"]["n_splits"], emb):
            if len(tr) < 50 or y.iloc[tr].nunique() < 2:
                continue
            mdl = make_model(fam, cfg, seed).fit(X.iloc[tr], y.iloc[tr])
            ll.append(classification_metrics(y.iloc[te].to_numpy(), _proba(mdl, X.iloc[te]))["log_loss"])
        score = float(np.mean(ll)) if ll else float("inf")
        if best is None or score < best[0]:
            best = (score, cfg)
    return best[1]


def study_one(symbol: str, timeframe: str, data_dir: str, research_cfg: dict, ml_cfg: dict, gates: dict,
              model_root: str) -> dict:
    df, ds_id = load_dataset(Path(data_dir), symbol, timeframe)
    splits = ResearchSplits(research_cfg)
    hist_val, w_val = splits.history_until(df, "validation")      # nothing after the validation end exists here
    dev_hist, w_dev = splits.history_until(df, "development")
    costs = CostModel(**research_cfg["costs"])
    cash = research_cfg["initial_cash"]
    ppy = BARS_PER_YEAR[timeframe]
    block = research_cfg["bootstrap_block_bars"][timeframe]
    h = ml_cfg["label"]["horizon_bars"][timeframe]
    thr = 2 * (costs.fee_rate + costs.price_impact)
    seed = ml_cfg["seed"]
    emb = h if ml_cfg["cv"]["embargo_bars"] == "horizon" else int(ml_cfg["cv"]["embargo_bars"])

    X, y, t1 = _dataset(dev_hist, h, thr, w_dev.end)
    Xv, yv, _ = _dataset(hist_val, h, thr, w_val.end)
    Xv, yv = Xv[Xv.index >= w_val.start], yv[yv.index >= w_val.start]
    base_rate = float(y.mean())
    entry, exit_ = base_rate + ml_cfg["signal"]["entry_margin"], base_rate + ml_cfg["signal"]["exit_margin"]
    ref_profile = reference_profile(X)
    trials: list[dict] = []

    def bt(hist, target, window, c=costs):
        return run_backtest(hist, target.reindex(hist.index).fillna(0.0), c, initial_cash=cash,
                            start=window[0], end=window[1])

    # simple (non-ML) baselines on the same windows
    bench = {}
    for name, strat in {"buy_and_hold": BuyAndHold(), "sma_200": SimpleSMA()}.items():
        bench[name] = _m(bt(hist_val, strat.target_exposure(hist_val), (w_val.start, w_val.end)), ppy, block)

    families: dict[str, dict] = {}
    for fam in ml_cfg["families"]:
        cfgs = sample_configs(ml_cfg["search"]["spaces"][fam], ml_cfg["search"]["budget_per_family"], seed)
        scored = []
        for cfg in cfgs:
            ll, auc = [], []
            for tr, te in purged_kfold(t1, ml_cfg["cv"]["n_splits"], emb):
                mdl = make_model(fam, cfg, seed).fit(X.iloc[tr], y.iloc[tr])
                cm = classification_metrics(y.iloc[te].to_numpy(), _proba(mdl, X.iloc[te]))
                ll.append(cm["log_loss"])
                auc.append(cm["auc"])
            scored.append((float(np.mean(ll)), cfg, float(np.nanmean(auc))))
            trials.append({"kind": "ml_cv", "family": fam, "params": cfg, "cv_log_loss": float(np.mean(ll)),
                           "cv_auc": float(np.nanmean(auc))})
        scored.sort(key=lambda s: s[0])
        best_ll, best_cfg, best_auc = scored[0]

        # walk-forward OOS on development (expanding, purged). NESTED selection (protocol v2): the configuration
        # used for each test block is chosen by purged CV on that block's training rows only, so no test block
        # influenced the hyper-parameters that are scored on it (v1 reused best_cfg selected on all of dev).
        p_oof = pd.Series(np.nan, index=X.index)
        last = None
        nested = ml_cfg["walk_forward"].get("nested_selection", False)
        wf_cfgs = []
        for tr, te in purged_walk_forward(t1, ml_cfg["walk_forward"]["n_splits"],
                                          ml_cfg["walk_forward"]["min_train_frac"], emb):
            fold_cfg = _select_config(fam, cfgs, X.iloc[tr], y.iloc[tr], t1.iloc[tr], ml_cfg, emb, seed) \
                if nested else best_cfg
            wf_cfgs.append(fold_cfg)
            mdl = make_model(fam, fold_cfg, seed).fit(X.iloc[tr], y.iloc[tr])
            p_oof.iloc[te] = _proba(mdl, X.iloc[te])
            last = (mdl, te)
        mask = p_oof.notna()
        wf_cls = classification_metrics(y[mask].to_numpy(), p_oof[mask].to_numpy())
        wf_cal = calibration_table(y[mask].to_numpy(), p_oof[mask].to_numpy())
        wf_target = _hysteresis(p_oof.reindex(dev_hist.index), entry, exit_)
        wf_start = p_oof[mask].index[0]
        wf_trade = _m(bt(dev_hist, wf_target, (wf_start, w_dev.end)), ppy, block)
        perm = permutation_importances(last[0], X.iloc[last[1]], y.iloc[last[1]], seed)

        # final model: all development rows
        model = make_model(fam, best_cfg, seed).fit(X, y)
        strat = MLSignalStrategy(model_version="", family=fam, entry=entry, exit=exit_).bind(model, FEATURES)
        families[fam] = {"best_params": best_cfg, "cv_log_loss": best_ll, "cv_auc": best_auc,
                         "n_configs": len(cfgs), "walk_forward": {"classification": wf_cls, "calibration": wf_cal,
                                                                  "trading": wf_trade, "start": str(wf_start),
                                                                  "nested_selection": nested,
                                                                  "fold_configs": wf_cfgs},
                         "importance_native": importances(model, FEATURES), "importance_permutation": perm,
                         "_model": model, "_strategy": strat}

    # HMM regime model (unsupervised): BIC selection on development, walk-forward filtered probabilities
    Xh_dev = build_features(dev_hist)[HMM_FEATURES].dropna()
    bics = {}
    for k in ml_cfg["hmm"]["n_states"]:
        mm = CausalGaussianHMM(k, seed).fit(Xh_dev)
        z = (Xh_dev.to_numpy(float) - mm.mean_) / mm.scale_
        bics[k] = float(mm.model.bic(z))
    k_best = min(bics, key=bics.get)
    trials.append({"kind": "ml_hmm_bic", "family": "hmm", "bic": bics, "selected": k_best})
    p_h = pd.Series(np.nan, index=Xh_dev.index)
    t_idx = pd.Series(Xh_dev.index, index=Xh_dev.index)
    for tr, te in purged_walk_forward(t_idx, ml_cfg["walk_forward"]["n_splits"], ml_cfg["walk_forward"]["min_train_frac"]):
        mm = CausalGaussianHMM(k_best, seed).fit(Xh_dev.iloc[tr])
        p_h.iloc[te] = mm.p_best(Xh_dev.iloc[: te[-1] + 1]).iloc[te].to_numpy()
    h_target = _hysteresis(p_h.reindex(dev_hist.index), ml_cfg["hmm"]["entry"], ml_cfg["hmm"]["exit"])
    h_start = p_h.dropna().index[0]
    hmm_model = CausalGaussianHMM(k_best, seed).fit(Xh_dev)
    families["hmm"] = {"best_params": {"n_states": k_best}, "bic": bics, "n_configs": len(bics),
                       "walk_forward": {"trading": _m(bt(dev_hist, h_target, (h_start, w_dev.end)), ppy, block),
                                        "start": str(h_start)},
                       "hmm": hmm_model.describe(), "_model": hmm_model,
                       "_strategy": MLSignalStrategy(model_version="", family="hmm", entry=ml_cfg["hmm"]["entry"],
                                                     exit=ml_cfg["hmm"]["exit"]).bind(hmm_model, HMM_FEATURES)}

    # ONE look at validation per final model
    for fam, r in families.items():
        strat = r["_strategy"]
        la = check_lookahead(strat, hist_val)
        target = strat.target_exposure(hist_val)
        res = bt(hist_val, target, (w_val.start, w_val.end))
        full = compute_metrics(res, ppy, bootstrap_block=block)
        v = {k: full[k] for k in KEEP if k in full}
        v["net_return_2x_costs"] = compute_metrics(bt(hist_val, target, (w_val.start, w_val.end), costs.scaled(2.0)),
                                                   ppy)["net_return"]
        expo = ConstantExposure(exposure=float(np.clip(v["exposure"], 0, 1)))
        v["exposure_matched_sharpe"] = _m(bt(hist_val, expo.target_exposure(hist_val), (w_val.start, w_val.end)),
                                          ppy)["sharpe"]
        if fam != "hmm":
            v["classification"] = classification_metrics(yv.to_numpy(), _proba(r["_model"], Xv))
            v["calibration"] = calibration_table(yv.to_numpy(), _proba(r["_model"], Xv))
        r["validation"] = v
        r["lookahead"] = la
        r["drift_validation_vs_dev"] = drift_report(ref_profile, build_features(hist_val)[FEATURES]
                                                    .loc[w_val.start:w_val.end],
                                                    ml_cfg["drift"]["psi_warning"], ml_cfg["drift"]["psi_alert"])
    return {"symbol": symbol, "timeframe": timeframe, "dataset_id": ds_id, "horizon_bars": h,
            "label_threshold": thr, "dev_base_rate": base_rate, "entry": entry, "exit": exit_,
            "n_dev_rows": len(X), "n_val_rows": len(Xv), "val_base_rate": float(yv.mean()),
            "benchmarks_validation": bench, "families": families, "trials": trials,
            "drift_reference": ref_profile, "feature_version": FEATURE_VERSION}


def promotion_inputs(fam: str, r: dict, all_fams: dict, bench: dict, dsr: float) -> dict:
    """Everything the promotion decision needs, stored with the evaluation so the decision can be RECOMPUTED at
    activation time against the then-current thresholds (registry.decide_promotion)."""
    v = r["validation"]
    return {"lookahead_passed": bool(r["lookahead"]["passed"]), "sharpe": v["sharpe"],
            "profit_factor": v["profit_factor"], "net_return": v["net_return"],
            "net_return_2x_costs": v["net_return_2x_costs"], "dsr": dsr,
            "bh_sharpe": bench["buy_and_hold"]["sharpe"], "sma_sharpe": bench["sma_200"]["sharpe"],
            "exposure_matched_sharpe": v["exposure_matched_sharpe"],
            "simpler": {s: all_fams[s]["validation"]["sharpe"] for s in SIMPLER.get(fam, [])}}


def promotion_decision(fam: str, r: dict, all_fams: dict, bench: dict, gates: dict, ml_cfg: dict, dsr: float) -> dict:
    from .registry import decide_promotion
    return decide_promotion(promotion_inputs(fam, r, all_fams, bench, dsr), gates, ml_cfg)


def prior_ml_context(reg) -> tuple[int, dict[str, int]]:
    """Cross-run multiple-testing context from the experiment ledger: number of DISTINCT ML configurations ever
    cross-validated, and prior validation looks per market (symbol, timeframe)."""
    from sqlalchemy import select

    from ..registry.db import ExperimentRow
    cfgs, looks = set(), {}
    with reg.sf() as s:
        for sid, kind, payload in s.execute(select(ExperimentRow.strategy_id, ExperimentRow.kind,
                                                   ExperimentRow.payload)
                                            .where(ExperimentRow.kind.in_(("ml_cv", "oos_validation")))):
            if not sid.startswith("ml:"):
                continue
            p = json.loads(payload)
            if kind == "ml_cv":
                cfgs.add(f"{sid}|{json.dumps(p.get('params'), sort_keys=True)}")
            else:
                mk = f"{p.get('symbol')}:{p.get('timeframe')}"
                looks[mk] = looks.get(mk, 0) + 1
    return len(cfgs), looks


def run_ml_study(data_dir: Path, config_dir: Path, database_url: str | None, reports_dir: Path, model_root: Path,
                 symbols: list[str] | None = None, timeframes: list[str] | None = None,
                 workers: int = 4, ml_cfg: dict | None = None) -> dict:
    rcfg = load_yaml(config_dir / "research.yaml")
    gates = load_yaml(config_dir / "validation.yaml")
    ml_cfg = ml_cfg or load_yaml(config_dir / "ml.yaml")
    if not database_url:
        raise ValueError("the ML study needs the experiment ledger database (every validation look is ledgered)")
    from ..orchestration.research_pipeline import validation_selection_context
    from ..registry.db import Registry, make_session_factory
    from .registry import ModelRegistry
    sf = make_session_factory(database_url)
    reg = Registry(sf)
    val_ctx = validation_selection_context(reg)
    prior_cfgs, prior_looks = prior_ml_context(reg)
    budget = int((ml_cfg.get("validation_reuse") or {}).get("max_prior_looks_per_market", 0))
    jobs, refused = [], []
    for sym in symbols or ml_cfg["symbols"]:
        for tf in timeframes or ml_cfg["timeframes"]:
            if budget and prior_looks.get(f"{sym}:{tf}", 0) >= budget:
                refused.append({"symbol": sym, "timeframe": tf, "prior_looks": prior_looks[f"{sym}:{tf}"],
                                "reason": "validation split already inspected the maximum number of times; "
                                          "a new look needs fresh validation data (owner decision)"})
            else:
                jobs.append((sym, tf))
    started = datetime.now(UTC)
    args = [(s, t, str(data_dir), rcfg, ml_cfg, gates, str(model_root)) for s, t in jobs]
    if workers > 1 and len(jobs) > 1:
        with ProcessPoolExecutor(min(workers, len(jobs))) as ex:
            results = list(ex.map(study_one, *zip(*args, strict=True)))
    else:
        results = [study_one(*a) for a in args]
    mreg = ModelRegistry(model_root, sf, config_dir)

    n_cfg = sum(f["n_configs"] for r in results for f in r["families"].values())
    wf_sr = np.array([f["walk_forward"]["trading"]["sharpe"] for r in results for f in r["families"].values()])
    wf_var_ann = float(np.nanvar(wf_sr, ddof=1)) if len(wf_sr) > 1 else 0.0
    n_val_looks = sum(len(r["families"]) for r in results)
    val_sr = np.array([f["validation"]["sharpe"] for r in results for f in r["families"].values()])
    summary = []
    for r in results:
        ppy = BARS_PER_YEAR[r["timeframe"]]
        for fam, f in r["families"].items():
            v = f["validation"]
            sid = f"ml:{fam}:{r['symbol']}:{r['timeframe']}"
            ctxs = {"ml_configs": (max(n_cfg + prior_cfgs, 2), wf_var_ann / ppy),
                    "validation_looks": (val_ctx[0] + n_val_looks,
                                         float(np.var(np.r_[val_sr], ddof=1)) / ppy if len(val_sr) > 1 else 0.0)}
            dsr_by = {k: deflated_sharpe(v["sharpe_per_period"], v["bars"], v["skew"], v["kurtosis"], n, var)
                      for k, (n, var) in ctxs.items()}
            dsr = min(dsr_by.values())
            dec = promotion_decision(fam, f, r["families"], r["benchmarks_validation"], gates, ml_cfg, dsr)
            dec["dsr_contexts"] = {k: {"n": ctxs[k][0], "dsr": dsr_by[k]} for k in ctxs}
            f["promotion"] = dec
            manifest = {"family": fam, "symbol": r["symbol"], "timeframe": r["timeframe"],
                        "dataset_id": r["dataset_id"], "feature_version": r["feature_version"],
                        "features": HMM_FEATURES if fam == "hmm" else FEATURES,
                        "train_window": "development", "params": f["best_params"],
                        "signal": f["_strategy"].params, "label": {"horizon_bars": r["horizon_bars"],
                                                                   "threshold": r["label_threshold"]},
                        "seed": ml_cfg["seed"], "ml_config_version": ml_cfg["version"],
                        "drift_reference": r["drift_reference"] if fam != "hmm" else None}
            key = f"{fam}_{r['symbol']}_{r['timeframe']}"
            version = mreg.register(key, f["_model"], manifest)
            f["model_version"] = version
            hashes = []
            for t in r["trials"]:
                if t.get("family") == fam:
                    hashes.append(reg.record_experiment(sid, version, r["dataset_id"], "development", t["kind"], t))
            hashes.append(reg.record_experiment(sid, version, r["dataset_id"], "development", "ml_walk_forward",
                                                {"family": fam, **f["walk_forward"]["trading"]}))
            hashes.append(reg.record_experiment(sid, version, r["dataset_id"], "validation", "oos_validation",
                                                {"family": fam, "symbol": r["symbol"], "timeframe": r["timeframe"],
                                                 "metrics": {k: v[k] for k in ("sharpe", "net_return", "profit_factor",
                                                                               "max_drawdown", "n_trades")}}))
            hashes.append(reg.record_experiment(sid, version, r["dataset_id"], "validation", "ml_promotion_decision",
                                                dec))
            from sqlalchemy import select

            from ..registry.db import ExperimentRow
            with sf() as ss:
                seqs = list(ss.scalars(select(ExperimentRow.seq).where(ExperimentRow.record_hash.in_(hashes))))
            evaluation = {"evaluated_at": datetime.now(UTC).isoformat(), "split": "validation",
                          "dataset_id": r["dataset_id"],
                          "validation": {k: v[k] for k in ("sharpe", "net_return", "max_drawdown", "profit_factor",
                                                           "n_trades")},
                          "promotion_inputs": promotion_inputs(fam, f, r["families"], r["benchmarks_validation"], dsr),
                          "promotion": dec}
            mreg.record_evaluation(key, version, evaluation, ledger_seqs=seqs)
            summary.append({"model": sid, "version": version, "eligible": dec["eligible"], "failed": dec["reasons"],
                            "val_sharpe": v["sharpe"], "val_net_return": v["net_return"],
                            "val_pf": v["profit_factor"], "val_trades": v["n_trades"], "dsr": dsr,
                            "val_auc": (v.get("classification") or {}).get("auc"),
                            "wf_dev_sharpe": f["walk_forward"]["trading"]["sharpe"],
                            "bh_sharpe": r["benchmarks_validation"]["buy_and_hold"]["sharpe"]})
    out = {"run_started": started.isoformat(), "run_finished": datetime.now(UTC).isoformat(),
           "ml_config_version": ml_cfg["version"], "gates_version": gates["version"],
           "n_ml_configs": n_cfg, "n_validation_looks_this_run": n_val_looks,
           "prior_validation_looks": val_ctx[0], "prior_ml_configs": prior_cfgs,
           "validation_budget_refused": refused, "holdout_accessed": False,
           "system_output": "ML_CANDIDATES_FOR_CRITIC" if any(s["eligible"] for s in summary) else "NO TRADE (ML)",
           "summary": summary,
           "results": [{k: v for k, v in r.items() if k not in ("drift_reference",)}
                       | {"families": {fam: {k: v for k, v in f.items() if not k.startswith("_")}
                                       for fam, f in r["families"].items()}} for r in results]}
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"ml_study_{started.strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(out, indent=2, default=_json_default))
    out["report_path"] = str(path)
    return out


def _json_default(o):
    if isinstance(o, float) and math.isnan(o):
        return None
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    return str(o)
