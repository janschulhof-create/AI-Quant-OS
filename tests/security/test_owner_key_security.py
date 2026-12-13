"""Owner Ed25519 authorisation audit (2026-12-13): key generation, encryption, pinning, rotation, revocation,
recovery, replay and concurrency. TEST keys only (generated per test in tmp)."""
import base64
import os
import stat
import threading
from datetime import UTC, datetime, timedelta

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from aiq.registry.db import make_session_factory
from aiq.security import owner_auth as oa

REPO = oa.Path(__file__).resolve().parents[2]


def _kp(kid):
    k = Ed25519PrivateKey.generate()
    pub = base64.b64encode(k.public_key().public_bytes(serialization.Encoding.Raw,
                                                       serialization.PublicFormat.Raw)).decode()
    return k, {"key_id": kid, "public_key": pub}


def _write(cfg, entries):
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "owner_keys.yaml").write_text(yaml.safe_dump({"keys": entries}))


@pytest.fixture
def env(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'o.db'}")
    cfg = tmp_path / "cfg"
    k1, e1 = _kp("owner-1")
    k2, e2 = _kp("owner-2")
    _write(cfg, [e1])
    return sf, cfg, (k1, e1), (k2, e2)


def _ok(v, key, kid, scope=None):
    scope = scope or {"scope": "paper:x"}
    return v.verify(oa.sign_authorization(key, kid, "kill_switch.release", scope), "kill_switch.release", scope)


def test_keygen_is_0600_outside_repo_and_optionally_encrypted(tmp_path):
    with pytest.raises(oa.OwnerAuthError):
        oa.generate_keypair(REPO / "x.pem", "k", forbidden_roots=[REPO])
    plain = oa.generate_keypair(tmp_path / "k" / "plain.pem", "k")
    assert stat.S_IMODE(os.stat(tmp_path / "k" / "plain.pem").st_mode) == 0o600
    with pytest.raises(oa.OwnerAuthError):                      # never overwrites an existing key
        oa.generate_keypair(tmp_path / "k" / "plain.pem", "k")
    enc = oa.generate_keypair(tmp_path / "enc.pem", "k", passphrase=b"correct horse battery")
    assert b"ENCRYPTED" in (tmp_path / "enc.pem").read_bytes()
    k = oa.load_private_key(tmp_path / "enc.pem", b"correct horse battery")
    assert base64.b64encode(k.public_key().public_bytes(serialization.Encoding.Raw,
                                                        serialization.PublicFormat.Raw)).decode() == enc["public_key"]
    with pytest.raises(ValueError):
        oa.load_private_key(tmp_path / "enc.pem", b"wrong passphrase!!")
    out = oa.protect_private_key(tmp_path / "k" / "plain.pem", tmp_path / "prot.pem", b"another long phrase")
    assert out["public_key"] == plain["public_key"] and b"ENCRYPTED" in (tmp_path / "prot.pem").read_bytes()


def test_first_use_pins_and_silent_key_replacement_fails_closed(env):
    sf, cfg, (k1, e1), (k2, e2) = env
    v = oa.OwnerVerifier(cfg, sf)
    _ok(v, k1, "owner-1")
    with sf() as s:
        assert [p.method for p in oa.OwnerVerifier._pins(s)] == ["FIRST_USE"]
    _write(cfg, [e2])                                           # attacker swaps the public key
    with pytest.raises(oa.OwnerAuthError, match="without a signed rotation"):
        _ok(v, k2, "owner-2")
    _write(cfg, [e1, e2])                                       # or adds a second key
    with pytest.raises(oa.OwnerAuthError, match="without a signed rotation"):
        _ok(v, k1, "owner-1")


def test_rotation_requires_a_token_from_a_pinned_key_and_is_single_use(env):
    sf, cfg, (k1, e1), (k2, e2) = env
    v = oa.OwnerVerifier(cfg, sf)
    _ok(v, k1, "owner-1")
    _write(cfg, [e1, e2])
    h = oa.keyset_hash({e1["key_id"]: e1["public_key"], e2["key_id"]: e2["public_key"]})
    with pytest.raises(oa.OwnerAuthError):                      # the NEW key cannot authorise itself
        v.rotate(oa.sign_authorization(k2, "owner-2", "keys.rotate", {"new_keyset_hash": h}))
    with pytest.raises(oa.OwnerAuthError):                      # wrong scope
        v.rotate(oa.sign_authorization(k1, "owner-1", "keys.rotate", {"new_keyset_hash": "0" * 64}))
    tok = oa.sign_authorization(k1, "owner-1", "keys.rotate", {"new_keyset_hash": h})
    assert v.rotate(tok).method == "ROTATION"
    with pytest.raises(oa.OwnerAuthError, match="replay"):
        v.rotate(tok)
    _ok(v, k2, "owner-2")                                       # both keys now valid
    with pytest.raises(oa.OwnerAuthError):                      # a rotate token is not accepted by verify()
        v.verify(tok, "keys.rotate", {"new_keyset_hash": h})


