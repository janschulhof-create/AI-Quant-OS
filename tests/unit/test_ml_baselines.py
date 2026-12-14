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


GOOD_INPUTS = {"lookahead_passed": True, "sharpe": 2.0, "profit_factor": 2.0, "net_return": 0.5,
               "net_return_2x_costs": 0.3, "dsr": 0.99, "bh_sharpe": 0.5, "sma_sharpe": 0.5,
               "exposure_matched_sharpe": 0.4, "simpler": {}}


def _mreg(tmp_path, **kw):
    from aiq.registry.db import make_session_factory
    from tests.conftest import REPO
    sf = make_session_factory(f"sqlite:///{tmp_path / 'ml.db'}")
    return ModelRegistry(tmp_path / "models", sf, REPO / "config", **kw), sf


def _evaluate(reg, sf, key, version, inputs=None, dataset="ds1", kinds=("oos_validation", "ml_promotion_decision")):
    """SYNTHETIC evaluation backed by real ledger records (as the ML study writes them)."""
    from sqlalchemy import select

    from aiq.registry.db import ExperimentRow, Registry
    r = Registry(sf)
    hs = [r.record_experiment(f"ml:{key}", version, dataset, "validation", k, {"t": k}) for k in kinds]
    with sf() as s:
        seqs = list(s.scalars(select(ExperimentRow.seq).where(ExperimentRow.record_hash.in_(hs))))
    return reg.record_evaluation(key, version, {"dataset_id": dataset,
                                                "promotion_inputs": inputs or GOOD_INPUTS}, ledger_seqs=seqs)


MAN = {"dataset_id": "ds1", "feature_version": 1, "ml_config_version": 2}


def test_registry_activation_is_bound_to_recomputed_current_evidence(tmp_path):
    _, X, y, _ = _xy()
    reg, sf = _mreg(tmp_path)
    m1 = make_model("logistic", {"alpha": 1.0}).fit(X, y)
    v = reg.register("lr_X_1d", m1, {**MAN, "tag": 0})
    assert reg.register("lr_X_1d", m1, {**MAN, "tag": 0}) == v           # id = model + training spec only
    with pytest.raises(PromotionRefused, match="no evaluation"):
        reg.activate("lr_X_1d", v, "critic", "try")
    _evaluate(reg, sf, "lr_X_1d", v, {**GOOD_INPUTS, "sharpe": 0.5})      # fails min_oos_sharpe
    with pytest.raises(PromotionRefused, match="CURRENT promotion gates"):
        reg.activate("lr_X_1d", v, "critic", "try")
    _evaluate(reg, sf, "lr_X_1d", v)                                     # the LATEST evaluation governs
    ev = reg.activate("lr_X_1d", v, "critic", "passed")
    for k in ("artifact_sha256", "dataset_id", "feature_version", "protocol_version", "thresholds_sha256",
              "evaluation_id", "ledger_seqs", "gates_version"):
        assert ev[k] not in (None, "", []), k
    assert reg.active("lr_X_1d") == v
    np.testing.assert_allclose(reg.load("lr_X_1d", v).predict_proba(X)[:, 1], m1.predict_proba(X)[:, 1])


def test_editable_eligible_flag_is_never_trusted(tmp_path):
    _, X, y, _ = _xy()
    reg, sf = _mreg(tmp_path)
    v = reg.register("k", make_model("logistic", {"alpha": 1.0}).fit(X, y), MAN)
    from aiq.registry.db import Registry
    h = Registry(sf).record_experiment("ml:k", v, "ds1", "validation", "ml_promotion_decision", {})
    from sqlalchemy import select

    from aiq.registry.db import ExperimentRow
    with sf() as s:
        seq = s.scalar(select(ExperimentRow.seq).where(ExperimentRow.record_hash == h))
    reg.record_evaluation("k", v, {"dataset_id": "ds1", "promotion": {"eligible": True}}, ledger_seqs=[seq])
    with pytest.raises(PromotionRefused, match="inputs"):
        reg.activate("k", v, "critic", "flag only")
    # a manifest.json edited on disk changes nothing: the database record is authoritative
    d = tmp_path / "models" / "k" / v / "manifest.json"
    d.write_text(json.dumps({"artifact_sha256": "0" * 64, "eligible": True}))
    assert reg.manifest("k", v)["artifact_sha256"] != "0" * 64


