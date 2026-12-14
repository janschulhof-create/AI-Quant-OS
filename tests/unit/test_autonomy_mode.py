"""§26 Full Autonomy Mode: disabled by default, owner-SIGNED authorisation, trusted evidence, atomic mandate.

Regression and adversarial tests for the integration review of PR #11 (findings A1-A5 in
docs/evidence/INTEGRATED_SYSTEM_ACCEPTANCE.md). All records are SYNTHETIC test fixtures (software behaviour only)."""
import base64
import shutil
import threading
from datetime import UTC, datetime, timedelta

import pytest
import yaml
from sqlalchemy import text, update

from aiq.execution.paper_engine import PaperEnrollmentRow
from aiq.registry.db import Registry, StrategyVersionRow, make_session_factory
from aiq.registry.lifecycle import Actor, State
from aiq.risk.autonomy import (
    ALWAYS_ALLOWED,
    NEVER_AUTONOMOUS,
    AutonomyAllocationRow,
    AutonomyEventRow,
    AutonomyMode,
    Status,
)
from aiq.security.owner_auth import OwnerAuthError
from aiq.validation.evidence import ForwardEvidenceRow
from tests.conftest import REPO
from tests.prospective_support import record_prospective_pass


@pytest.fixture
def env(tmp_path, owner):
    cfg = tmp_path / "config"
    (cfg / "risk").mkdir(parents=True)
    shutil.copy(REPO / "config" / "autonomy.yaml", cfg / "autonomy.yaml")
    shutil.copy(REPO / "config" / "risk" / "limits.v1.yaml", cfg / "risk" / "limits.v1.yaml")
    owner.install(cfg)
    sf = make_session_factory(f"sqlite:///{tmp_path / 'a.db'}")
    mode = {"ks": "NORMAL"}
    am = AutonomyMode(sf, cfg, kill_switch_mode=lambda: mode["ks"])
    return cfg, sf, am, mode


def _set(cfg, **changes):
    p = cfg / "autonomy.yaml"
    d = yaml.safe_load(p.read_text())
    for k, v in changes.items():
        if k in d["mandate"]:
            d["mandate"][k] = v
        else:
            d[k] = v
    p.write_text(yaml.safe_dump(d))


def _auth(am, owner, days=30):
    tok = owner.token("autonomy.authorize", {"binding_hash": am.binding_hash(), "days": days})
    return am.authorize(tok, days)


def _enable(cfg, am, owner, **kw):
    _set(cfg, full_autonomy_mode="enabled", live_venue_available=True, max_capital_usd=10000, **kw)
    return _auth(am, owner)


def _candidate(sf, sid="s1", symbol="BTCUSDT", forward_days=45.0, status="PASS", eligible=True,
               forward_before_validation=False, evidence_age_h=1.0, state=State.LIVE_CANDIDATE):
    """Trusted records a real pipeline would write: registry, Critic validation, frozen paper enrolment and the
    auditor's forward evidence."""
    reg = Registry(sf)
    reg.register_strategy(sid, "trend", f"rule {sid}", "test", "r", [])
    vid = reg.add_version(sid, "code", f"cfg-{sid}", {})
    for st, actor in ((State.SPECIFIED, Actor.RESEARCH), (State.IMPLEMENTED, Actor.RESEARCH),
                      (State.BACKTESTED, Actor.RESEARCH), (State.VALIDATED, Actor.CRITIC),
                      (State.PAPER_TRADING, Actor.CRITIC)):
        reg.transition(sid, st, actor, "t", version_id=vid)
    if state is State.LIVE_CANDIDATE:
        record_prospective_pass(sf, sid, config_hash=f"cfg-{sid}")   # SYNTHETIC fixture (tested separately)
        reg.transition(sid, State.LIVE_CANDIDATE, Actor.AUDITOR, "forward pass", version_id=vid)
    now = datetime.now(UTC)
    fstart = now - timedelta(days=400) if forward_before_validation else now + timedelta(seconds=1)
    with sf.begin() as s:
        s.add(PaperEnrollmentRow(strategy_id=sid, account="paper", config_hash=f"cfg-{sid}", spec={}, params={},
                                 symbol=symbol, timeframe="1d", forward_start=fstart))
        s.add(ForwardEvidenceRow(ts=now - timedelta(hours=evidence_age_h), strategy_id=sid, config_hash=f"cfg-{sid}",
                                 forward_start=fstart, forward_days=forward_days, status=status, eligible=eligible))
    return vid


