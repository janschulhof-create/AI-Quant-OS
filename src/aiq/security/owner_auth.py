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

No keys configured (the repository default) means NO owner-only operation can be performed (fail closed)."""
from __future__ import annotations

import base64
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
from sqlalchemy import DateTime, String, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, utcnow

MAX_TOKEN_LIFETIME = timedelta(days=7)
CLOCK_SKEW = timedelta(minutes=5)

# Actions that require a signed owner authorisation. Anything else is not an owner action.
OWNER_ACTIONS = frozenset({
    "autonomy.authorize",          # §26 Full Autonomy Mode authorisation for one mandate binding
    "live.authorize",              # live authorisation of one exact strategy version (Phase 7)
    "lifecycle.owner_transition",  # owner-only lifecycle transitions (LIVE_APPROVED, ACTIVE)
    "kill_switch.release",         # release the paper kill switch
    "kill_switch.cancel_all_protective",   # exceptional cancel-all that also removes protective stops
    "ml.activate_production",      # activate an ML model for a production (non-research) consumer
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


@event.listens_for(OwnerNonceRow, "before_update")
@event.listens_for(OwnerNonceRow, "before_delete")
def _nonce_append_only(*_):
    raise PermissionError("owner authorisation nonces are append-only")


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
def generate_keypair(out: Path, key_id: str, forbidden_roots: list[Path] | None = None) -> dict:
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
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pem)
    pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return {"key_id": key_id, "public_key": _b64(pub)}


def sign_authorization(private_key: Ed25519PrivateKey | Path, key_id: str, action: str, scope: dict,
                       ttl: timedelta = timedelta(hours=1), now: datetime | None = None) -> str:
    if action not in OWNER_ACTIONS:
        raise OwnerAuthError(f"unknown owner action {action!r}")
    if isinstance(private_key, (str, Path)):
        private_key = serialization.load_pem_private_key(Path(private_key).expanduser().read_bytes(), None)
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
            Base.metadata.create_all(sf.kw["bind"], tables=[OwnerNonceRow.__table__])

    def public_keys(self) -> dict[str, Ed25519PublicKey]:
        p = self.config_dir / "owner_keys.yaml"
        if not p.exists():
            return {}
        doc = yaml.safe_load(p.read_text()) or {}
        out = {}
        for k in doc.get("keys") or []:
            if k.get("revoked"):
                continue
            out[str(k["key_id"])] = Ed25519PublicKey.from_public_bytes(_unb64(k["public_key"]))
        return out

    def verify(self, token: str, action: str, scope: dict, *, consume: bool = True,
               session: Session | None = None, now: datetime | None = None) -> VerifiedAuthorization:
        """Verify signature, key, action, exact scope, validity window and (if `consume`) single use.
        With `session` the nonce is consumed inside the caller's transaction, so a failed operation does not burn
        the token and a successful one cannot be replayed."""
        if action not in OWNER_ACTIONS:
            raise OwnerAuthError(f"{action!r} is not an owner action")
        try:
            doc = json.loads(token)
            payload, sig = doc["payload"], _unb64(doc["signature"])
        except (ValueError, KeyError, TypeError) as exc:
            raise OwnerAuthError(f"malformed owner authorisation: {exc}") from None
        keys = self.public_keys()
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
        now = now or datetime.now(UTC)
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
        if consume:
            self._consume(nonce, action, payload["key_id"], session)
        return VerifiedAuthorization(action, payload["scope"], payload["key_id"], nonce, issued, expires)

    def _consume(self, nonce: str, action: str, key_id: str, session: Session | None) -> None:
        if session is not None:
            if session.get(OwnerNonceRow, nonce) is not None:
                raise OwnerAuthError("owner authorisation already used (replay)")
            session.add(OwnerNonceRow(nonce=nonce, action=action, key_id=key_id))
            session.flush()
            return
        if self.sf is None:
            raise OwnerAuthError("no database to record single use of the authorisation")
        try:
            with self.sf.begin() as s:
                s.add(OwnerNonceRow(nonce=nonce, action=action, key_id=key_id))
        except IntegrityError:
            raise OwnerAuthError("owner authorisation already used (replay)") from None
