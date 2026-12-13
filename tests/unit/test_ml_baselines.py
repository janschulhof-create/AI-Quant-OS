"""§9 ML building blocks on SYNTHETIC data (software tests only, never research results)."""
import json

import numpy as np
import pandas as pd
import pytest

from aiq.machine_learning.cv import purged_kfold, purged_walk_forward
from aiq.machine_learning.drift import drift_report, reference_profile
from aiq.machine_learning.evaluation import calibration_table, classification_metrics
from aiq.machine_learning.features import FEATURES, build_features
from aiq.machine_learning.hmm import HMM_FEATURES, CausalGaussianHMM
from aiq.machine_learning.labels import forward_return_labels
from aiq.machine_learning.models import FAMILIES, importances, make_model, sample_configs
from aiq.machine_learning.pipeline import _dataset
from aiq.machine_learning.registry import IntegrityError, ModelRegistry, PromotionRefused
from aiq.machine_learning.strategy import MLSignalStrategy
from aiq.validation.lookahead import check_lookahead
from tests.conftest import synthetic_ohlcv


def _ohlcv(n=600, seed=1):
    """SYNTHETIC OHLCV with varying volume (the conftest generator has constant volume)."""
    df = synthetic_ohlcv(n=n, seed=seed)
    df["quote_volume"] = 1e9 * np.exp(np.random.default_rng(seed + 100).normal(0, 0.3, n))
    return df


def _xy(n=900, seed=3, h=3):
    df = _ohlcv(n=n, seed=seed)
    X, y, t1 = _dataset(df, h, 0.003, df.index[-1])
    return df, X, y, t1


def test_features_are_causal_prefix_invariant():
    df = synthetic_ohlcv(n=500)
    full = build_features(df)
    for cut in (260, 333, 499):
        part = build_features(df.iloc[:cut])
        pd.testing.assert_frame_equal(part, full.iloc[:cut])
    assert list(full.columns) == FEATURES


def test_labels_follow_next_open_execution_and_t1():
    df = synthetic_ohlcv(n=50)
    lab = forward_return_labels(df, horizon=3, threshold=0.0)
    t = 10
    expected = df["open"].iloc[t + 4] / df["open"].iloc[t + 1] - 1
    assert lab.fwd_return.iloc[t] == pytest.approx(expected)
    assert lab.t1.iloc[t] == df.index[t + 4]
    assert lab.y.iloc[-4:].isna().all()          # no label without its full future window


def test_dataset_drops_labels_crossing_the_split_boundary():
    df = _ohlcv(n=400)
    end = df.index[300]
    X, y, t1 = _dataset(df, 5, 0.003, end)
    assert (t1 <= end).all() and X.index.max() <= df.index[300 - 6]


def test_purged_kfold_never_trains_on_overlapping_labels():
    _, X, y, t1 = _xy()
    for emb in (0, 5):
        for tr, te in purged_kfold(t1, 5, emb):
            ts, te_end = t1.index[te[0]], t1.iloc[te].max()
            t0_tr, t1_tr = t1.index[tr], t1.iloc[tr]
            assert not ((t0_tr <= te_end) & (t1_tr >= ts)).any()
            assert not set(tr) & set(te)
            if emb:
                after = t0_tr[t0_tr > te_end]
                if len(after) and te[-1] + emb < len(t1) - 1:
                    assert after.min() > t1.index[te[-1] + emb]


def test_purged_walk_forward_trains_only_on_the_past():
    _, X, y, t1 = _xy()
    folds = list(purged_walk_forward(t1, 5, 0.4))
    assert len(folds) == 5
    for tr, te in folds:
        assert (t1.iloc[tr] < t1.index[te[0]]).all()
        assert tr.max() < te.min()


def test_preprocessing_is_fitted_on_training_rows_only():
    _, X, y, _ = _xy()
    m = make_model("logistic", {"alpha": 1.0}).fit(X.iloc[:300], y.iloc[:300])
    np.testing.assert_allclose(m.named_steps["scale"].mean_, X.iloc[:300].mean().to_numpy())


