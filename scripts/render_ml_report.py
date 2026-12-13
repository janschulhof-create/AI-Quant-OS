"""Render docs/ML_BASELINE_REPORT.md from an ML study JSON (default: newest in docs/evidence/ml/)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def f(x, nd=2):
    return "n/a" if x is None else f"{x:.{nd}f}"


def main(path: Path | None = None) -> Path:
    path = path or sorted((REPO / "docs/evidence/ml").glob("ml_study_*.json"))[-1]
    d = json.loads(path.read_text())
    L = ["# ML baseline report (§9)", "",
         f"Source: `{path.relative_to(REPO)}` (run {d['run_started']} -> {d['run_finished']}). REAL Binance spot "
         "public-archive data. Methodology: `docs/ML_BASELINES.md`.", "",
         f"**System output: {d['system_output']}.** {d['n_ml_configs']} model configurations evaluated by purged CV on "
         f"development data; {d['n_validation_looks_this_run']} one-time looks at the 2023-2024 validation split "
         f"(on top of {d['prior_validation_looks']} earlier validation looks in the ledger, all counted in the deflated "
         "Sharpe). Holdout accessed: no. Validation thresholds unchanged (`config/validation.yaml` v"
         f"{d['gates_version']}).", "",
         "## Validation (2023-2024), after costs", "",
         "| Model | Val Sharpe [95% CI] | Net return | PF | Trades | Exposure | DSR | AUC | ECE | Dev WF Sharpe | "
         "B&H / SMA200 / Expo-matched Sharpe | Failed checks |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    by = {(r["symbol"], r["timeframe"]): r for r in d["results"]}
    for s in d["summary"]:
        _, fam, sym, tf = s["model"].split(":")
        r = by[(sym, tf)]
        fr = r["families"][fam]
        v = fr["validation"]
        ci = v.get("sharpe_ci95") or [None, None]
        cls = v.get("classification") or {}
        cal = v.get("calibration") or {}
        b = r["benchmarks_validation"]
        L.append(f"| {fam} {sym} {tf} | {f(v['sharpe'])} [{f(ci[0])}, {f(ci[1])}] | {v['net_return']:.1%} | "
                 f"{f(v['profit_factor'])} | {v['n_trades']} | {v['exposure']:.0%} | {f(s['dsr'])} | "
                 f"{f(cls.get('auc'), 3)} | {f(cal.get('ece'), 3)} | {f(fr['walk_forward']['trading']['sharpe'])} | "
                 f"{f(b['buy_and_hold']['sharpe'])} / {f(b['sma_200']['sharpe'])} / {f(v['exposure_matched_sharpe'])} | "
                 f"{', '.join(s['failed']) or 'none'} |")
    L += ["", "DSR = deflated Sharpe probability, the stricter of the ML-configuration context and the validation-reuse "
          "context (threshold 0.95). Every model must also beat buy & hold, SMA-200, the exposure-matched benchmark "
          "and every simpler ML family by >= 0.2 Sharpe (incremental value after costs).", "",
          "## Discrimination and calibration", ""]
    L += ["| Symbol / TF | Dev base rate | Val base rate | Dev walk-forward log-loss vs base-rate forecast (logistic) | "
          "Max validation AUC | Research drift (validation vs dev, max PSI) |", "|---|---|---|---|---|---|"]
    for (sym, tf), r in by.items():
        lg = r["families"]["logistic"]["walk_forward"]["classification"]
        aucs = [r["families"][k]["validation"].get("classification", {}).get("auc") for k in r["families"] if k != "hmm"]
        drift = r["families"]["logistic"]["drift_validation_vs_dev"]
        L.append(f"| {sym} {tf} | {r['dev_base_rate']:.3f} | {r['val_base_rate']:.3f} | "
                 f"{lg['log_loss']:.4f} vs {lg['log_loss_base_rate']:.4f} | {max(a for a in aucs if a is not None):.3f} | "
                 f"{drift['max_psi']:.2f} ({drift['status']}; top: "
                 f"{', '.join(f'{k} {v:.2f}' for k, v in list(drift['psi'].items())[:3])}) |")
    L += ["", "## Feature importance (permutation, last walk-forward fold; top 5)", ""]
    for (sym, tf), r in by.items():
        for fam in ("logistic", "lightgbm"):
            top = list(r["families"][fam]["importance_permutation"].items())[:5]
            L.append(f"- {fam} {sym} {tf}: " + ", ".join(f"{k} {v:+.4f}" for k, v in top))
    L += ["", "## HMM regimes", ""]
    for (sym, tf), r in by.items():
        h = r["families"]["hmm"]
        bic = ", ".join(f"{k}: {v:.0f}" for k, v in h["bic"].items())
        L.append(f"- {sym} {tf}: {h['best_params']['n_states']} states by BIC ({bic}); "
                 f"converged={h['hmm']['converged']}; state means (z: return, vol) {h['hmm']['means_z']}")
    L += ["", "## Interpretation", "",
          "- No model passes: the correct output is NO TRADE for the ML track. Several models have positive "
          "validation Sharpe, but none beats simply holding the asset over 2023-2024 by the required margin, and none "
          "survives the deflated Sharpe once all configurations and validation looks are counted.",
          "- Out-of-sample AUCs are close to 0.5: the OHLCV features carry little predictable signal about the "
          "cost-adjusted forward return. Gradient boosting does not add reliable value over logistic regression.",
          "- The best single result (XGBoost ETHUSDT 4h) passes every check except the deflated Sharpe. It is a "
          "single lucky draw among many looks until shown otherwise; it is NOT promoted and must not be re-tuned on "
          "validation. Any follow-up needs a new, pre-registered study version, and its evidence would come from "
          "forward data.",
          "- Validation features drift strongly relative to development (PSI > 0.25), driven by the volatility "
          "features (vol_48, atr_14_rel, vol_12): 2023-2024 was a calmer regime than 2018-2022. Relationships learned "
          "in development therefore transfer poorly; volatility-normalised features are a candidate for study v2.", ""]
    out = REPO / "docs" / "ML_BASELINE_REPORT.md"
    out.write_text("\n".join(L))
    return out


if __name__ == "__main__":
    print(main(Path(sys.argv[1]) if len(sys.argv) > 1 else None))
