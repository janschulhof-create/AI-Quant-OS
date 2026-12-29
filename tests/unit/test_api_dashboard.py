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
def env(tmp_path, owner, monkeypatch):
    monkeypatch.setenv("AIQ_API_ALLOWED_HOSTS", "testserver")
    monkeypatch.setenv("AIQ_API_COOKIE_SECURE", "0")       # TestClient speaks plain http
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
    r = c.post("/api/auth/login", json={"username": user, "password": pw, "bearer": True})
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
        s.add(TaskRow(id="t-1", kind="ai_research_cycle", idempotency_key="t-1", status="DEAD", payload={},
                      error="boom"))


def test_login_resolve_logout_and_no_default_accounts(env):
    c = env["client"]
    assert c.get("/api/command-center").status_code == 401
    assert c.post("/api/auth/login", json={"username": "admin", "password": "admin", "bearer": True}).status_code == 401
    h = _login(c, "vera")
    me = c.get("/api/auth/me", headers=h).json()
    assert me["role"] == "viewer" and not me["permissions"]["engage_kill_switch"]
    assert c.post("/api/auth/logout", headers=h).status_code == 200
    assert c.get("/api/auth/me", headers=h).status_code == 401
    c.cookies.clear()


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
    assert "access-control-allow-origin" not in r.headers                       # no CORS
    assert env["client"].get("/api/docs").status_code in (401, 404)
    h = env["client"].get("/healthz").json()
    assert h["live_trading"] == "disabled" and "checks" not in h                # no internals to anonymous callers


def test_api_refuses_live_trading_settings(tmp_path):
    with pytest.raises(Exception, match="live"):
        create_app(Settings(database_url=f"sqlite:///{tmp_path / 'x.db'}", environment="live",
                            live_trading_enabled=True), static_dir=None)


# ---- adversarial review (2026-12-13) -------------------------------------------------------------------------------

def test_browser_session_is_httponly_cookie_and_csrf_is_enforced(env):
    c = env["client"]
    r = c.post("/api/auth/login", json={"username": "otto", "password": PW})
    assert r.status_code == 200 and "token" not in r.json()                  # never exposed to page scripts
    sc = r.headers.get_list("set-cookie")
    sess = next(x for x in sc if x.startswith("aiq_session="))
    assert "HttpOnly" in sess and "SameSite=strict" in sess.replace("Strict", "strict")
    assert c.get("/api/auth/me").json()["username"] == "otto"                  # cookie authenticates reads
    body = {"mode": "HALT_NEW_ORDERS", "reason": "csrf test"}
    assert c.post("/api/risk/kill-switch/engage", json=body).status_code == 403             # no CSRF header
    assert c.post("/api/risk/kill-switch/engage", json=body,
                  headers={"X-CSRF-Token": "forged"}).status_code == 403                    # wrong value
    ok = c.post("/api/risk/kill-switch/engage", json=body, headers={"X-CSRF-Token": c.cookies["aiq_csrf"]})
    assert ok.status_code == 200
    assert any(e["action"] == "csrf" for e in env["auth"].audit_log())


def test_host_header_allow_list_and_body_limit(env):
    c = env["client"]
    assert c.get("/api/auth/me", headers={"host": "evil.example"}).status_code == 400     # DNS rebinding
    big = {"username": "vera", "password": "x" * 70_000}
    assert c.post("/api/auth/login", json=big).status_code == 413


def test_every_protected_route_rejects_anonymous_and_wrong_roles(env):
    c = env["client"]
    app = env["app"]
    hv, ho = _login(c, "vera"), _login(c, "otto")
    routes = [(m, r.path) for r in app.routes if getattr(r, "path", "").startswith("/api")
              for m in getattr(r, "methods", set()) if m in ("GET", "POST")]
    assert len(routes) >= 20
    for m, path in routes:
        url = path.replace("{strategy_id}", "x").replace("{fingerprint}", "abc").replace("{username}", "vera")
        if path == "/api/auth/login":
            continue
        assert c.request(m, url, json={}).status_code == 401, (m, path)          # anonymous
        if path.startswith("/api/admin"):
            assert c.request(m, url, headers=hv, json={}).status_code == 403, (m, path)
            assert c.request(m, url, headers=ho, json={}).status_code == 403, (m, path)
    mut = [p for m, p in routes if m == "POST" and p.startswith(("/api/risk", "/api/admin"))]
    for path in mut:                                                            # viewers mutate nothing
        assert c.post(path.replace("{username}", "otto"), headers=hv, json={}).status_code in (403, 422), path


