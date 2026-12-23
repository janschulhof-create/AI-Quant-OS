"""Owner authentication: Ed25519-signed, single-use, scoped, expiring owner authorisations.

Trust boundary (docs/SECURITY.md, "Owner authorisation boundary"):
- Only the holder of an owner PRIVATE key can produce an authorisation. The private key is generated and kept on the
  owner's own machine (`aiq owner keygen`), never in the repository, the runtime container, the database, an LLM
  prompt or the sandbox. The platform only holds PUBLIC keys (`config/owner_keys.yaml`, mounted read-only).
- A CLI flag (`--i-am-the-owner`) or an in-process `Actor.OWNER` value is NOT proof of identity: every owner-only
  operation verifies a signed token whose payload names the exact action and scope (e.g. the strategy version, the
  mandate hash) it authorises. A token for another action, another scope, an expired token, a token signed by an
  unknown key or a replayed token (nonce already consumed) is refused.
- Research agents and AI-generated strategy code cannot assume the owner role: they never see a private key, the
  sandbox has no network and no access to the key file, and there is no code path that accepts an unsigned owner
  claim for an owner-only operation.

No keys configured (the repository default) means NO owner-only operation can be performed (fail closed).

Key-set pinning (protection against unauthorised key replacement): the first time a database verifies an owner
authorisation it pins the configured key set (trust on first use, append-only `owner_keyset_pins`). Afterwards a
changed `owner_keys.yaml` is honoured only if
- the new key set is a strict subset of the pinned one (revocation only reduces privilege), or
- the change is authorised by a `keys.rotate` token signed by a key of the PINNED set (`aiq owner rotate`), or
- a server-side recovery (`aiq owner recover`, for a lost key) has waited RECOVERY_DELAY.
Until then every owner-only operation fails closed. Private keys can be passphrase-encrypted (`--encrypt`)."""
from __future__ import annotations

import base64
import getpass
import hashlib
import json
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from sqlalchemy import JSON, DateTime, Integer, String, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, utcnow

MAX_TOKEN_LIFETIME = timedelta(days=7)
RECOVERY_DELAY = timedelta(hours=72)    # cooling-off period before a server-side key recovery takes effect
CLOCK_SKEW = timedelta(minutes=5)

# Actions that require a signed owner authorisation. Anything else is not an owner action.
OWNER_ACTIONS = frozenset({
    "autonomy.authorize",          # §26 Full Autonomy Mode authorisation for one mandate binding
    "live.authorize",              # live authorisation of one exact strategy version (Phase 7)
    "lifecycle.owner_transition",  # owner-only lifecycle transitions (live path, reinstatement)
    "kill_switch.release",         # release the paper kill switch
    "kill_switch.cancel_all_protective",   # exceptional cancel-all that also removes protective stops
    "ml.activate_production",      # activate an ML model for a production (non-research) consumer
    "keys.rotate",                 # replace / add owner public keys (signed by a key of the pinned set)
})


class OwnerAuthError(PermissionError):
    pass


class OwnerNonceRow(Base):
    """Consumed authorisation nonces (single use). Append-only."""
    __tablename__ = "owner_authorization_nonces"
    nonce: Mapped[str] = mapped_column(String(64), primary_key=True)
    action: Mapped[str] = mapped_column(String(64))
    key_id: Mapped[str] = mapped_column(String(64))
    consumed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OwnerKeysetPinRow(Base):
    """Pinned owner key sets (append-only). The latest pin whose effective_at has passed is authoritative."""
    __tablename__ = "owner_keyset_pins"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    keyset_hash: Mapped[str] = mapped_column(String(64))
    keys: Mapped[dict] = mapped_column(JSON)          # key_id -> base64 public key (public data only)
    method: Mapped[str] = mapped_column(String(16))   # FIRST_USE | REVOCATION | ROTATION | RECOVERY
    authorized_by: Mapped[str] = mapped_column(String(64))
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # at most one FIRST_USE pin per database (concurrent first verifications cannot both pin)
    first_use_guard: Mapped[str | None] = mapped_column(String(8), unique=True, nullable=True)


@event.listens_for(OwnerNonceRow, "before_update")
@event.listens_for(OwnerNonceRow, "before_delete")
@event.listens_for(OwnerKeysetPinRow, "before_update")
@event.listens_for(OwnerKeysetPinRow, "before_delete")
def _nonce_append_only(*_):
    raise PermissionError("owner authorisation records are append-only")


def canonical(o) -> bytes:
    return json.dumps(o, sort_keys=True, separators=(",", ":"), default=str).encode()


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _unb64(s: str) -> bytes:
    return base64.b64decode(s.encode(), validate=True)


