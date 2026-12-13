"""Dashboard API: authentication, RBAC, audit chain, read models and owner-gated actions (SQLite, no network).

Seeded rows are SYNTHETIC test fixtures (software test only), not trading results."""
from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from aiq.api.app import create_app
from aiq.api.auth import LOCKOUT_FAILURES, ApiAuditRow, AuthError, AuthService
from aiq.config import REPO_ROOT, Settings
from aiq.registry.db import make_session_factory

PW = "correct-horse-battery"


@pytest.fixture
def env(tmp_path, owner):
    cfg = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", cfg)
    owner.install(cfg)
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'api.sqlite3'}", config_dir=cfg,
                        data_dir=tmp_path / "data", reports_dir=tmp_path / "reports")
    sf = make_session_factory(settings.database_url)
    app = create_app(settings, sf, static_dir=None)
    auth: AuthService = app.state.auth
    for u, r in (("vera", "viewer"), ("otto", "operator"), ("ada", "admin")):
        auth.add_user(u, r, PW)
    return {"app": app, "client": TestClient(app), "auth": auth, "sf": sf, "settings": settings, "owner": owner}


def _login(c, user, pw=PW):
    r = c.post("/api/auth/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _seed(sf):
    """Synthetic fixture rows for the read models (software test only)."""
    from aiq.agents.llm import UsageRow
    from aiq.execution.paper_venue import VenueCursorRow
    from aiq.orchestration.task_store import TaskRow
    from aiq.portfolio.tracker import ExecFillRow, PortfolioSnapshotRow
    now = datetime.now(UTC)
    with sf.begin() as s:
        s.add(VenueCursorRow(account="paper-default", symbol="BTCUSDT", last_bar_ts=now - timedelta(hours=2),
                             last_close=110.0))
        s.add(ExecFillRow(fill_id="f1", account="paper-default", venue_seq=1, client_order_id="c1", strategy_id="s1",
                          symbol="BTCUSDT", side="buy", qty=1.0, price=100.0, fee=0.1, ts=now - timedelta(days=1)))
        for i, eq in enumerate((10_000.0, 10_005.0, 10_009.9)):
            s.add(PortfolioSnapshotRow(account="paper-default", ts=now - timedelta(days=3 - i), equity=eq, cash=eq,
                                       positions={}, prices={}, by_strategy={}))
        s.add(UsageRow(agent="critic", model="claude-opus-5-5", status="ok", input_tokens=100, output_tokens=50,
                       cost_usd=0.01, latency_ms=900, request_hash="h" * 64, request_id="msg_secret"))
        s.add(TaskRow(id="t-1", kind="ai_research_cycle", idempotency_key="t-1", status="FAILED", payload={},
                      error="boom"))


def test_login_resolve_logout_and_no_default_accounts(env):
    c = env["client"]
    assert c.get("/api/command-center").status_code == 401
    assert c.post("/api/auth/login", json={"username": "admin", "password": "admin"}).status_code == 401
    h = _login(c, "vera")
    me = c.get("/api/auth/me", headers=h).json()
    assert me["role"] == "viewer" and not me["permissions"]["engage_kill_switch"]
    assert c.post("/api/auth/logout", headers=h).status_code == 200
    assert c.get("/api/auth/me", headers=h).status_code == 401


def test_password_storage_and_policy(env):
    auth = env["auth"]
    from aiq.api.auth import ApiUserRow
    with env["sf"]() as s:
        stored = s.get(ApiUserRow, "vera").password_hash
    assert stored.startswith("scrypt$") and PW not in stored
    with pytest.raises(ValueError, match="at least"):
        auth.add_user("shorty", "viewer", "short")
    with pytest.raises(ValueError, match="role"):
        auth.add_user("bob", "owner", PW)
    with pytest.raises(ValueError, match="exists"):
        auth.add_user("vera", "viewer", PW)


def test_lockout_after_repeated_failures_even_with_correct_password(env):
    c = env["client"]
    for _ in range(LOCKOUT_FAILURES):
        assert c.post("/api/auth/login", json={"username": "vera", "password": "wrong-password!"}).status_code == 401
    r = c.post("/api/auth/login", json={"username": "vera", "password": PW})
    assert r.status_code == 401 and "too many" in r.json()["detail"]


def test_lockout_expires(env):
    auth = env["auth"]
    t = [datetime.now(UTC)]
    auth.clock = lambda: t[0]
    for _ in range(LOCKOUT_FAILURES):
        with pytest.raises(AuthError):
            auth.login("vera", "nope-nope-nope")
    with pytest.raises(AuthError, match="too many"):
        auth.login("vera", PW)
    t[0] += timedelta(minutes=16)
    assert auth.login("vera", PW)["role"] == "viewer"


def test_session_expiry_and_disable_revokes(env):
    auth = env["auth"]
    t = [datetime.now(UTC)]
    auth.clock = lambda: t[0]
    tok = auth.login("vera", PW)["token"]
    assert auth.resolve(tok)["username"] == "vera"
    t[0] += timedelta(hours=13)
    with pytest.raises(AuthError):
        auth.resolve(tok)
    t[0] = datetime.now(UTC)
    tok2 = auth.login("otto", PW)["token"]
    auth.set_active("otto", False, "test")
    with pytest.raises(AuthError):
        auth.resolve(tok2)
    with pytest.raises(AuthError):
        auth.login("otto", PW)


def test_rbac_matrix_and_denials_are_audited(env):
    c = env["client"]
    hv, ho, ha = _login(c, "vera"), _login(c, "otto"), _login(c, "ada")
    engage = {"mode": "HALT_NEW_ORDERS", "reason": "test halt"}
    assert c.post("/api/risk/kill-switch/engage", json=engage, headers=hv).status_code == 403
    assert c.get("/api/admin/users", headers=ho).status_code == 403
    assert c.get("/api/admin/users", headers=ha).status_code == 200
    r = c.post("/api/risk/kill-switch/engage", json=engage, headers=ho)
    assert r.status_code == 200 and r.json()["mode"] == "HALT_NEW_ORDERS"
    assert c.post("/api/risk/kill-switch/engage", json={"mode": "NORMAL", "reason": "sneaky"},
                  headers=ho).status_code == 400
    audit = c.get("/api/admin/audit", headers=ha).json()
    assert audit["intact"]
    denied = [e for e in audit["events"] if e["outcome"] == "denied"]
    assert {e["username"] for e in denied} >= {"vera", "otto"}
    assert any(e["action"] == "kill_switch.engage" and e["outcome"] == "ok" for e in audit["events"])


def test_kill_switch_release_needs_owner_signature_not_just_admin(env):
    c = env["client"]
    ho, ha = _login(c, "otto"), _login(c, "ada")
    c.post("/api/risk/kill-switch/engage", json={"mode": "CANCEL_AND_HALT", "reason": "test"}, headers=ho)
    assert c.post("/api/risk/kill-switch/release", json={"reason": "try", "owner_token": "x" * 40},
                  headers=ho).status_code == 403            # operator: RBAC denies
    bad = c.post("/api/risk/kill-switch/release", json={"reason": "try", "owner_token": "x" * 40}, headers=ha)
    assert bad.status_code == 403                            # admin without a valid owner signature
    assert c.get("/api/risk", headers=ha).json()["kill_switch"]["mode"] == "CANCEL_AND_HALT"
    tok = env["owner"].token("kill_switch.release", {"scope": "paper:paper-default"})
    ok = c.post("/api/risk/kill-switch/release", json={"reason": "owner release", "owner_token": tok}, headers=ha)
    assert ok.status_code == 200 and ok.json()["mode"] == "NORMAL"
    replay = c.post("/api/risk/kill-switch/release", json={"reason": "replay", "owner_token": tok}, headers=ha)
    assert replay.status_code == 403                         # single-use nonce


def test_audit_log_is_append_only_and_tamper_evident(env):
    auth, sf = env["auth"], env["sf"]
    auth.login("vera", PW)
    with sf.begin() as s, pytest.raises(PermissionError):
        row = s.query(ApiAuditRow).first()
        row.outcome = "ok-forged"
        s.flush()
    assert auth.verify_audit()[0]
    from sqlalchemy import text
    with sf.kw["bind"].begin() as con:   # raw SQL bypasses the ORM guard on SQLite: the hash chain detects it
        con.execute(text("UPDATE api_audit SET outcome='forged' WHERE id=1"))
    assert auth.verify_audit()[0] is False


def test_all_modules_on_empty_database_report_no_data_not_placeholders(env):
    c = env["client"]
    h = _login(c, "vera")
    cc = c.get("/api/command-center", headers=h).json()
    assert cc["live_trading"] == "disabled" and cc["system_output"] == "NO TRADE"
    assert cc["paper"]["equity_curve"] == [] and cc["strategy_performance"] == []
    for path in ("/api/agents", "/api/strategies", "/api/portfolio", "/api/trading/paper", "/api/risk",
                 "/api/operations"):
        r = c.get(path, headers=h)
        assert r.status_code == 200, (path, r.text)
    live = c.get("/api/trading/live", headers=h).json()
    assert live["enabled"] is False and live["live_venue_available"] is False and live["orders"] == []
    assert c.get("/api/strategies/nope", headers=h).status_code == 404
    assert c.get("/api/research/candidates/x/backtest?split=holdout", headers=h).status_code == 400
    assert c.get("/api/research/candidates/x/backtest?split=validation", headers=h).status_code == 404


def test_modules_reflect_database_rows(env):
    _seed(env["sf"])
    c = env["client"]
    h = _login(c, "vera")
    p = c.get("/api/portfolio", headers=h).json()
    assert p["holdings"][0]["symbol"] == "BTCUSDT" and p["holdings"][0]["value"] == pytest.approx(110.0)
    import yaml
    initial = float(yaml.safe_load((env["settings"].config_dir / "paper.yaml").read_text())["initial_cash"])
    assert p["cash"] == pytest.approx(initial - 100.1) and p["equity"] == pytest.approx(initial - 100.1 + 110.0)
    cc = c.get("/api/command-center", headers=h).json()
    assert len(cc["paper"]["equity_curve"]) == 3 and cc["system_output"] == "trading"
    contrib = cc["strategy_performance"][0]
    assert contrib["strategy_id"] == "s1" and contrib["pnl"] == pytest.approx(110.0 - 100.1)
    ag = c.get("/api/agents", headers=h).json()
    assert any(u["agent"] == "critic" and u["calls"] == 1 for u in ag["usage"])
    assert "msg_secret" not in c.get("/api/agents", headers=h).text     # provider ids never exposed
    ops = c.get("/api/operations", headers=h).json()
    assert ops["failures"] and ops["data_freshness"]["paper_venue"][0]["symbol"] == "BTCUSDT"
    assert ops["audit"]["holdout_accesses"] == 0 and ops["audit"]["api_audit"]["intact"]
    paper = c.get("/api/trading/paper", headers=h).json()
    assert paper["environment"].startswith("PAPER (simulated") and paper["fills"][0]["fill_id"] == "f1"


def test_security_headers_and_docs_disabled(env):
    r = env["client"].get("/api/auth/me")
    assert r.headers["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"
    assert env["client"].get("/api/docs").status_code in (401, 404)
    assert env["client"].get("/healthz").json()["live_trading"] == "disabled"


def test_api_refuses_live_trading_settings(tmp_path):
    with pytest.raises(Exception, match="live"):
        create_app(Settings(database_url=f"sqlite:///{tmp_path / 'x.db'}", environment="live",
                            live_trading_enabled=True), static_dir=None)
