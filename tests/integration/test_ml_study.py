"""§9 ML baseline study end-to-end on REAL historical data (requires `aiq data-build`)."""
import json

import pytest

from aiq.machine_learning.pipeline import run_ml_study
from aiq.machine_learning.registry import ModelRegistry, PromotionRefused
from aiq.market_data.store import processed_path
from aiq.registry.db import ExperimentRow, Registry, make_session_factory
from tests.conftest import REPO

pytestmark = pytest.mark.realdata


@pytest.fixture(autouse=True)
def _need_data():
    if not processed_path(REPO / "data", "BTCUSDT", "1d").exists():
        pytest.skip("real data not built")


def test_ml_study_is_ledgered_reproducible_and_never_auto_activates(tmp_path):
    url = f"sqlite:///{tmp_path / 'ml.db'}"
    kw = dict(symbols=["BTCUSDT"], timeframes=["1d"], workers=1)
    a = run_ml_study(REPO / "data", REPO / "config", url, tmp_path / "rep", tmp_path / "models", **kw)
    b = run_ml_study(REPO / "data", REPO / "config", None, tmp_path / "rep2", tmp_path / "models_b", **kw)
    assert [s["version"] for s in a["summary"]] == [s["version"] for s in b["summary"]]   # reproducible training
    assert {s["model"].split(":")[1] for s in a["summary"]} == {"logistic", "random_forest", "lightgbm", "xgboost",
                                                                "hmm"}
    assert a["holdout_accessed"] is False
    reg = Registry(make_session_factory(url))
    assert reg.verify_ledger()[0]
    assert reg.holdout_access_count("binance_spot_public_archive/BTCUSDT/1d") == 0
    with reg.sf() as s:
        kinds = [k for (k,) in s.query(ExperimentRow.kind)]
    assert kinds.count("oos_validation") == 5 and kinds.count("ml_promotion_decision") == 5
    assert kinds.count("ml_cv") == a["n_ml_configs"] - 2          # HMM BIC selection is one record for 2 configs
    mreg = ModelRegistry(tmp_path / "models")
    for s in a["summary"]:
        key = s["model"].split(":", 1)[1].replace(":", "_")
        assert mreg.active(key) is None                            # never auto-activated
        man = mreg.manifest(key, s["version"])
        assert man["train_window"] == "development"
        assert mreg.latest_evaluation(key, s["version"])["promotion"]["eligible"] == s["eligible"]
        if not s["eligible"]:
            with pytest.raises(PromotionRefused):
                mreg.activate(key, s["version"], "owner", "test")
    for r in a["results"]:
        for f in r["families"].values():
            assert f["lookahead"]["passed"]
            assert f["validation"]["end"] <= "2024-12-31 23:59:59+00:00"
    json.loads(open(a["report_path"]).read())