@pytest.mark.parametrize("mutate,err", [
    ("artifact", IntegrityError), ("stale", PromotionRefused), ("no_ledger", PromotionRefused),
    ("other_dataset", PromotionRefused), ("feature_version", PromotionRefused),
    ("ml_config_version", PromotionRefused), ("ledger_tamper", IntegrityError), ("symlink", IntegrityError)])
def test_activation_fails_closed_on_missing_invalid_stale_or_inconsistent_evidence(tmp_path, mutate, err):
    from sqlalchemy import text
    _, X, y, _ = _xy()
    reg, sf = _mreg(tmp_path, max_evaluation_age_days=0 if mutate == "stale" else None)
    man = dict(MAN)
    if mutate == "feature_version":
        man["feature_version"] = 99
    if mutate == "ml_config_version":
        man["ml_config_version"] = 1
    v = reg.register("k", make_model("logistic", {"alpha": 1.0}).fit(X, y), man)
    if mutate == "no_ledger":
        reg.record_evaluation("k", v, {"dataset_id": "ds1", "promotion_inputs": GOOD_INPUTS}, ledger_seqs=[])
    else:
        _evaluate(reg, sf, "k", v, dataset="other" if mutate == "other_dataset" else "ds1")
    p = tmp_path / "models" / "k" / v / "model.joblib"
    if mutate == "artifact":
        p.write_bytes(b"cos\nsystem\n(S'echo pwned'\ntR.")             # a malicious pickle never gets loaded
    if mutate == "ledger_tamper":
        with sf.begin() as s:
            s.execute(text("UPDATE experiments SET payload='{}' WHERE seq=1"))
    if mutate == "symlink":
        real = tmp_path / "elsewhere.joblib"
        real.write_bytes(p.read_bytes())
        p.unlink()
        p.symlink_to(real)
    with pytest.raises(err):
        reg.activate("k", v, "critic", "x")
    assert reg.active("k") is None


def test_production_activation_requires_a_signed_owner_token(tmp_path, owner):
    _, X, y, _ = _xy()
    reg, sf = _mreg(tmp_path)
    reg.verifier = owner.verifier(sf)
    v = reg.register("k", make_model("logistic", {"alpha": 1.0}).fit(X, y), MAN)
    _evaluate(reg, sf, "k", v)
    art = reg.manifest("k", v)["artifact_sha256"]
    with pytest.raises(PromotionRefused, match="prospective"):     # mandatory prospective validation first
        reg.activate("k", v, "critic", "x", scope="production")
    from tests.prospective_support import record_prospective_pass
    record_prospective_pass(sf, "ml:k", kind="ml", model_artifacts={"artifact_sha256": "0" * 64})
    with pytest.raises(PromotionRefused, match="exact model artifact"):   # a PASS of ANOTHER artifact
        reg.activate("k", v, "critic", "x", scope="production")
    record_prospective_pass(sf, "ml:k", kind="ml", model_artifacts={"artifact_sha256": art}, version=2)
    with pytest.raises(PromotionRefused, match="owner"):
        reg.activate("k", v, "critic", "x", scope="production")
    tok = owner.token("ml.activate_production", {"model_key": "k", "version": v, "artifact_sha256": art})
    reg.activate("k", v, "owner", "approved", scope="production", owner_token=tok)
    assert reg.active("k") == v