@pytest.mark.parametrize("family", FAMILIES)
def test_every_family_trains_deterministically(family):
    _, X, y, _ = _xy()
    cfg = {"n_estimators": 30} if family != "logistic" else {"alpha": 1.0}
    p1 = make_model(family, cfg, seed=7).fit(X, y).predict_proba(X)[:, 1]
    p2 = make_model(family, cfg, seed=7).fit(X, y).predict_proba(X)[:, 1]
    np.testing.assert_array_equal(p1, p2)
    imp = importances(make_model(family, cfg, seed=7).fit(X, y), FEATURES)
    assert set(imp) == set(FEATURES) and sum(imp.values()) == pytest.approx(1.0)


def test_search_budget_is_a_hard_cap_and_seeded():
    space = {"a": [1, 2, 3], "b": [1, 2, 3], "c": [1, 2]}
    assert len(sample_configs(space, 100, 1)) == 18
    s1, s2 = sample_configs(space, 5, 1), sample_configs(space, 5, 1)
    assert len(s1) == 5 and s1 == s2


def test_ml_strategy_passes_lookahead_and_fails_closed_unbound():
    df, X, y, _ = _xy()
    model = make_model("lightgbm", {"n_estimators": 30}).fit(X, y)
    s = MLSignalStrategy(model_version="t", family="lightgbm", entry=0.5, exit=0.45)
    with pytest.raises(RuntimeError):
        s.target_exposure(df)
    s.bind(model, FEATURES)
    expo = s.target_exposure(df)
    assert expo.between(0, 1).all() and expo.sum() > 0
    assert check_lookahead(s, df)["passed"]


def test_hmm_uses_filtered_not_smoothed_probabilities():
    df = _ohlcv(n=600)
    X = build_features(df)[HMM_FEATURES].dropna()
    hmm = CausalGaussianHMM(2, seed=7).fit(X.iloc[:400])
    full = hmm.filtered_proba(X)
    part = hmm.filtered_proba(X.iloc[:450])
    pd.testing.assert_frame_equal(part, full.iloc[:450])      # causal: the future does not change the past
    np.testing.assert_allclose(full.sum(axis=1), 1.0)
    s = MLSignalStrategy(model_version="h", family="hmm", entry=0.6, exit=0.4).bind(hmm, HMM_FEATURES)
    assert check_lookahead(s, df)["passed"]


def test_classification_and_calibration_metrics():
    rng = np.random.default_rng(0)
    p = rng.uniform(0, 1, 20000)
    y = (rng.uniform(0, 1, 20000) < p).astype(int)            # perfectly calibrated by construction
    cal = calibration_table(y, p)
    assert cal["ece"] < 0.02
    m = classification_metrics(y, p)
    assert m["auc"] > 0.7 and m["brier"] < m["brier_base_rate"]


def test_drift_detects_a_shifted_distribution():
    rng = np.random.default_rng(1)
    ref = pd.DataFrame({"a": rng.normal(0, 1, 5000), "b": rng.normal(0, 1, 5000)})
    prof = reference_profile(ref)
    same = drift_report(prof, pd.DataFrame({"a": rng.normal(0, 1, 2000), "b": rng.normal(0, 1, 2000)}))
    shifted = drift_report(prof, pd.DataFrame({"a": rng.normal(1.5, 1, 2000), "b": rng.normal(0, 1, 2000)}))
    assert same["status"] == "ok"
    assert shifted["status"] == "drift" and shifted["drifted"] == ["a"]
    json.dumps(prof)                                          # storable in the model manifest


