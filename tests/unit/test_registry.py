import pytest
from sqlalchemy import text

from aiq.registry.db import DuplicateHypothesis, ExperimentRow
from aiq.registry.lifecycle import Actor, State, TransitionError


def _reg(registry, sid="s1"):
    registry.register_strategy(sid, "trend", f"rule {sid}", "paper", "why", ["w"])
    return registry.add_version(sid, "code", "cfg", {"a": 1})


def test_registration_and_logged_transitions(registry):
    vid = _reg(registry)
    for st in (State.SPECIFIED, State.IMPLEMENTED, State.BACKTESTED):
        registry.transition("s1", st, Actor.RESEARCH, "step", {"e": 1}, vid)
    registry.transition("s1", State.VALIDATED, Actor.CRITIC, "gates", {"verdict": "ok"}, vid)
    hist = registry.history("s1")
    assert [h.to_state for h in hist] == ["DISCOVERED", "SPECIFIED", "IMPLEMENTED", "BACKTESTED", "VALIDATED"]
    assert all(h.ts and h.actor and h.reason for h in hist)


def test_illegal_and_unauthorized_transitions(registry):
    vid = _reg(registry)
    with pytest.raises(TransitionError):
        registry.transition("s1", State.ACTIVE, Actor.RESEARCH, "skip", version_id=vid)
    for st in (State.SPECIFIED, State.IMPLEMENTED, State.BACKTESTED):
        registry.transition("s1", st, Actor.RESEARCH, "step", version_id=vid)
    with pytest.raises(TransitionError):  # research cannot validate its own work
        registry.transition("s1", State.VALIDATED, Actor.RESEARCH, "self-approve", version_id=vid)


def test_unauthorized_live_activation_is_blocked(registry, owner):
    vid = _reg(registry)
    for st in (State.SPECIFIED, State.IMPLEMENTED, State.BACKTESTED):
        registry.transition("s1", st, Actor.RESEARCH, "x", version_id=vid)
    registry.transition("s1", State.VALIDATED, Actor.CRITIC, "x", version_id=vid)
    registry.transition("s1", State.PAPER_TRADING, Actor.CRITIC, "x", version_id=vid)
    with pytest.raises(TransitionError, match="prospective"):     # mandatory prospective validation first
        registry.transition("s1", State.LIVE_CANDIDATE, Actor.AUDITOR, "x", version_id=vid)
    from tests.prospective_support import record_prospective_pass
    record_prospective_pass(registry.sf, "s1", config_hash="cfg")   # SYNTHETIC fixture
    registry.transition("s1", State.LIVE_CANDIDATE, Actor.AUDITOR, "x", version_id=vid)
    with pytest.raises(TransitionError):
        registry.transition("s1", State.LIVE_APPROVED, Actor.CRITIC, "x", version_id=vid)
    with pytest.raises(TransitionError):  # owner without an authorization record for this version
        registry.transition("s1", State.LIVE_APPROVED, Actor.OWNER, "x", version_id=vid)
    import hashlib

    from aiq.registry.db import canonical
    from aiq.security.owner_auth import OwnerAuthError
    with pytest.raises(TransitionError):                       # no verifier configured: fail closed
        registry.authorize_live("s1", vid, {"capital": 100}, "{}")
    registry.verifier = owner.verifier(registry.sf)
    mh = hashlib.sha256(canonical({"capital": 100}).encode()).hexdigest()
    with pytest.raises(OwnerAuthError):                        # token for another version
        registry.authorize_live("s1", vid, {"capital": 100},
                                owner.token("live.authorize", {"strategy_id": "s1", "version_id": vid + 1,
                                                               "mandate_hash": mh}))
    registry.authorize_live("s1", vid, {"capital": 100},
                            owner.token("live.authorize", {"strategy_id": "s1", "version_id": vid, "mandate_hash": mh}))
    with pytest.raises(TransitionError):                       # owner CLAIM without a signed transition token
        registry.transition("s1", State.LIVE_APPROVED, Actor.OWNER, "authorized", version_id=vid)
    registry.transition("s1", State.LIVE_APPROVED, Actor.OWNER, "authorized", version_id=vid,
                        owner_token=owner.token("lifecycle.owner_transition",
                                                {"strategy_id": "s1", "version_id": vid, "target": "LIVE_APPROVED"}))
    assert registry.get("s1").state == "LIVE_APPROVED"


def test_duplicate_and_failed_hypotheses_are_blocked(registry):
    _reg(registry)
    with pytest.raises(DuplicateHypothesis):
        registry.register_strategy("s2", "trend", "  RULE   s1 ", "p", "r", [])
    registry.transition("s1", State.REJECTED, Actor.CRITIC, "bad")
    with pytest.raises(DuplicateHypothesis, match="new evidence"):
        registry.register_strategy("s3", "trend", "rule s1", "p", "r", [])


def test_experiment_ledger_is_tamper_evident(registry):
    _reg(registry)
    for i in range(5):
        registry.record_experiment("s1", "cfg", "ds", "development", "grid", {"i": i, "sharpe": 0.1 * i})
    assert registry.verify_ledger() == (True, 5)
    with registry.sf() as s:
        row = s.get(ExperimentRow, 3)
        row.payload = '{"i":2,"sharpe":9.9}'
        with pytest.raises(PermissionError):
            s.commit()
    with registry.sf.begin() as s:  # bypass ORM guard with raw SQL to simulate tampering
        s.execute(text("UPDATE experiments SET payload=:p WHERE seq=3"), {"p": '{"i":2,"sharpe":9.9}'})
    ok, bad = registry.verify_ledger()
    assert not ok and bad == 3


def test_holdout_access_is_counted(registry):
    assert registry.holdout_access_count("BTC:1d:holdout") == 0
    registry.record_holdout_access("BTC:1d:holdout", "s1", "cfg", Actor.CRITIC, "final check")
    assert registry.holdout_access_count("BTC:1d:holdout") == 1


def test_concurrent_ledger_appends_never_fork_the_chain(registry):
    """Regression: parallel evaluations once appended two records with the same predecessor (found in a real run)."""
    import threading
    errs = []

    def writer(i):
        try:
            for j in range(25):
                registry.record_experiment(f"s{i}", "c", "d", "development", "grid_dev", {"i": i, "j": j})
        except Exception as exc:  # noqa: BLE001
            errs.append(exc)
    ts = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs
    assert registry.verify_ledger() == (True, 100)


def test_clean_makes_datetimes_json_safe_and_keeps_canonical_hash():
    # Regression (real run 2026-12-12): GitHub connector items carry datetime published_at; storing them in a JSON
    # column raised "datetime is not JSON serializable" and killed the AI research cycle.
    import json
    from datetime import UTC, date, datetime

    from aiq.registry.db import _clean, canonical
    obj = {"published_at": datetime(2024, 5, 1, 12, 0, tzinfo=UTC), "d": date(2024, 5, 1), "x": [float("nan")]}
    cleaned = _clean(obj)
    json.dumps(cleaned)
    assert cleaned["published_at"] == str(obj["published_at"]) and cleaned["x"] == [None]
    assert canonical(obj) == json.dumps(cleaned, sort_keys=True, separators=(",", ":"))