def test_revocation_is_immediate_and_needs_no_signature(env):
    sf, cfg, (k1, e1), (k2, e2) = env
    _write(cfg, [e1, e2])
    v = oa.OwnerVerifier(cfg, sf)
    _ok(v, k1, "owner-1")
    _write(cfg, [e1, {**e2, "revoked": True}])                  # compromised key revoked
    with pytest.raises(oa.OwnerAuthError, match="unknown or revoked"):
        _ok(v, k2, "owner-2")
    _ok(v, k1, "owner-1")
    with sf() as s:
        assert [p.method for p in oa.OwnerVerifier._pins(s)] == ["FIRST_USE", "REVOCATION"]
    _write(cfg, [e1, e2])                                       # un-revoking is a privilege increase
    with pytest.raises(oa.OwnerAuthError, match="without a signed rotation"):
        _ok(v, k1, "owner-1")


def test_recovery_waits_72h_and_disables_owner_actions_meanwhile(env):
    sf, cfg, (k1, e1), (k2, e2) = env
    v = oa.OwnerVerifier(cfg, sf)
    _ok(v, k1, "owner-1")
    _write(cfg, [e2])                                           # owner-1 lost; new key installed on the server
    with pytest.raises(oa.OwnerAuthError):
        v.recover(delay=timedelta(hours=1))                     # delay cannot be shortened
    row = v.recover()
    now = datetime.now(UTC)
    scope = {"scope": "paper:x"}
    with pytest.raises(oa.OwnerAuthError, match="recovery pending"):
        v.verify(oa.sign_authorization(k2, "owner-2", "kill_switch.release", scope), "kill_switch.release", scope)
    later = row.effective_at + timedelta(minutes=1)
    tok = oa.sign_authorization(k2, "owner-2", "kill_switch.release", scope, now=later - timedelta(minutes=1))
    assert v.verify(tok, "kill_switch.release", scope, now=later).key_id == "owner-2"
    assert later - now >= oa.RECOVERY_DELAY - timedelta(minutes=1)


def test_concurrent_use_of_one_token_succeeds_exactly_once(env):
    sf, cfg, (k1, e1), _ = env
    v = oa.OwnerVerifier(cfg, sf)
    scope = {"scope": "paper:x"}
    tok = oa.sign_authorization(k1, "owner-1", "kill_switch.release", scope)
    results = []

    def go():
        try:
            v.verify(tok, "kill_switch.release", scope)
            results.append("ok")
        except Exception as exc:  # noqa: BLE001 - count refusals (replay or SQLite lock)
            results.append(type(exc).__name__)
    ts = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count("ok") == 1


def test_expiry_scope_and_lifetime_limits(env):
    sf, cfg, (k1, _), _ = env
    v = oa.OwnerVerifier(cfg, sf)
    scope = {"scope": "paper:x"}
    past = datetime.now(UTC) - timedelta(hours=3)
    with pytest.raises(oa.OwnerAuthError, match="expired"):
        v.verify(oa.sign_authorization(k1, "owner-1", "kill_switch.release", scope, now=past),
                 "kill_switch.release", scope)
    with pytest.raises(oa.OwnerAuthError, match="scope"):
        v.verify(oa.sign_authorization(k1, "owner-1", "kill_switch.release", {"scope": "paper:y"}),
                 "kill_switch.release", scope)
    tok = oa.sign_authorization(k1, "owner-1", "kill_switch.release", scope, ttl=timedelta(days=30))
    assert v.verify(tok, "kill_switch.release", scope).expires_at - datetime.now(UTC) <= oa.MAX_TOKEN_LIFETIME


def test_runtime_code_never_references_a_private_key_path():
    """The runtime/agents/sandbox only verify; signing helpers are used by the owner CLI alone."""
    offenders = []
    for p in (REPO / "src" / "aiq").rglob("*.py"):
        if p.name in ("owner_auth.py", "cli.py"):
            continue
        t = p.read_text()
        if "sign_authorization" in t or "load_private_key" in t or "owner_ed25519" in t:
            offenders.append(str(p.relative_to(REPO)))
    assert offenders == []