def test_model_registry_versioning_promotion_gate_rollback_and_integrity(tmp_path):
    _, X, y, _ = _xy()
    reg = ModelRegistry(tmp_path)
    m1 = make_model("logistic", {"alpha": 1.0}).fit(X, y)
    m2 = make_model("logistic", {"alpha": 10.0}).fit(X, y)
    bad = {"promotion": {"eligible": False, "reasons": ["min_oos_sharpe"]}}
    v_bad = reg.register("lr_X_1d", m1, {"tag": 0}, bad)
    assert reg.register("lr_X_1d", m1, {"tag": 0}) == v_bad          # id = model + training spec only
    with pytest.raises(PromotionRefused):
        reg.activate("lr_X_1d", v_bad, "owner", "try")
    reg.record_evaluation("lr_X_1d", v_bad, {"promotion": {"eligible": True}})
    reg.activate("lr_X_1d", v_bad, "owner", "re-evaluated")           # the LATEST evaluation governs
    reg.record_evaluation("lr_X_1d", v_bad, bad)
    reg.rollback("lr_X_1d", "owner", "undo")
    with pytest.raises(PromotionRefused):
        reg.activate("lr_X_1d", v_bad, "owner", "stale")
    ok = {"promotion": {"eligible": True}}
    v1 = reg.register("lr_X_1d", m1, {"tag": 1}, ok)
    v2 = reg.register("lr_X_1d", m2, {"tag": 2}, ok)
    reg.activate("lr_X_1d", v1, "critic", "first")
    reg.activate("lr_X_1d", v2, "critic", "challenger won")
    assert reg.active("lr_X_1d") == v2
    assert reg.rollback("lr_X_1d", "guardian", "drift alert") == v1
    assert reg.active("lr_X_1d") == v1
    assert reg.rollback("lr_X_1d", "guardian", "again") is None and reg.active("lr_X_1d") is None   # fail closed
    np.testing.assert_allclose(reg.load("lr_X_1d", v1).predict_proba(X)[:, 1], m1.predict_proba(X)[:, 1])
    assert reg.verify("lr_X_1d") == (True, len(reg.events("lr_X_1d")))
    # tampering with the artifact or the event log is detected
    (tmp_path / "lr_X_1d" / v2 / "model.joblib").write_bytes(b"not a model")
    with pytest.raises(IntegrityError):
        reg.load("lr_X_1d", v2)
    p = tmp_path / "lr_X_1d" / "events.jsonl"
    lines = p.read_text().splitlines()
    ev = json.loads(lines[3])
    ev["actor"] = "someone else"
    lines[3] = json.dumps(ev)
    p.write_text("\n".join(lines) + "\n")
    assert reg.verify("lr_X_1d")[0] is False


def test_scheduled_drift_check_rolls_back_an_active_model_on_alert(tmp_path):
    """Operational drift monitoring reads only bars AFTER activation; a PSI alert rolls the model back."""
    from aiq.config import Settings
    from aiq.machine_learning.cli_ml import drift_check_all
    from aiq.market_data.store import dataset_hash, processed_path

    # SYNTHETIC: calm regime, then (after "now", i.e. after activation) a 6x volatility regime
    n_old, n_new = 900, 400
    df = _ohlcv(n=n_old + n_new, seed=5)
    start = pd.Timestamp.now(tz="UTC").normalize() - pd.Timedelta(days=n_old)
    df.index = pd.date_range(start, periods=len(df), freq="1D", tz="UTC", name="ts")
    r = np.log(df["close"]).diff().fillna(0.0).to_numpy().copy()
    r[n_old:] *= 6
    close = 100 * np.exp(np.cumsum(r))
    df["close"] = close
    df["open"] = np.r_[100.0, close[:-1]]
    df["high"], df["low"] = np.maximum(df["open"], close) * 1.005, np.minimum(df["open"], close) * 0.995
    path = processed_path(tmp_path, "SYNUSDT", "1d")
    path.parent.mkdir(parents=True)
    df.to_parquet(path)
    path.with_suffix(".manifest.json").write_text(json.dumps({"dataset_id": dataset_hash(df)}))

    X, y, _ = _dataset(df.iloc[:n_old], 3, 0.003, df.index[n_old - 1])
    reg = ModelRegistry(tmp_path / "models")
    model = make_model("logistic", {"alpha": 1.0}).fit(X, y)
    v = reg.register("logistic_SYNUSDT_1d", model, {"symbol": "SYNUSDT", "timeframe": "1d", "features": FEATURES,
                                                     "drift_reference": reference_profile(X)},
                     {"promotion": {"eligible": True}})
    reg.activate("logistic_SYNUSDT_1d", v, "owner", "test")
    out = drift_check_all(Settings(data_dir=tmp_path), auto_rollback=True)["logistic_SYNUSDT_1d"]
    assert out["status"] == "drift" and out["rolled_back_to"] is None
    assert reg.active("logistic_SYNUSDT_1d") is None
    assert drift_check_all(Settings(data_dir=tmp_path)) == {}      # nothing active any more -> nothing to check