@dataclass(frozen=True)
class VerifiedAuthorization:
    action: str
    scope: dict
    key_id: str
    nonce: str
    issued_at: datetime
    expires_at: datetime


# ---- owner side (runs on the owner's machine) -----------------------------------------------------------------
def keyset_hash(keys: dict[str, str]) -> str:
    """Hash of an owner key set {key_id: base64 public key}."""
    return hashlib.sha256(canonical(sorted(keys.items()))).hexdigest()


def public_key_fingerprint(public_key_b64: str) -> str:
    return hashlib.sha256(_unb64(public_key_b64)).hexdigest()[:16]


def load_private_key(path: Path, passphrase: bytes | None = None) -> Ed25519PrivateKey:
    """Load the owner's private key; an encrypted key asks for its passphrase interactively (never via env/argv)."""
    data = Path(path).expanduser().read_bytes()
    try:
        key = serialization.load_pem_private_key(data, passphrase)
    except TypeError:   # encrypted key and no passphrase given
        key = serialization.load_pem_private_key(data, getpass.getpass("Owner key passphrase: ").encode())
    if not isinstance(key, Ed25519PrivateKey):
        raise OwnerAuthError("owner key is not an Ed25519 private key")
    return key


def _write_private(out: Path, key: Ed25519PrivateKey, passphrase: bytes | None) -> None:
    enc = (serialization.BestAvailableEncryption(passphrase) if passphrase
           else serialization.NoEncryption())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, enc)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pem)


def protect_private_key(src: Path, out: Path, passphrase: bytes) -> dict:
    """Write a passphrase-encrypted copy of an existing (unencrypted) owner key to a NEW file `out` (the owner
    deletes the old file after checking the copy). Returns the public-key entry (unchanged key)."""
    if not passphrase:
        raise OwnerAuthError("empty passphrase")
    key = load_private_key(src)
    out = Path(out).expanduser().resolve()
    if out.exists():
        raise OwnerAuthError(f"{out} exists; refusing to overwrite a key")
    _write_private(out, key, passphrase)
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return {"public_key": _b64(pub), "fingerprint": hashlib.sha256(pub).hexdigest()[:16]}


def generate_keypair(out: Path, key_id: str, forbidden_roots: list[Path] | None = None,
                     passphrase: bytes | None = None) -> dict:
    """Write a new private key (PEM, 0600) to `out` and return the public-key entry for config/owner_keys.yaml.
    Refuses to write inside the repository or any other forbidden root (the runtime must never hold it)."""
    out = Path(out).expanduser().resolve()
    for root in forbidden_roots or []:
        root = Path(root).resolve()
        if out == root or root in out.parents:
            raise OwnerAuthError(f"refusing to write an owner private key inside {root}")
    if out.exists():
        raise OwnerAuthError(f"{out} exists; refusing to overwrite a key")
    key = Ed25519PrivateKey.generate()
    _write_private(out, key, passphrase)
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return {"key_id": key_id, "public_key": _b64(pub)}


def sign_authorization(private_key: Ed25519PrivateKey | Path, key_id: str, action: str, scope: dict,
                       ttl: timedelta = timedelta(hours=1), now: datetime | None = None) -> str:
    if action not in OWNER_ACTIONS:
        raise OwnerAuthError(f"unknown owner action {action!r}")
    if isinstance(private_key, (str, Path)):
        private_key = load_private_key(Path(private_key))
    now = now or datetime.now(UTC)
    payload = {"v": 1, "action": action, "scope": scope, "key_id": key_id, "nonce": secrets.token_hex(16),
               "issued_at": now.isoformat(), "expires_at": (now + min(ttl, MAX_TOKEN_LIFETIME)).isoformat()}
    sig = private_key.sign(canonical(payload))
    return json.dumps({"payload": payload, "signature": _b64(sig)}, sort_keys=True)