# ---- defaults ------------------------------------------------------------------------------------------------------
def test_repository_default_is_disabled_live_off_and_zero_capital():
    sf = make_session_factory("sqlite://")
    am = AutonomyMode(sf, REPO / "config", kill_switch_mode=lambda: "NORMAL")
    assert am.status()[0] is Status.DISABLED
    assert not am.check("promote_to_live", "x", 1, 100).allowed
    cfg = yaml.safe_load((REPO / "config" / "autonomy.yaml").read_text())
    assert cfg["full_autonomy_mode"] == "disabled" and cfg["live_venue_available"] is False
    assert cfg["mandate"]["max_capital_usd"] == 0
    # only owner-confirmed PUBLIC keys (32-byte Ed25519) are registered; no private key material in the repo
    keys = yaml.safe_load((REPO / "config" / "owner_keys.yaml").read_text())["keys"]
    assert all(set(k) <= {"key_id", "public_key", "added", "revoked"} for k in keys)
    assert all(len(base64.b64decode(k["public_key"])) == 32 for k in keys)
    assert "PRIVATE KEY" not in (REPO / "config" / "owner_keys.yaml").read_text()


# ---- A2 owner authentication ---------------------------------------------------------------------------------------
def test_owner_claim_without_signature_cannot_authorize(env, owner):
    cfg, _, am, _ = env
    _set(cfg, full_autonomy_mode="enabled")
    with pytest.raises(OwnerAuthError):
        am.authorize(Actor.OWNER, "owner")                                  # the old API (enum as proof) is gone
    for bad in ("", "{}", '{"payload": {}, "signature": "AAAA"}', "not json"):
        with pytest.raises(OwnerAuthError):
            am.authorize(bad, 10)
    assert am.status()[0] is Status.DISABLED


def test_forged_wrong_scope_wrong_action_expired_and_replayed_tokens_are_refused(env, owner, tmp_path):
    from tests.conftest import OwnerKit
    cfg, _, am, _ = env
    _set(cfg, full_autonomy_mode="enabled")
    b = am.binding_hash()
    attacker = OwnerKit(tmp_path / "attacker")                              # a key the platform does not trust
    with pytest.raises(OwnerAuthError, match="unknown|invalid owner signature"):
        am.authorize(attacker.token("autonomy.authorize", {"binding_hash": b, "days": 10}), 10)
    with pytest.raises(OwnerAuthError, match="scope"):
        am.authorize(owner.token("autonomy.authorize", {"binding_hash": b, "days": 5}), 10)
    with pytest.raises(OwnerAuthError, match="scope"):
        am.authorize(owner.token("autonomy.authorize", {"binding_hash": "0" * 64, "days": 10}), 10)
    with pytest.raises(OwnerAuthError, match="not 'autonomy.authorize'|is for"):
        am.authorize(owner.token("kill_switch.release", {"binding_hash": b, "days": 10}), 10)
    old = owner.token("autonomy.authorize", {"binding_hash": b, "days": 10},
                      now=datetime.now(UTC) - timedelta(hours=2), ttl=timedelta(hours=1))
    with pytest.raises(OwnerAuthError, match="expired"):
        am.authorize(old, 10)
    import json
    tok = owner.token("autonomy.authorize", {"binding_hash": b, "days": 10})
    doc = json.loads(tok)
    doc["payload"]["scope"]["days"] = 90                                    # tamper after signing
    with pytest.raises(OwnerAuthError, match="signature"):
        am.authorize(json.dumps(doc), 90)
    assert am.authorize(tok, 10)["status"] == "SUSPENDED" or am.status()[0] is Status.ACTIVE
    with pytest.raises(OwnerAuthError, match="replay"):
        am.authorize(tok, 10)