def test_no_route_can_enable_live_trading_or_change_limits(env):
    paths = {r.path for r in env["app"].routes if getattr(r, "path", "").startswith("/api")}
    banned = ("live/enable", "autonomy", "limits", "threshold", "validation", "owner", "mandate", "config")
    assert not [p for p in paths if any(b in p for b in banned) and p != "/api/trading/live"]


def test_unknown_and_known_users_cost_one_scrypt_and_share_the_message(env, monkeypatch):
    import hashlib

    from aiq.api import auth as auth_mod
    auth_mod._dummy_hash()
    calls = []
    real = hashlib.scrypt
    monkeypatch.setattr(auth_mod.hashlib, "scrypt", lambda *a, **k: calls.append(1) or real(*a, **k))
    msgs = []
    for user in ("vera", "nobody-here", "otto"):
        calls.clear()
        with pytest.raises(AuthError) as e:
            env["auth"].login(user, "wrong-password-123")
        msgs.append(str(e.value))
        assert len(calls) == 1, user
    env["auth"].set_active("otto", False, "test")
    with pytest.raises(AuthError) as e:
        env["auth"].login("otto", PW)
    assert len(set(msgs + [str(e.value)])) == 1


def test_password_role_changes_revoke_sessions_and_require_current_password(env):
    c, auth = env["client"], env["auth"]
    ho = _login(c, "otto")
    auth.set_role("otto", "viewer", "test")
    assert c.get("/api/auth/me", headers=ho).status_code == 401
    ho = _login(c, "otto")
    assert c.get("/api/auth/me", headers=ho).json()["role"] == "viewer"
    bad = c.post("/api/auth/password", headers=ho, json={"current_password": "nope-nope-nope", "new_password": "a" * 16})
    assert bad.status_code == 403
    ok = c.post("/api/auth/password", headers=ho, json={"current_password": PW, "new_password": "new-password-123"})
    assert ok.status_code == 200 and c.get("/api/auth/me", headers=ho).status_code == 401
    assert _login(c, "otto", "new-password-123")
    ha = _login(c, "ada")
    assert c.post("/api/admin/users/ada/role", headers=ha, json={"role": "viewer"}).status_code == 400  # no self-demotion
    assert c.post("/api/admin/users/vera/password", headers=ha, json={"new_password": "reset-password-1"}).status_code == 200


def test_audit_never_records_credentials(env):
    c = env["client"]
    _login(c, "vera")
    c.post("/api/auth/login", json={"username": "vera", "password": "wrong-password-xyz", "bearer": True})
    tok = _login(c, "ada")["Authorization"][7:]
    c.post("/api/admin/users", headers={"Authorization": f"Bearer {tok}"},
           json={"username": "neo", "role": "viewer", "password": "brand-new-secret-1"})
    blob = str(env["auth"].audit_log(1000))
    for secret in (PW, "wrong-password-xyz", "brand-new-secret-1", tok):
        assert secret not in blob


def test_concurrent_wrong_logins_never_exceed_the_lockout(env):
    from concurrent.futures import ThreadPoolExecutor
    auth = env["auth"]

    def attempt(_):
        try:
            auth.login("vera", "wrong-password-!!")
        except Exception:  # noqa: BLE001
            pass
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(attempt, range(16)))
    failed = [e for e in auth.audit_log(100) if e["username"] == "vera" and e["outcome"] == "failed"]
    assert len(failed) == LOCKOUT_FAILURES


