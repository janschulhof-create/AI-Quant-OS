"""End-to-end research workflow on REAL historical data (requires `aiq data-build`)."""
import json

import pytest

from aiq.market_data.store import processed_path
from aiq.orchestration.research_pipeline import run_research
from aiq.registry.db import Registry, make_session_factory
from tests.conftest import REPO

pytestmark = pytest.mark.realdata


@pytest.fixture(autouse=True)
def _need_data():
    if not processed_path(REPO / "data", "BTCUSDT", "1d").exists():
        pytest.skip("real data not built")


def _run(tmp_path, name):
    url = f"sqlite:///{tmp_path / name}"
    out = run_research(REPO / "data", REPO / "config", url, tmp_path / "reports",
                       symbols=["BTCUSDT"], timeframes=["1d"], workers=1)
    return out, Registry(make_session_factory(url))


def test_end_to_end_research_is_reproducible_and_audited(tmp_path):
    a, reg = _run(tmp_path, "a.db")
    b, _ = _run(tmp_path, "b.db")
    strip = lambda o: json.dumps(o["results"], sort_keys=True, default=str)
    assert strip(a) == strip(b), "research results must be reproducible"
    assert a["ledger_verified"] and a["ledger_records"] > 0
    assert a["holdout_accessed"] is False
    assert a["system_output"] in ("NO TRADE", "PAPER_CANDIDATES")
    for row in a["results"]:
        assert row["verdict"] in ("REJECTED", "NEEDS_REVIEW", "APPROVED_FOR_PAPER")
        assert row["lookahead_passed"] is True
        state = reg.get(row["strategy_id"]).state
        assert state in {"REJECTED": ("REJECTED",), "NEEDS_REVIEW": ("BACKTESTED",),
                         "APPROVED_FOR_PAPER": ("VALIDATED",)}[row["verdict"]]
    # re-running against the same registry must not re-test already-decided hypotheses
    again = run_research(REPO / "data", REPO / "config", f"sqlite:///{tmp_path / 'a.db'}", tmp_path / "r2",
                         symbols=["BTCUSDT"], timeframes=["1d"], workers=1)
    assert all(r["verdict"] == "SKIPPED" for r in again["results"])