def test_no_owner_key_configured_means_no_owner_action(tmp_path, owner):
    cfg = tmp_path / "c"
    (cfg / "risk").mkdir(parents=True)
    shutil.copy(REPO / "config" / "autonomy.yaml", cfg / "autonomy.yaml")
    shutil.copy(REPO / "config" / "risk" / "limits.v1.yaml", cfg / "risk" / "limits.v1.yaml")
    (cfg / "owner_keys.yaml").write_text("keys: []\n")
    _set(cfg, full_autonomy_mode="enabled")
    am = AutonomyMode(make_session_factory("sqlite://"), cfg, kill_switch_mode=lambda: "NORMAL")
    with pytest.raises(OwnerAuthError, match="no owner public key"):
        am.authorize(owner.token("autonomy.authorize", {"binding_hash": am.binding_hash(), "days": 1}), 1)


def test_cli_has_no_owner_flag_and_requires_a_token(tmp_path, monkeypatch, capsys):
    from aiq import cli
    monkeypatch.setenv("AIQ_DATABASE_URL", f"sqlite:///{tmp_path / 'c.db'}")
    with pytest.raises(SystemExit):
        cli.main(["autonomy", "authorize", "--i-am-the-owner"])
    assert cli.main(["autonomy", "authorize", "--days", "5"]) == 2
    assert "token-file" in capsys.readouterr().out


def test_generated_code_cannot_reach_owner_signing():
    """The sandbox AST contract rejects imports of platform modules, files and crypto."""
    from aiq.research.sandbox import SandboxViolation, check_code
    for src in ("from aiq.security.owner_auth import sign_authorization",
                "import cryptography", "open('/root/.aiq/owner_ed25519.pem').read()"):
        with pytest.raises(SandboxViolation):
            check_code(src)


# ---- A1 log integrity ----------------------------------------------------------------------------------------------
def test_verify_log_recomputes_record_content_not_only_links(env, owner):
    cfg, sf, am, _ = env
    _set(cfg, full_autonomy_mode="enabled")
    _auth(am, owner)
    am.revoke("owner", "done")
    assert am.verify_log()
    with sf.begin() as s:   # raw SQL bypasses the ORM guard (SQLite has no trigger): links stay intact
        s.execute(text("UPDATE autonomy_authorizations SET reason='tampered', mandate='{}' WHERE id=1"))
    assert not am.verify_log()
    assert am.status()[0] is Status.INVALIDATED


def test_extending_expiry_by_raw_sql_is_detected(env, owner):
    cfg, sf, am, _ = env
    _set(cfg, full_autonomy_mode="enabled")
    _auth(am, owner, days=1)
    with sf.begin() as s:
        s.execute(update(AutonomyEventRow.__table__).values(expires_at=datetime.now(UTC) + timedelta(days=999)))
    assert am.status()[0] is Status.INVALIDATED


def test_authorisation_log_is_append_only_in_the_orm(env, owner):
    cfg, sf, am, _ = env
    _set(cfg, full_autonomy_mode="enabled")
    _auth(am, owner)
    with sf.begin() as s:
        row = s.query(AutonomyEventRow).first()
        row.reason = "tampered"
        with pytest.raises(PermissionError):
            s.flush()


def test_concurrent_appends_keep_a_single_valid_chain(tmp_path, owner):
    cfg = tmp_path / "config"
    (cfg / "risk").mkdir(parents=True)
    shutil.copy(REPO / "config" / "autonomy.yaml", cfg / "autonomy.yaml")
    shutil.copy(REPO / "config" / "risk" / "limits.v1.yaml", cfg / "risk" / "limits.v1.yaml")
    owner.install(cfg)
    sf = make_session_factory(f"sqlite:///{tmp_path / 'c.db'}?timeout=30")
    am = AutonomyMode(sf, cfg, kill_switch_mode=lambda: "NORMAL")
    errs = []

    def worker(i):
        try:
            am.revoke(f"w{i}", "concurrent")
        except Exception as exc:  # noqa: BLE001
            errs.append(exc)
    ts = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and len(am.events()) == 8 and am.verify_log()


