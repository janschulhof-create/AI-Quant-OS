"""Combined integration acceptance (owner review 2026-12-13, §7). SYNTHETIC market data, SIMULATED venue: these are
software acceptance tests, not trading results. Real-data, real-API and Docker checks are recorded in
docs/evidence/INTEGRATED_SYSTEM_ACCEPTANCE.md."""
from __future__ import annotations

import ast
import os
import threading
import uuid
from pathlib import Path

import pytest
import yaml
from sqlalchemy import create_engine, text

from tests.conftest import REPO

PG = os.environ.get("AIQ_TEST_DATABASE_URL")


@pytest.fixture()
def pg_db():
    if not PG:
        pytest.skip("AIQ_TEST_DATABASE_URL not set")
    name = f"aiq_acc_{uuid.uuid4().hex[:10]}"
    admin = create_engine(PG, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    yield PG.rsplit("/", 1)[0] + "/" + name
    with admin.connect() as c:
        c.execute(text(f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='{name}' "
                       "AND pid <> pg_backend_pid()"))
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    admin.dispose()


@pytest.mark.postgres
def test_research_loop_and_paper_execution_run_concurrently_on_one_database(pg_db, tmp_path, monkeypatch):
    """The deterministic research loop and the paper engine share one PostgreSQL database at the same time: no
    deadlock, no error, the ledger verifies, the paper book reconciles and holdout stays untouched."""
    from aiq.agents.runtime import build_runtime
    from aiq.config import Settings
    from aiq.execution.paper_runtime import build_paper
    from aiq.market_data.live_feed import FrameFeed
    from aiq.registry.db import Registry, make_session_factory
    from tests.integration.test_research_loop import Clock as LoopClock
    from tests.integration.test_research_loop import _drain, _write_dataset
    from tests.paper_support import PARAMS, SPEC, Clock, bar_close, hourly, make_paper_strategy

    cfg = tmp_path / "config"
    import shutil
    shutil.copytree(REPO / "config", cfg)
    loop = yaml.safe_load((cfg / "research_loop.yaml").read_text())
    loop.update(cycle_interval_seconds=60, candidates_per_cycle=3, finalize_poll_seconds=1, timeframes=["1d"])
    loop["historical_search"] = {"paused": False}    # the shipped switch pauses the search (test_study_v2.py)
    loop["ai_engine"]["enabled"] = False
    (cfg / "research_loop.yaml").write_text(yaml.safe_dump(loop))
    data = tmp_path / "data"
    _write_dataset(data, "BTCUSDT", "1d", seed=11)
    _write_dataset(data, "ETHUSDT", "1d", seed=12)
    for k, v in {"CONFIG_DIR": cfg, "DATA_DIR": data, "REPORTS_DIR": tmp_path / "reports", "DATABASE_URL": pg_db}.items():
        monkeypatch.setenv(f"AIQ_{k}", str(v))
    monkeypatch.setenv("AIQ_LLM_ENABLED", "false")

    def offline(q, k):
        raise ConnectionError("network blocked (test)")
    lclock = LoopClock()
    rt = build_runtime(Settings(), fetcher=offline, worker_id="acc-research", lease_seconds=60)
    rt["store"].clock = lclock
    rt["loop"].clock = lclock

    sf = make_session_factory(pg_db)
    reg = Registry(sf)
    df = hourly(n=260)
    pclock = Clock()
    s = Settings(database_url=pg_db, data_dir=data, config_dir=REPO / "config")
    p = build_paper(s, sf, reg, feed=FrameFeed({("BTCUSDT", "1h"): df}), sleeper=pclock.sleep, venue_clock=pclock)
    sid = make_paper_strategy(reg, "gen:acceptance-paper")
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 59))
    reports: list[dict] = []

    errors: list[BaseException] = []

    def research():
        try:
            rt["store"].enqueue("research_cycle", {}, "acc-cycle-1")
            _drain(rt, lclock)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def paper():
        try:
            for i in range(60, 200):
                reports.append(p["engine"].step(bar_close(df, i)))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
    ts = [threading.Thread(target=research), threading.Thread(target=paper)]
    [t.start() for t in ts]
    [t.join(timeout=900) for t in ts]
    assert not any(t.is_alive() for t in ts), "deadlock or hang"
    assert not errors, errors
    ok, n = reg.verify_ledger()
    assert ok and n > 0
    with sf() as ses:
        assert ses.execute(text("SELECT count(*) FROM holdout_access_ledger")).scalar() == 0
        assert ses.execute(text("SELECT count(*) FROM research_cycles")).scalar() >= 1
    assert all(r["reconciliation"]["ok"] for r in reports)
    assert p["tracker"].fills(), "the synthetic trend strategy should trade while research runs"
    sf.kw["bind"].dispose()


def test_live_execution_is_impossible():
    """Every layer that could reach real money is closed in the repository defaults."""
    from aiq.config import Settings
    auto = yaml.safe_load((REPO / "config" / "autonomy.yaml").read_text())
    assert auto["full_autonomy_mode"] == "disabled" and auto["live_venue_available"] is False
    assert auto["mandate"]["max_capital_usd"] == 0
    # a registered owner PUBLIC key enables signed owner decisions only; no venue exists and the mandate is 0 USD
    assert "PRIVATE KEY" not in (REPO / "config" / "owner_keys.yaml").read_text()
    with pytest.raises(ValueError):
        Settings(_env_file=None, environment="live")
    with pytest.raises(ValueError):
        Settings(_env_file=None, live_trading_enabled=True)
    # no code path talks to a real order endpoint and no exchange credential is read anywhere
    forbidden = ("/api/v3/order", "/sapi/", "/fapi/", "ccxt", "BINANCE_API_KEY", "BINANCE_SECRET")
    for f in (REPO / "src").rglob("*.py"):
        src = f.read_text()
        assert not any(x in src for x in forbidden), f
    # the only ExchangeAdapter implementation is the simulated paper venue
    impls = []
    for f in (REPO / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.ClassDef) and any(getattr(b, "id", getattr(b, "attr", "")) == "ExchangeAdapter"
                                                      for b in node.bases):
                impls.append(node.name)
    assert impls in ([], ["PaperVenue"]), impls


def test_runtime_container_cannot_edit_configuration():
    """Docker: code and config are owned by root; the service runs as an unprivileged user."""
    df = Path(REPO / "Dockerfile").read_text()
    assert "USER aiq" in df and "chown aiq data reports" in df and "chown aiq config" not in df