def test_rollback_revalidates_targets_and_suspends_without_an_eligible_one(tmp_path):
    _, X, y, _ = _xy()
    reg, sf = _mreg(tmp_path)
    vs = []
    for i, a in enumerate((1.0, 10.0, 100.0)):
        v = reg.register("k", make_model("logistic", {"alpha": a}).fit(X, y), {**MAN, "tag": i})
        _evaluate(reg, sf, "k", v)
        reg.activate("k", v, "critic", f"v{i}")
        vs.append(v)
    assert reg.active("k") == vs[2]
    _evaluate(reg, sf, "k", vs[1], {**GOOD_INPUTS, "dsr": 0.1})           # v1 now REJECTED by its latest evaluation
    assert reg.rollback("k", "guardian", "drift") == vs[0]                # skips the rejected v1
    assert reg.active("k") == vs[0]
    last = reg.events("k")[-1]
    assert last["event"] == "rollback" and vs[1] in last["evidence"]["skip_reasons"]
    (tmp_path / "models" / "k" / vs[0] / "model.joblib").write_bytes(b"corrupt")
    v3 = reg.register("k", make_model("logistic", {"alpha": 3.0}).fit(X, y), {**MAN, "tag": 9})
    _evaluate(reg, sf, "k", v3)
    reg.activate("k", v3, "critic", "new")
    assert reg.rollback("k", "guardian", "again") is None                 # only target is corrupted -> suspend
    assert reg.active("k") is None and reg.events("k")[-1]["event"] == "suspend"


def test_event_chain_recomputes_content_and_tampering_fails_closed(tmp_path):
    from sqlalchemy import text
    _, X, y, _ = _xy()
    reg, sf = _mreg(tmp_path)
    v = reg.register("k", make_model("logistic", {"alpha": 1.0}).fit(X, y), MAN)
    _evaluate(reg, sf, "k", v)
    reg.activate("k", v, "critic", "x")
    assert reg.verify("k") == (True, 3)
    with sf.begin() as s:
        s.execute(text("UPDATE ml_events SET actor='owner' WHERE event='activate'"))
    assert reg.verify("k")[0] is False
    assert reg.active("k") is None                                       # broken chain -> no ML signal


def test_concurrent_registry_writes_keep_one_valid_chain(tmp_path):
    import threading

    from aiq.registry.db import make_session_factory
    from tests.conftest import REPO
    _, X, y, _ = _xy()
    sf = make_session_factory(f"sqlite:///{tmp_path / 'c.db'}?timeout=30")
    reg = ModelRegistry(tmp_path / "models", sf, REPO / "config")
    models = [make_model("logistic", {"alpha": a}).fit(X, y) for a in (1.0, 2.0, 3.0, 4.0)]
    errs = []

    def work(i):
        try:
            v = reg.register("k", models[i], {**MAN, "tag": i})
            _evaluate(reg, sf, "k", v)
            reg.activate("k", v, "critic", "c")
        except Exception as exc:  # noqa: BLE001
            errs.append(exc)
    ts = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and reg.verify("k")[0] and len(reg.versions("k")) == 4


def test_artifacts_are_written_atomically_with_restrictive_permissions(tmp_path):
    import os
    _, X, y, _ = _xy()
    reg, _ = _mreg(tmp_path)
    v = reg.register("k", make_model("logistic", {"alpha": 1.0}).fit(X, y), MAN)
    p = tmp_path / "models" / "k" / v / "model.joblib"
    assert oct(os.stat(p).st_mode & 0o777) == "0o600"
    assert not [f for f in p.parent.iterdir() if f.name.startswith(".tmp-")]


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
    from aiq.machine_learning.registry import open_registry
    st = Settings(data_dir=tmp_path, database_url=f"sqlite:///{tmp_path / 'ml.db'}")
    reg = open_registry(st)
    model = make_model("logistic", {"alpha": 1.0}).fit(X, y)
    v = reg.register("logistic_SYNUSDT_1d", model, {**MAN, "symbol": "SYNUSDT", "timeframe": "1d",
                                                     "features": FEATURES, "drift_reference": reference_profile(X)})
    _evaluate(reg, reg.sf, "logistic_SYNUSDT_1d", v)
    reg.activate("logistic_SYNUSDT_1d", v, "critic", "test")
    out = drift_check_all(st, auto_rollback=True)["logistic_SYNUSDT_1d"]
    assert out["status"] == "drift" and out["rolled_back_to"] is None
    assert reg.active("logistic_SYNUSDT_1d") is None
    assert drift_check_all(st) == {}      # nothing active any more -> nothing to check
