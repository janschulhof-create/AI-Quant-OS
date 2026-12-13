"""Dashboard auth on PostgreSQL: concurrency of the lockout, the audit hash chain and owner-token consumption
(real database row locks and triggers; skipped without AIQ_TEST_DATABASE_URL)."""
from __future__ import annotations

import shutil
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, text

from aiq.config import REPO_ROOT, Settings

PW = "correct-horse-battery"


@pytest.fixture
def pg_app(pg_url, tmp_path, owner, monkeypatch):
    monkeypatch.setenv("AIQ_API_ALLOWED_HOSTS", "testserver")
    monkeypatch.setenv("AIQ_API_COOKIE_SECURE", "0")
    name = f"aiq_api_{uuid.uuid4().hex[:10]}"
    admin = create_engine(pg_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    url = pg_url.rsplit("/", 1)[0] + "/" + name
    cfg = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", cfg)
    owner.install(cfg)
    from aiq.api.app import create_app
    from aiq.registry.db import make_session_factory
    sf = make_session_factory(url, pool_size=12, max_overflow=4)
    app = create_app(Settings(database_url=url, config_dir=cfg, data_dir=tmp_path / "d"), sf, static_dir=None)
    for u, r in (("vera", "viewer"), ("otto", "operator"), ("ada", "admin")):
        app.state.auth.add_user(u, r, PW)
    yield app, sf
    sf.kw["bind"].dispose()
    with admin.connect() as c:
        c.execute(text(f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='{name}' "
                       "AND pid <> pg_backend_pid()"))
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    admin.dispose()


def test_concurrent_logins_respect_lockout_and_keep_one_audit_chain(pg_app):
    app, sf = pg_app
    auth = app.state.auth

    def attempt(i):
        try:
            auth.login("vera", "wrong-password-!!", client=f"c{i}")
        except Exception:  # noqa: BLE001
            pass
    with ThreadPoolExecutor(10) as ex:
        list(ex.map(attempt, range(30)))
    failed = [e for e in auth.audit_log(200) if e["username"] == "vera" and e["outcome"] == "failed"]
    assert len(failed) == 5
    assert auth.verify_audit()[0]                     # no forks: unique prev_hash + lock under concurrency
    with sf.begin() as s, pytest.raises(Exception, match="append-only"):
        s.execute(text("UPDATE api_audit SET outcome='ok'"))        # database trigger, not only the ORM


def test_owner_token_is_consumed_exactly_once_under_concurrency(pg_app, owner):
    from fastapi.testclient import TestClient
    app, _ = pg_app
    c = TestClient(app)
    tok = lambda u: {"Authorization": "Bearer " + c.post(  # noqa: E731
        "/api/auth/login", json={"username": u, "password": PW, "bearer": True}).json()["token"]}
    ho, ha = tok("otto"), tok("ada")
    assert c.post("/api/risk/kill-switch/engage", json={"mode": "CANCEL_AND_HALT", "reason": "test"},
                  headers=ho).status_code == 200
    release = owner.token("kill_switch.release", {"scope": "paper:paper-default"})

    def go(_):
        return c.post("/api/risk/kill-switch/release", json={"reason": "race", "owner_token": release},
                      headers=ha).status_code
    with ThreadPoolExecutor(6) as ex:
        codes = list(ex.map(go, range(6)))
    assert codes.count(200) == 1 and all(x in (200, 403) for x in codes), codes