# ---- A3 trusted evidence ----------------------------------------------------------------------------------------------
def test_caller_cannot_supply_evidence(env, owner):
    cfg, _, am, _ = env
    _enable(cfg, am, owner)
    with pytest.raises(TypeError):
        am.check("promote_to_live", validation_passed=True, forward_days=999, auditor_ok=True)
    d = am.check("promote_to_live", "ghost", 1, 100)
    assert not d.allowed and any("no trusted registry record" in r for r in d.reasons)


def test_promotion_allowed_only_with_trusted_records_and_bound_to_version(env, owner):
    cfg, sf, am, _ = env
    _enable(cfg, am, owner)
    vid = _candidate(sf)
    d = am.check("promote_to_live", "s1", vid, 1000)                       # stage 0 cap = 1000
    assert d.allowed, d.reasons
    for k in ("config_hash", "authorization_hash", "binding_hash", "risk_limits_version", "forward_evidence_id",
              "validated_at"):
        assert d.evidence.get(k), k
    assert not am.check("promote_to_live", "s1", vid, 1001).allowed
    with sf.begin() as s:                                                   # a second version, never validated
        s.add(StrategyVersionRow(strategy_id="s1", code_hash="c2", config_hash="cfg-other", params={}))
    assert not am.check("promote_to_live", "s1", vid + 1, 500).allowed


@pytest.mark.parametrize("kw,reason", [
    (dict(forward_days=10), "forward evidence"), (dict(status="FAIL", eligible=False), "auditor"),
    (dict(symbol="SOLUSDT"), "outside the mandate"), (dict(forward_before_validation=True), "not prospective"),
    (dict(evidence_age_h=100), "stale"), (dict(state=State.PAPER_TRADING), "not LIVE_CANDIDATE")])
def test_promotion_denied_without_genuine_prospective_evidence(env, owner, kw, reason):
    cfg, sf, am, _ = env
    _enable(cfg, am, owner)
    vid = _candidate(sf, **kw)
    d = am.check("promote_to_live", "s1", vid, 500)
    assert not d.allowed and any(reason in r for r in d.reasons), d.reasons


# ---- A4 atomic mandate ------------------------------------------------------------------------------------------------
def test_execute_records_allocation_and_live_counts_come_from_the_journal(env, owner):
    cfg, sf, am, _ = env
    _enable(cfg, am, owner, max_live_strategies=1)
    v1, v2 = _candidate(sf, "s1"), _candidate(sf, "s2")
    assert am.execute("promote_to_live", "s1", v1, 1000).allowed
    assert am.permits_live("s1")
    d = am.execute("promote_to_live", "s2", v2, 500)
    assert not d.allowed and any("maximum number of live" in r for r in d.reasons)
    assert not am.execute("promote_to_live", "s1", v1, 1000).allowed       # already allocated
    with sf() as s:
        assert s.query(AutonomyAllocationRow).count() == 1


