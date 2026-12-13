# §9 Machine-learning baselines

Status: implemented and run on real data (results: `docs/ML_BASELINE_REPORT.md`, rendered from
`reports/ml/ml_study_*.json`). Code: `src/aiq/machine_learning/`. Config: `config/ml.yaml` (v1, fixed before the
first run). Command: `uv run aiq ml study`.

## What is evaluated
| Family | Role | Implementation |
|---|---|---|
| Logistic regression | interpretable baseline; every more complex model must beat it | scikit-learn `StandardScaler` + L2 `LogisticRegression` in one pipeline |
| Random Forest | non-linear, bagging | scikit-learn, `n_jobs=1`, fixed seed |
| LightGBM | gradient boosting | `lightgbm` 4.7.0, `deterministic=True`, single thread |
| XGBoost | gradient boosting | `xgboost-cpu` 3.4.1 (`hist`), single thread |
| Hidden Markov Model | interpretable regime model (§6.9) | `hmmlearn` 0.3.3 fit + OUR forward filter (see below) |

Deep learning and reinforcement learning are intentionally not implemented (§9: only after the simpler approaches
have been properly evaluated, which this study does first).

## Pipeline (per symbol x timeframe)
1. **Data boundary.** The dataset is truncated at the validation end (`ResearchSplits.history_until`) before anything
   else happens; the holdout (2025-01-01 onward) is never loaded.
2. **Features** (`features.py`): 17 causal OHLCV features (log returns over 1-24 bars, realised volatility and its
   ratio, distance to SMA 20/50/200, SMA slope, RSI, 20-bar range position, ATR, volume z-score, bar body). Each value
   at bar t uses bars <= t only (prefix-invariance test).
3. **Labels** (`labels.py`): decision at close t, entry at open t+1, exit at open t+1+h (the backtester's execution
   convention). Label = 1 iff the forward return beats the round-trip cost (2 x (fee + half-spread + slippage) = 30
   bps). h = 6 bars on 4h, 5 bars on 1d. Development labels whose exit price falls into the validation period are
   dropped (no boundary leakage).
4. **Train-only preprocessing**: scaling is a pipeline step, so it is re-fitted on the training rows of every fold.
5. **Bounded hyperparameter search**: at most 8 configs per family (`search.budget_per_family`), scored by mean
   log-loss over 5 **purged k-fold** splits with an embargo of h bars (`cv.py`, López de Prado AFML ch. 7). Every
   config is ledgered (`ml_cv`).
6. **Walk-forward OOS on development**: expanding window, purged; out-of-fold probabilities feed a long-only signal
   (enter when P(up) > dev base rate + 0.05, exit below the base rate; fixed a priori, not tuned) that is backtested
   with full costs. Calibration (equal-count reliability table, ECE), discrimination (AUC, log-loss, Brier vs the
   base-rate forecast), native and permutation feature importance are recorded.
7. **Final model** = best config re-fitted on all development rows.
8. **One look at validation** (2023-2024) per final model: look-ahead check, trading metrics with block-bootstrap
   Sharpe CI, 2x cost stress, buy & hold, SMA-200 and exposure-matched benchmarks, classification and calibration on
   validation labels. Each look is ledgered as `oos_validation`, so it enters the validation-reuse multiple-testing
   context used by every later strategy (`validation_selection_context`).
9. **Promotion decision** (`pipeline.promotion_decision`): all hard gates of `config/validation.yaml` (unchanged) +
   deflated Sharpe (stricter of the ML-config context and the validation-reuse context, including the 121 earlier
   validation looks) + **incremental value after costs**: validation Sharpe must exceed buy & hold, SMA-200, the
   exposure-matched benchmark and every simpler ML family (logistic for the tree models) by >= 0.2.
   "Eligible" only means the model may be proposed to the Critic / paper pipeline. Nothing is activated
   automatically.
