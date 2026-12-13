"""Container health checks (`aiq health`, dashboard /healthz)."""
import os
import time

from aiq.monitoring.health import check_health


def test_health_reports_database_and_heartbeat(tmp_path):
    url = f"sqlite:///{tmp_path / 'h.db'}"
    assert check_health(url)["healthy"]
    hb = tmp_path / "hb"
    assert not check_health(url, orchestrator=True, heartbeat_path=str(hb))["healthy"]      # no heartbeat yet
    hb.write_text("x")
    assert check_health(url, orchestrator=True, heartbeat_path=str(hb))["healthy"]
    old = time.time() - 600
    os.utime(hb, (old, old))
    assert not check_health(url, orchestrator=True, max_age=180, heartbeat_path=str(hb))["healthy"]   # stale
    bad = check_health("postgresql+psycopg://x:y@127.0.0.1:1/none")
    assert not bad["healthy"] and "y@" not in str(bad)                                       # no credentials echoed