def test_concurrent_promotions_cannot_exceed_the_mandate(tmp_path, owner):
    cfg = tmp_path / "config"
    (cfg / "risk").mkdir(parents=True)
    shutil.copy(REPO / "config" / "autonomy.yaml", cfg / "autonomy.yaml")
    shutil.copy(REPO / "config" / "risk" / "limits.v1.yaml", cfg / "risk" / "limits.v1.yaml")
    owner.install(cfg)
    sf = make_session_factory(f"sqlite:///{tmp_path / 'm.db'}?timeout=30")
    am = AutonomyMode(sf, cfg, kill_switch_mode=lambda: "NORMAL")
    _enable(cfg, am, owner, max_live_strategies=2)
    vids = {f"s{i}": _candidate(sf, f"s{i}") for i in range(6)}
    res = []
    ts = [threading.Thread(target=lambda k=k: res.append(am.execute("promote_to_live", k, vids[k], 1000).allowed))
          for k in vids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(res) == 2
    with sf() as s:
        assert s.query(AutonomyAllocationRow).count() == 2


@pytest.mark.parametrize("bad", [dict(max_capital_usd=-1), dict(max_capital_usd=float("nan")),
                                 dict(max_capital_usd=float("inf")), dict(stages=[0.5, 0.25]), dict(stages=[0, 1]),
                                 dict(stages=[]), dict(min_forward_days_per_stage=0), dict(max_live_strategies=-1),
                                 dict(risk_limits_file="../x.yaml"), dict(symbols=[])])
def test_invalid_configuration_fails_closed(env, owner, bad):
    cfg, sf, am, _ = env
    _enable(cfg, am, owner)
    vid = _candidate(sf)
    _set(cfg, **bad)
    assert am.status()[0] is Status.INVALIDATED
    assert not am.check("promote_to_live", "s1", vid, 100).allowed


def test_non_finite_or_negative_allocation_is_rejected(env, owner):
    cfg, sf, am, _ = env
    _enable(cfg, am, owner)
    vid = _candidate(sf)
    for amt in (float("nan"), float("inf"), -5, 0):
        assert not am.check("promote_to_live", "s1", vid, amt).allowed


def test_unavailable_kill_switch_fails_closed(env, owner):
    cfg, sf, am, mode = env
    _enable(cfg, am, owner)
    vid = _candidate(sf)
    am.kill_switch_mode = None
    assert am.status()[0] is Status.SUSPENDED
    am.kill_switch_mode = lambda: (_ for _ in ()).throw(RuntimeError("db down"))
    assert am.status()[0] is Status.SUSPENDED
    assert not am.check("promote_to_live", "s1", vid, 100).allowed
    assert am.check("suspend_strategy").allowed                            # safety actions stay available


def test_revocation_expiry_and_mandate_change_invalidate_permissions(env, owner):
    cfg, sf, am, mode = env
    _enable(cfg, am, owner)
    vid = _candidate(sf)
    assert am.execute("promote_to_live", "s1", vid, 1000).allowed and am.permits_live("s1")
    mode["ks"] = "HALT_NEW_ORDERS"
    assert not am.permits_live("s1")
    mode["ks"] = "NORMAL"
    _set(cfg, max_capital_usd=20000)                                        # self-widening the mandate
    assert am.status()[0] is Status.INVALIDATED and not am.permits_live("s1")
    _set(cfg, max_capital_usd=10000)
    lim = cfg / "risk" / "limits.v1.yaml"
    lim.write_text(lim.read_text().replace("max_daily_loss_pct: 1.0", "max_daily_loss_pct: 5.0"))
    assert am.status()[0] is Status.INVALIDATED
    lim.write_text(lim.read_text().replace("max_daily_loss_pct: 5.0", "max_daily_loss_pct: 1.0"))
    assert am.permits_live("s1")
    am.revoke("risk_guardian", "drawdown")
    assert am.status()[0] is Status.REVOKED and not am.permits_live("s1")
    assert not am.execute("stage_up", "s1", vid, 1000).allowed


def test_revocation_during_inflight_decision_wins(env, owner, monkeypatch):
    """A revoke that commits while a decision is being evaluated is serialised by the mandate lock: the decision
    either completes before the revoke (and is then disabled by it) or sees the revocation."""
    cfg, sf, am, _ = env
    _enable(cfg, am, owner)
    vid = _candidate(sf)
    orig = am._evidence
    started, release = threading.Event(), threading.Event()

    def slow(*a, **k):
        started.set()
        release.wait(5)
        return orig(*a, **k)
    monkeypatch.setattr(am, "_evidence", slow)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("d", am.execute("promote_to_live", "s1", vid, 1000)))
    t.start()
    started.wait(5)
    r = threading.Thread(target=lambda: am.revoke("risk_guardian", "in-flight"))
    r.start()
    release.set()
    t.join()
    r.join()
    assert am.status()[0] is Status.REVOKED
    assert not am.permits_live("s1")


def test_never_autonomous_actions_stay_denied_and_safety_actions_allowed(env, owner):
    cfg, _, am, _ = env
    _enable(cfg, am, owner)
    for action in NEVER_AUTONOMOUS:
        assert not am.check(action).allowed
    for action in ALWAYS_ALLOWED:
        assert am.check(action).allowed
    assert not am.check("something_new").allowed