# ---- platform side (verification only; holds public keys) -------------------------------------------------------
class OwnerVerifier:
    def __init__(self, config_dir: Path, sf: sessionmaker[Session] | None = None):
        self.config_dir, self.sf = Path(config_dir), sf
        if sf is not None:
            Base.metadata.create_all(sf.kw["bind"], tables=[OwnerNonceRow.__table__, OwnerKeysetPinRow.__table__])

    def configured_keys(self) -> dict[str, str]:
        """Active (non-revoked) configured keys {key_id: base64 public key}."""
        p = self.config_dir / "owner_keys.yaml"
        if not p.exists():
            return {}
        doc = yaml.safe_load(p.read_text()) or {}
        out = {}
        for k in doc.get("keys") or []:
            if k.get("revoked"):
                continue
            pub = str(k["public_key"])
            Ed25519PublicKey.from_public_bytes(_unb64(pub))   # validate
            out[str(k["key_id"])] = pub
        return out

    def public_keys(self) -> dict[str, Ed25519PublicKey]:
        return {kid: Ed25519PublicKey.from_public_bytes(_unb64(pub)) for kid, pub in self.configured_keys().items()}

    # ---- key-set pinning ----------------------------------------------------------------------------------------
    @staticmethod
    def _pins(s: Session) -> list[OwnerKeysetPinRow]:
        return s.query(OwnerKeysetPinRow).order_by(OwnerKeysetPinRow.id).all()

    def pinned(self, s: Session, now: datetime) -> tuple[OwnerKeysetPinRow | None, OwnerKeysetPinRow | None]:
        """(effective pin, pending recovery pin or None)."""
        effective = pending = None
        for p in self._pins(s):
            eff = p.effective_at if p.effective_at.tzinfo else p.effective_at.replace(tzinfo=UTC)
            if eff <= now:
                effective, pending = p, None
            else:
                pending = p
        return effective, pending

    def _check_pin(self, configured: dict[str, str], session: Session | None, now: datetime) -> None:
        if session is None and self.sf is None:
            return      # no database: single use cannot be recorded either, so consume fails closed
        current = keyset_hash(configured)

        def check(s: Session) -> str | None:
            eff, pending = self.pinned(s, now)
            if pending is not None:
                raise OwnerAuthError(f"owner key recovery pending until {pending.effective_at.isoformat()}: "
                                     "owner actions disabled")
            if eff is None:
                return "FIRST_USE"
            if eff.keyset_hash == current:
                return None
            if set(configured.items()) < set(eff.keys.items()):
                return "REVOCATION"
            raise OwnerAuthError("owner key set changed without a signed rotation (`aiq owner rotate`): "
                                 "owner actions disabled")

        def pin(s: Session, method: str) -> None:
            s.add(OwnerKeysetPinRow(keyset_hash=current, keys=dict(configured), method=method,
                                    authorized_by="config" if method == "REVOCATION" else "first-use",
                                    effective_at=now, first_use_guard="first" if method == "FIRST_USE" else None))

        if session is not None:     # inside the caller's transaction (pin commits with the operation)
            method = check(session)
            if method:
                try:
                    with session.begin_nested():
                        pin(session, method)
                except IntegrityError:      # a concurrent first verification pinned first: re-check
                    if check(session):
                        raise OwnerAuthError("owner key set pinning conflict; retry") from None
            return
        with self.sf() as s:
            method = check(s)
        if method:
            try:
                with self.sf.begin() as s:
                    pin(s, method)
            except IntegrityError:          # a concurrent first verification pinned first: re-check
                with self.sf() as s:
                    if check(s):
                        raise OwnerAuthError("owner key set pinning conflict; retry") from None

    def rotate(self, token: str, now: datetime | None = None) -> OwnerKeysetPinRow:
        """Accept the configured key set, authorised by a `keys.rotate` token signed by a PINNED key."""
        if self.sf is None:
            raise OwnerAuthError("key rotation needs the database")
        now = now or datetime.now(UTC)
        configured = self.configured_keys()
        if not configured:
            raise OwnerAuthError("no owner key configured")
        new_hash = keyset_hash(configured)
        with self.sf.begin() as s:
            eff, pending = self.pinned(s, now)
            if eff is None:
                raise OwnerAuthError("no pinned key set yet: the first verification pins the configured keys")
            pinned_keys = {kid: Ed25519PublicKey.from_public_bytes(_unb64(pub)) for kid, pub in eff.keys.items()}
            auth = self._verify_signed(token, "keys.rotate", {"new_keyset_hash": new_hash}, pinned_keys, now)
            self._consume(auth.nonce, "keys.rotate", auth.key_id, s)
            row = OwnerKeysetPinRow(keyset_hash=new_hash, keys=dict(configured), method="ROTATION",
                                    authorized_by=auth.key_id, effective_at=now)
            s.add(row)
        return row

    def recover(self, now: datetime | None = None, delay: timedelta = RECOVERY_DELAY) -> OwnerKeysetPinRow:
        """Server-side recovery when every pinned private key is lost: the configured key set becomes effective
        only after `delay` (owner actions are disabled meanwhile, so a hijack attempt is visible and reversible)."""
        if self.sf is None:
            raise OwnerAuthError("key recovery needs the database")
        if delay < RECOVERY_DELAY:
            raise OwnerAuthError("recovery delay cannot be shortened")
        now = now or datetime.now(UTC)
        configured = self.configured_keys()
        if not configured:
            raise OwnerAuthError("no owner key configured")
        with self.sf.begin() as s:
            row = OwnerKeysetPinRow(keyset_hash=keyset_hash(configured), keys=dict(configured), method="RECOVERY",
                                    authorized_by="server-shell", effective_at=now + delay)
            s.add(row)
        return row

    def verify(self, token: str, action: str, scope: dict, *, consume: bool = True,
               session: Session | None = None, now: datetime | None = None) -> VerifiedAuthorization:
        """Verify signature, key, action, exact scope, validity window and (if `consume`) single use.
        With `session` the nonce is consumed inside the caller's transaction, so a failed operation does not burn
        the token and a successful one cannot be replayed."""
        if action not in OWNER_ACTIONS:
            raise OwnerAuthError(f"{action!r} is not an owner action")
        if action == "keys.rotate":
            raise OwnerAuthError("key rotation is verified against the pinned key set (OwnerVerifier.rotate)")
        now = now or datetime.now(UTC)
        configured = self.configured_keys()
        if not configured:
            raise OwnerAuthError("no owner public key configured (config/owner_keys.yaml): owner actions disabled")
        self._check_pin(configured, session, now)
        auth = self._verify_signed(token, action, scope, self.public_keys(), now)
        if consume:
            self._consume(auth.nonce, action, auth.key_id, session)
        return auth

    def _verify_signed(self, token: str, action: str, scope: dict, keys: dict[str, Ed25519PublicKey],
                       now: datetime) -> VerifiedAuthorization:
        try:
            doc = json.loads(token)
            payload, sig = doc["payload"], _unb64(doc["signature"])
        except (ValueError, KeyError, TypeError) as exc:
            raise OwnerAuthError(f"malformed owner authorisation: {exc}") from None
        if not keys:
            raise OwnerAuthError("no owner public key configured (config/owner_keys.yaml): owner actions disabled")
        key = keys.get(str(payload.get("key_id")))
        if key is None:
            raise OwnerAuthError("owner authorisation signed by an unknown or revoked key")
        try:
            key.verify(sig, canonical(payload))
        except InvalidSignature:
            raise OwnerAuthError("invalid owner signature") from None
        if payload.get("v") != 1 or payload.get("action") != action:
            raise OwnerAuthError(f"authorisation is for {payload.get('action')!r}, not {action!r}")
        if canonical(payload.get("scope")) != canonical(scope):
            raise OwnerAuthError("authorisation scope does not match this operation")
        try:
            issued = datetime.fromisoformat(payload["issued_at"])
            expires = datetime.fromisoformat(payload["expires_at"])
        except (KeyError, ValueError):
            raise OwnerAuthError("authorisation has no valid validity window") from None
        if issued.tzinfo is None or expires.tzinfo is None:
            raise OwnerAuthError("authorisation timestamps must be timezone-aware")
        if issued > now + CLOCK_SKEW:
            raise OwnerAuthError("authorisation issued in the future")
        if expires <= now:
            raise OwnerAuthError("owner authorisation expired")
        if expires - issued > MAX_TOKEN_LIFETIME + CLOCK_SKEW:
            raise OwnerAuthError("authorisation lifetime exceeds the maximum")
        nonce = str(payload.get("nonce", ""))
        if len(nonce) < 16:
            raise OwnerAuthError("authorisation nonce missing")
        return VerifiedAuthorization(action, payload["scope"], payload["key_id"], nonce, issued, expires)

    def _consume(self, nonce: str, action: str, key_id: str, session: Session | None) -> None:
        if session is not None:
            if session.get(OwnerNonceRow, nonce) is not None:
                raise OwnerAuthError("owner authorisation already used (replay)")
            try:
                with session.begin_nested():       # concurrent use of the same token: the loser gets a clean refusal
                    session.add(OwnerNonceRow(nonce=nonce, action=action, key_id=key_id))
            except IntegrityError:
                raise OwnerAuthError("owner authorisation already used (replay)") from None
            return
        if self.sf is None:
            raise OwnerAuthError("no database to record single use of the authorisation")
        try:
            with self.sf.begin() as s:
                s.add(OwnerNonceRow(nonce=nonce, action=action, key_id=key_id))
        except IntegrityError:
            raise OwnerAuthError("owner authorisation already used (replay)") from None