10. **Registry** (`registry.py`, hardened 2026-12-13 after the owner's integration review). The database, not the
    files next to the artifact, is authoritative: `ml_models` (artifact digest, manifest digest, dataset id, feature
    version, ML config version), `ml_evaluations` (protocol `ml-eval-v2`, promotion inputs, ledger sequence numbers,
    dataset id) and `ml_events` (hash chain with unique `prev_hash`), all append-only (ORM guard + PostgreSQL
    trigger). Artifacts are written atomically with mode 0600.
    **Serialization.** joblib/pickle executes code on load, so an artifact is treated as executable: it is loaded only
    when its sha256 equals the digest in the DB record, from inside the controlled model root, with no symlink or path
    escape (a tampered or substituted file is refused before unpickling; tested with a malicious pickle). Formats
    without code execution (ONNX, LightGBM text dumps, skops) were evaluated; they do not cover every model family
    used here (HMM filter state, scikit-learn pipelines) without extra dependencies, so authenticated pickle is kept
    and the trust boundary is the DB digest.
    **Activation** recomputes the promotion decision from the stored inputs with the CURRENT gates (an editable
    "eligible" flag is never trusted) and fails closed when anything is missing, stale (`max_evaluation_age_days`) or
    inconsistent: chain, manifest digest, artifact re-hash, feature and config versions, latest evaluation, protocol
    version, dataset, ledger records (verified and bound). `--scope research` is the default; `--scope production`
    additionally needs an owner-signed `ml.activate_production` token. Registration, evaluation, activation,
    suspension and rollback run in single PostgreSQL transactions under a named lock.
    **Rollback** revalidates every candidate with the same checks; skipped candidates are recorded; with no eligible
    target the model is suspended (NO TRADE). A rejected, stale or corrupted version is never activated.
    **Selection.** `walk_forward.nested_selection` chooses the configuration inside each training fold (no
    re-optimisation on inspected validation data); `validation_reuse.max_prior_looks_per_market` caps validation looks
    per market and prior ML configurations enter the deflated-Sharpe trial count (cross-run multiple testing).
11. **Drift and rollback**: the manifest stores the training feature distribution (decile edges + proportions).
    `aiq ml drift` and the daily scheduled `ml_drift_check` compute PSI on bars **after activation** only and roll the
    model back automatically on an alert (PSI > 0.25). Research drift (validation vs development) is reported in the
    study.

## HMM: why our own forward filter
`hmmlearn`'s `predict` / `predict_proba` use Viterbi / forward-backward smoothing, i.e. they condition on future
observations. Using them for trading decisions would be look-ahead. We use hmmlearn only to fit the parameters on
training data and compute filtered probabilities P(state_t | x_1..x_t) ourselves (`hmm.py`, prefix-invariance
test). States are ranked by their training-period mean return; the strategy is long while the filtered probability
of the best state is > 0.6 (exit < 0.4). The number of states (2 or 3) is chosen by BIC on development data.

## Reproducibility
Fixed seeds, single-threaded learners; re-running the study yields identical model versions
(`test_ml_study_is_ledgered_reproducible_and_never_auto_activates`).

## Commands
```
uv run aiq ml study [--symbols BTCUSDT --timeframes 1d --workers 4]
uv run aiq ml models
uv run aiq ml activate --model-key lightgbm_BTCUSDT_1d --version <v> --reason "..."   # research scope; refused unless the evidence re-verifies
uv run aiq ml activate ... --scope production --token-file token.json                    # owner-signed only
uv run aiq ml rollback --model-key lightgbm_BTCUSDT_1d --reason "..."
uv run aiq ml drift --model-key lightgbm_BTCUSDT_1d [--auto-rollback]
```

## Known limitations
- 1h is not in study v1 (about 4x the compute for the same calendar span); planned as study v2.
- Features are OHLCV-only; no order book, funding or on-chain data (not available in the current data layer).
- ML models are not yet wired into the strategy registry lifecycle / paper enrolment; an eligible model would first
  need the Critic path (none is eligible so far, see the report).

## Runs on record
- `docs/evidence/ml/ml_study_20261212T220911Z.json`: first run (HMM still initialised by k-means, which turned out
  not to be reproducible under load; superseded). Its 20 validation looks stay in the ledger and are counted.
- `docs/evidence/ml/ml_study_20261212T222441Z.json`: run with the final code; source of `ML_BASELINE_REPORT.md`.
  Tree and logistic results are identical to the first run; HMM figures changed slightly.
