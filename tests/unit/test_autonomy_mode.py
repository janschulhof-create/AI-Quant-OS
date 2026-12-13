"""§26 Full Autonomy Mode: disabled by default, owner-only authorisation, mandate-bound, fail closed."""
import shutil
from datetime import UTC, datetime, timedelta

import pytest
import yaml
from sqlalchemy import update

from aiq.registry.db import make_session_factory
from aiq.registry.lifecycle import Actor
from aiq.risk.autonomy import ALWAYS_ALLOWED, NEVER_AUTONOMOUS, AutonomyEventRow, AutonomyMode, Status
from tests.conftest import REPO

GOOD = dict(validation_passed=True, forward_days=45, auditor_ok=True, symbol="BTCUSDT", allocation_usd=1000,
            total_live_allocation_usd=0, live_strategies=0)


@pytest.fixture
def env(tmp_path):
    cfg = tmp_path / "config"
    (cfg / "risk").mkdir(parents=True)
    shutil.copy(REPO / "config" / "autonomy.yaml", cfg / "autonomy.yaml")
    shutil.copy(REPO / "config" / "risk" / "limits.v1.yaml", cfg / "risk" / "limits.v1.yaml")
    sf = make_session_factory(f"sqlite:///{tmp_path / 'a.db'}")
    mode = {"ks": "NORMAL"}
    return cfg, sf, AutonomyMode(sf, cfg, kill_switch_mode=lambda: mode["ks"]), mode


def _set(cfg, **changes):
    p = cfg / "autonomy.yaml"
    d = yaml.safe_load(p.read_text())
    for k, v in changes.items():
        if k in d["mandate"]:
            d["mandate"][k] = v
        else:
            d[k] = v
    p.write_text(yaml.safe_dump(d))


def test_repository_default_is_disabled_and_denies_live_promotion():
    sf = make_session_factory("sqlite://")
    am = AutonomyMode(sf, REPO / "config")
    assert am.status()[0] is Status.DISABLED
    d = am.check("promote_to_live", **GOOD)
    assert not d.allowed and any("DISABLED" in r for r in d.reasons)
    cfg = yaml.safe_load((REPO / "config" / "autonomy.yaml").read_text())
    assert cfg["full_autonomy_mode"] == "disabled" and cfg["live_venue_available"] is False
    assert cfg["mandate"]["max_capital_usd"] == 0


def test_only_the_owner_can_authorise_and_config_must_enable_it(env):
    cfg, _, am, _ = env
    with pytest.raises(PermissionError):
        am.authorize(Actor.OWNER, "owner")                    # config still disabled
    _set(cfg, full_autonomy_mode="enabled")
    for actor in (Actor.RESEARCH, Actor.CRITIC, Actor.AUDITOR, Actor.RISK, Actor.PAPER):
        with pytest.raises(PermissionError):
            am.authorize(actor, "agent")
    assert am.status()[0] is Status.DISABLED                  # enabled in config but not authorised
    assert am.authorize(Actor.OWNER, "owner", days=10)["status"] == "ACTIVE"


def test_never_autonomous_actions_stay_denied_even_when_active(env):
    cfg, _, am, _ = env
    _set(cfg, full_autonomy_mode="enabled", live_venue_available=True, max_capital_usd=10000)
    am.authorize(Actor.OWNER, "owner")
    for action in NEVER_AUTONOMOUS:
        assert not am.check(action).allowed
    for action in ALWAYS_ALLOWED:
        assert am.check(action).allowed
    assert not am.check("something_new").allowed              # unknown -> fail closed


def test_gated_promotion_and_staged_capital_within_mandate(env):
    cfg, _, am, _ = env
    _set(cfg, full_autonomy_mode="enabled", live_venue_available=True, max_capital_usd=10000)
    am.authorize(Actor.OWNER, "owner")
    assert am.check("promote_to_live", **GOOD).allowed       # stage 0 cap = 1000
    assert not am.check("promote_to_live", **{**GOOD, "allocation_usd": 1001}).allowed
    assert not am.check("promote_to_live", **{**GOOD, "forward_days": 10}).allowed
    assert not am.check("promote_to_live", **{**GOOD, "validation_passed": False}).allowed
    assert not am.check("promote_to_live", **{**GOOD, "symbol": "SOLUSDT"}).allowed
    assert not am.check("promote_to_live", **{**GOOD, "is_challenger": True, "beat_champion": False}).allowed
    assert not am.check("promote_to_live", **{**GOOD, "live_strategies": 3}).allowed
    assert am.check("stage_up", **{**GOOD, "current_stage": 0, "allocation_usd": 2500}).allowed
    assert not am.check("stage_up", **{**GOOD, "current_stage": 3, "allocation_usd": 100}).allowed   # no stage 4
    assert not am.check("stage_up", **{**GOOD, "current_stage": 2, "allocation_usd": 10000,
                                       "total_live_allocation_usd": 1}).allowed


def test_fail_closed_on_mandate_or_limit_edit_expiry_revocation_and_kill_switch(env):
    cfg, sf, am, mode = env
    _set(cfg, full_autonomy_mode="enabled", live_venue_available=True, max_capital_usd=10000)
    am.authorize(Actor.OWNER, "owner")
    assert am.status()[0] is Status.ACTIVE
    mode["ks"] = "HALT_NEW_ORDERS"
    assert am.status()[0] is Status.SUSPENDED
    mode["ks"] = "NORMAL"
    _set(cfg, max_capital_usd=20000)                         # the system (or anyone) widening its own mandate
    assert am.status()[0] is Status.INVALIDATED
    assert not am.check("promote_to_live", **GOOD).allowed
    _set(cfg, max_capital_usd=10000)
    assert am.status()[0] is Status.ACTIVE
    lim = cfg / "risk" / "limits.v1.yaml"
    lim.write_text(lim.read_text().replace("max_daily_loss_pct: 1.0", "max_daily_loss_pct: 5.0"))
    assert am.status()[0] is Status.INVALIDATED              # risk limits changed after authorisation
    lim.write_text(lim.read_text().replace("max_daily_loss_pct: 5.0", "max_daily_loss_pct: 1.0"))
    assert am.status()[0] is Status.ACTIVE
    am.revoke("risk_guardian", "drawdown")
    assert am.status()[0] is Status.REVOKED
    am.authorize(Actor.OWNER, "owner", days=1)
    with sf.begin() as s:                                     # simulate time passing past the expiry (raw SQL)
        s.execute(update(AutonomyEventRow.__table__).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    assert am.status()[0] is Status.EXPIRED


def test_authorisation_log_is_append_only_and_chained(env):
    cfg, sf, am, _ = env
    _set(cfg, full_autonomy_mode="enabled")
    am.authorize(Actor.OWNER, "owner")
    am.revoke("owner", "done")
    assert am.verify_log()
    with sf.begin() as s:
        row = s.query(AutonomyEventRow).first()
        row.reason = "tampered"
        with pytest.raises(PermissionError):
            s.flush()