def test_kill_switch_release_rejects_expired_wrong_scope_forged_and_revoked_tokens(env, tmp_path):
    from datetime import timedelta as td

    import yaml
    c, owner = env["client"], env["owner"]
    ho, ha = _login(c, "otto"), _login(c, "ada")
    c.post("/api/risk/kill-switch/engage", json={"mode": "FLATTEN", "reason": "test"}, headers=ho)
    scope = {"scope": "paper:paper-default"}

    def rel(tok):
        return c.post("/api/risk/kill-switch/release", json={"reason": "try", "owner_token": tok}, headers=ha)
    old = owner.token("kill_switch.release", scope, now=datetime.now(UTC) - td(hours=3))
    assert rel(old).status_code == 403                                                 # expired
    assert rel(owner.token("kill_switch.release", {"scope": "paper:other"})).status_code == 403   # wrong scope
    good = owner.token("kill_switch.release", scope)
    forged = good[:-6] + ("AAAAAA" if not good.endswith("AAAAAA") else "BBBBBB")
    assert rel(forged).status_code == 403                                              # invalid signature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from aiq.security.owner_auth import sign_authorization
    stranger = sign_authorization(Ed25519PrivateKey.generate(), "test-owner", "kill_switch.release", scope)
    assert rel(stranger).status_code == 403                                            # key not in the key set
    cfg = env["settings"].config_dir / "owner_keys.yaml"
    keys = yaml.safe_load(cfg.read_text())
    cfg.write_text(yaml.safe_dump({"keys": [{**keys["keys"][0], "revoked": True}]}))
    assert rel(good).status_code == 403                                                # revoked key
    assert c.get("/api/risk", headers=ha).json()["kill_switch"]["mode"] == "FLATTEN"   # protection kept


def test_backtest_reproduction_is_bounded(env, monkeypatch):
    c = env["client"]
    h = _login(c, "vera")
    calls = []
    monkeypatch.setattr(env["app"].state.data, "candidate_backtest",
                        lambda fp, split: calls.append(fp) or {"fingerprint": fp, "split": split})
    assert c.get("/api/research/candidates/abc/backtest?split=holdout", headers=h).status_code == 400
    assert c.get("/api/research/candidates/a%20b/backtest", headers=h).status_code == 404
    for i in range(6):
        assert c.get(f"/api/research/candidates/f{i}/backtest", headers=h).status_code == 200
    assert c.get("/api/research/candidates/f9/backtest", headers=h).status_code == 429   # per-user limit
    assert c.get("/api/research/candidates/f0/backtest", headers=h).json()["cached"] is True
    assert len(calls) == 6


def test_operations_hides_the_audit_trail_from_non_admins(env):
    c = env["client"]
    _login(c, "otto")
    v = c.get("/api/operations", headers=_login(c, "vera")).json()["audit"]
    a = c.get("/api/operations", headers=_login(c, "ada")).json()["audit"]
    assert v["api_events"] == [] and a["api_events"] and v["api_audit"]["intact"]


def test_agents_can_never_hold_account_or_owner_tools():
    import fnmatch

    from aiq.agents.tool_gateway import HARD_DENY
    for tool in ("auth.login", "users.add", "owner.sign", "secrets.read", "risk.release_kill_switch"):
        assert any(fnmatch.fnmatch(tool, p) for p in HARD_DENY), tool


def test_operations_shows_guardian_live_checks_and_last_run_alerts(env):
    """§6.14: live (fast, read-only) checks are visible even with the orchestrator down; the last recorded run's
    non-OK checks are active alerts; permanently failed (DEAD) tasks appear under failures. SYNTHETIC rows."""
    from aiq.monitoring.guardian import GuardianRunRow
    _seed(env["sf"])
    with env["sf"].begin() as s:
        s.add(GuardianRunRow(ts=datetime.now(UTC), source="scheduler", config_version=1, overall="CRITICAL",
                             checks={"market_data": {"name": "market_data", "status": "CRITICAL",
                                                     "summary": "stale: BTCUSDT:1d 300h", "facts": {}}},
                             actions=[]))
    c = env["client"]
    h = _login(c, "vera")
    ops = c.get("/api/operations", headers=h).json()
    live = ops["guardian"]["live"]
    assert live["fast"] is True and "market_data" not in live["checks"] and "experiment_ledger" not in live["checks"]
    assert live["checks"]["orchestrator"]["status"] == "WARN"          # scheduler never ran against this database
    assert ops["guardian"]["last_run"]["overall"] == "CRITICAL"
    assert any(f["kind"] == "ai_research_cycle" for f in ops["failures"])
    alerts = c.get("/api/command-center", headers=h).json()["alerts"]
    assert any(a["kind"] == "guardian:market_data" and a["severity"] == "critical" for a in alerts)
    assert any(a["kind"] == "task_failed" for a in alerts)


def test_market_holding_needs_login_and_is_labelled(env):
    c = env["client"]
    assert c.get("/api/holding").status_code == 401
    d = c.get("/api/holding", headers=_login(c, "vera")).json()
    assert d["started"] is False and "not a validated strategy" in d["label"]
