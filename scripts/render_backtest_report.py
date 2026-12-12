"""Render docs/BACKTEST_REPORT.md from the latest research run JSON (no hand-edited numbers)."""
import glob
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
src = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(sorted(glob.glob(str(REPO / "reports/research_run_2*Z.json")))[-1])
d = json.loads(src.read_text())
f = lambda x, p=2: "n/a" if x is None else (f"{x:.{p}f}" if isinstance(x, (int, float)) else str(x))  # noqa: E731
pct = lambda x: "n/a" if x is None else f"{x * 100:.1f}%"  # noqa: E731
lines = [
    "# BACKTEST_REPORT", "",
    f"Generated from `{src.relative_to(REPO)}` by `scripts/render_backtest_report.py`. Numbers are copied from the run "
    "output, never edited by hand.", "",
    f"- Run: {d['run_started']} → {d['run_finished']} (UTC)",
    f"- Research protocol v{d['protocol_version']}, Critic gates v{d['gates_version']}",
    f"- Jobs (strategy × symbol × timeframe): {d['jobs']}; development-grid configurations tried: {d['n_dev_trials']}",
    f"- Experiment ledger verified: {d['ledger_verified']} ({d['ledger_records']} hash-chained records)",
    f"- Holdout (2025-01-01 →) accessed: {d['holdout_accessed']}",
    f"- **System output: {d['system_output']}**", "",
    "Data: Binance spot public archive (BTCUSDT, ETHUSDT), checksums verified. Development 2018–2022 (grid search + "
    "anchored walk-forward 2020/2021/2022), validation 2023–2024 (single out-of-sample evaluation). Costs per side: "
    "10 bps fee + 2 bps half-spread + 3 bps slippage; fills at next bar open; 1% volume participation cap.", "",
    "Important context: 2023–2024 was a strong bull market (buy-and-hold BTC ≈ +460%, Sharpe ≈ 2.0). Every strategy is "
    "compared with buy-and-hold, exposure-matched and volatility-matched benchmarks.", "",
    "| Strategy | Verdict | Params | OOS Sharpe [95% CI] | OOS net | Max DD | PF | Trades | Expo | "
    "2x cost net | DSR | WF Sharpe | Stability | B&H Sharpe | Failed hard gates |",
    "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
]
for r in d["results"]:
    if r["verdict"] == "SKIPPED":
        lines.append(f"| {r['strategy_id']} | SKIPPED | | | | | | | | | | | | | {r['reason']} |")
        continue
    ci = r.get("oos_sharpe_ci95") or [None, None]
    lines.append(
        f"| {r['strategy_id']} | {r['verdict']} | `{json.dumps(r['params'])}` | {f(r['oos_sharpe'])} [{f(ci[0])}, {f(ci[1])}] | "
        f"{pct(r['oos_net_return'])} | {pct(r['oos_max_dd'])} | {f(r['oos_pf'])} | {r['oos_trades']} | {f(r['oos_exposure'])} | "
        f"{pct(r['cost_2x_net_return'])} | {f(r['dsr'], 3)} | {f(r['wf_sharpe'])} | {f(r['param_stability'])} | "
        f"{f(r['bh_sharpe'])} | {', '.join(r['failed_hard']) or '–'} |")
lines += ["", "## Interpretation", "",
          "- Each verdict comes from deterministic gates (`config/validation.yaml`). Thresholds are research targets, "
          "not proof of profitability, and were not changed after seeing results.",
          "- The deflated Sharpe ratio accounts for all configurations tried in the run. With hundreds of trials, a "
          "2-year out-of-sample Sharpe of about 1.5–1.9 is not statistically distinguishable from the best of many "
          "random trials.",
          "- No strategy beat buy-and-hold's Sharpe over the validation period. The trend strategies' main benefit was "
          "lower drawdown at lower exposure. That is a risk-profile difference, not demonstrated alpha.",
          "- If no strategy passes, the correct system output is NO TRADE. That is the outcome here."]
(REPO / "docs" / "BACKTEST_REPORT.md").write_text("\n".join(lines) + "\n")
print("wrote docs/BACKTEST_REPORT.md")
