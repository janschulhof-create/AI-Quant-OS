"""Dashboard/API authentication, role-based access control and audit log.

- Users (`api_users`): username, role, scrypt password hash, active flag. Created with `aiq user add` (interactive
  password prompt); there is no default account and no sign-up endpoint.
- Sessions (`api_sessions`): random bearer tokens (256 bit); only their SHA-256 is stored; 12 h lifetime;
  revocable (logout, user disable).
- Roles (ordered): viewer < operator < admin.
    viewer   read every dashboard module
    operator + risk-reducing actions (engage the kill switch)
    admin    + user management, audit log export
  No role can enable live trading, Full Autonomy Mode, raise a limit or release the kill switch on its own:
  owner-only operations still require an Ed25519 owner-signed token (security/owner_auth.py). RBAC is an
  additional gate, never a substitute.
- Audit (`api_audit`): every login attempt and every state-changing request, hash-chained and append-only.
- Brute force: 5 failed logins per username within 15 min lock that username for 15 min (counted from the audit
  log, so the limit survives restarts and is shared by all API workers).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from enum import IntEnum

from sqlalchemy import JSON, Boolean, DateTime, Index, Integer, String, event, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, install_append_only, utcnow

SESSION_TTL = timedelta(hours=12)
LOCKOUT_FAILURES = 5
LOCKOUT_WINDOW = timedelta(minutes=15)
MIN_PASSWORD_LEN = 12
GENESIS = "0" * 64
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}


class Role(IntEnum):
    viewer = 1
    operator = 2
    admin = 3


class ApiUserRow(Base):
    __tablename__ = "api_users"
    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    role: Mapped[str] = mapped_column(String(16))
    password_hash: Mapped[str] = mapped_column(String(256))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), default="cli")


class ApiSessionRow(Base):
    __tablename__ = "api_sessions"
    token_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class ApiAuditRow(Base):
    __tablename__ = "api_audit"
    __table_args__ = (Index("uq_api_audit_prev_hash", "prev_hash", unique=True),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    username: Mapped[str] = mapped_column(String(64), index=True)
    action: Mapped[str] = mapped_column(String(64), index=True)
    outcome: Mapped[str] = mapped_column(String(16))          # ok | denied | failed
    detail: Mapped[dict] = mapped_column(JSON)
    prev_hash: Mapped[str] = mapped_column(String(64))
    record_hash: Mapped[str] = mapped_column(String(64))


@event.listens_for(ApiAuditRow, "before_update")
@event.listens_for(ApiAuditRow, "before_delete")
def _audit_append_only(*_):
    raise PermissionError("api audit log is append-only")


class AuthError(PermissionError):
    pass


class RateLimited(Exception):
    pass


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(got.hex(), dk)
    except (ValueError, TypeError):
        return False


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _record_hash(prev: str, ts: datetime, username: str, action: str, outcome: str, detail: dict) -> str:
    body = json.dumps({"prev": prev, "ts": ts.isoformat(), "u": username, "a": action, "o": outcome, "d": detail},
                      sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


_DUMMY_HASH: str | None = None


def _dummy_hash() -> str:
    """A fixed scrypt hash for unknown/disabled users, so every login costs exactly one scrypt (no enumeration by
    timing)."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_urlsafe(24))
    return _DUMMY_HASH


def _valid_username(username: str) -> bool:
    return bool(username) and len(username) <= 64 and username.replace("-", "").replace("_", "").isalnum()


class ClientThrottle:
    """Per-client login attempt limit (in-process sliding window) on top of the per-username lockout, so one client
    cannot try passwords against many usernames. Behind a reverse proxy the client is the proxy unless the proxy's
    address is trusted for forwarded headers (docs/DASHBOARD_GUIDE.md)."""

    def __init__(self, limit: int = 30, window: timedelta = timedelta(minutes=5)):
        self.limit, self.window = limit, window
        self.hits: dict[str, list[datetime]] = {}

    def allow(self, client: str, now: datetime) -> bool:
        q = [t for t in self.hits.get(client, []) if t > now - self.window]
        if len(q) >= self.limit:
            self.hits[client] = q
            return False
        q.append(now)
        self.hits[client] = q
        if len(self.hits) > 10_000:                       # bounded memory
            self.hits = {k: v for k, v in self.hits.items() if v and v[-1] > now - self.window}
        return True


def verify_audit_chain(sf: sessionmaker[Session]) -> tuple[bool, int]:
    """Recompute the dashboard audit hash chain. Read-only (no table creation): usable on a restored copy."""
    prev, n = GENESIS, 0
    with sf() as s:
        for r in s.scalars(select(ApiAuditRow).order_by(ApiAuditRow.id)):
            if r.prev_hash != prev or r.record_hash != _record_hash(prev, _aware(r.ts), r.username, r.action,
                                                                   r.outcome, r.detail):
                return False, n
            prev, n = r.record_hash, n + 1
    return True, n


class AuthService:
    def __init__(self, sf: sessionmaker[Session], clock=lambda: datetime.now(UTC)):
        self.sf, self.clock = sf, clock
        self.throttle = ClientThrottle()
        from ..execution.locks import NamedLockRow
        bind = sf.kw["bind"]
        Base.metadata.create_all(bind, tables=[ApiUserRow.__table__, ApiSessionRow.__table__, ApiAuditRow.__table__,
                                               NamedLockRow.__table__])
        install_append_only(bind, ["api_audit"])

    # ---- users ---------------------------------------------------------------------------------------------------
    @staticmethod
    def _check_password(password: str) -> None:
        if len(password) < MIN_PASSWORD_LEN:
            raise ValueError(f"password must have at least {MIN_PASSWORD_LEN} characters")
        if len(password) > 1024:
            raise ValueError("password too long")

    def add_user(self, username: str, role: str, password: str, created_by: str = "cli") -> None:
        if role not in Role.__members__:
            raise ValueError(f"role must be one of {list(Role.__members__)}")
        self._check_password(password)
        if not _valid_username(username):
            raise ValueError("username: 1-64 letters, digits, - or _")
        with self.sf.begin() as s:
            if s.get(ApiUserRow, username) is not None:
                raise ValueError(f"user {username} exists")
            s.add(ApiUserRow(username=username, role=role, password_hash=hash_password(password),
                             created_by=created_by))
            self.audit(created_by, "user.add", "ok", {"user": username, "role": role}, session=s)

    def _revoke(self, s: Session, username: str) -> int:
        n = 0
        for row in s.scalars(select(ApiSessionRow).where(ApiSessionRow.username == username,
                                                         ApiSessionRow.revoked.is_(False))):
            row.revoked = True
            n += 1
        return n

    def set_active(self, username: str, active: bool, actor: str) -> None:
        with self.sf.begin() as s:
            u = s.get(ApiUserRow, username)
            if u is None:
                raise ValueError(f"unknown user {username}")
            u.active = active
            n = self._revoke(s, username) if not active else 0
            self.audit(actor, "user.enable" if active else "user.disable", "ok",
                       {"user": username, "sessions_revoked": n}, session=s)

    def set_role(self, username: str, role: str, actor: str) -> None:
        """Role change; all sessions of the user are revoked (they sign in again with the new role)."""
        if role not in Role.__members__:
            raise ValueError(f"role must be one of {list(Role.__members__)}")
        with self.sf.begin() as s:
            u = s.get(ApiUserRow, username)
            if u is None:
                raise ValueError(f"unknown user {username}")
            old, u.role = u.role, role
            n = self._revoke(s, username)
            self.audit(actor, "user.role", "ok", {"user": username, "from": old, "to": role, "sessions_revoked": n},
                       session=s)

    def set_password(self, username: str, password: str, actor: str) -> None:
        """Password change/reset; every existing session of the user is revoked immediately."""
        self._check_password(password)
        with self.sf.begin() as s:
            u = s.get(ApiUserRow, username)
            if u is None:
                raise ValueError(f"unknown user {username}")
            u.password_hash = hash_password(password)
            n = self._revoke(s, username)
            self.audit(actor, "user.password", "ok", {"user": username, "sessions_revoked": n}, session=s)

    def users(self) -> list[dict]:
        with self.sf() as s:
            return [{"username": u.username, "role": u.role, "active": u.active, "created_at": u.created_at,
                     "created_by": u.created_by} for u in s.scalars(select(ApiUserRow).order_by(ApiUserRow.username))]

    # ---- sessions ------------------------------------------------------------------------------------------------
    def _recent_failures(self, s: Session, username: str, now: datetime) -> int:
        return int(s.scalar(select(func.count()).select_from(ApiAuditRow).where(
            ApiAuditRow.username == username, ApiAuditRow.action == "login", ApiAuditRow.outcome == "failed",
            ApiAuditRow.ts >= now - LOCKOUT_WINDOW)) or 0)

    def login(self, username: str, password: str, client: str = "") -> dict:
        """Check lockout, verify and record the attempt in ONE transaction under a global login lock, so concurrent
        attempts cannot exceed the lockout limit. Unknown, disabled and wrong-password logins are indistinguishable
        (same message, same single scrypt cost)."""
        from ..execution.locks import lock
        now = self.clock()
        name = username[:64]
        if not self.throttle.allow(client or "-", now):
            raise RateLimited("too many login attempts; try again later")   # not audited: no audit-log flooding
        with self.sf.begin() as s:
            lock(s, "api_login")
            if self._recent_failures(s, name, now) >= LOCKOUT_FAILURES:
                self.audit(name, "login", "denied", {"reason": "locked", "client": client}, session=s)
                locked = True
            else:
                locked = False
                u = s.get(ApiUserRow, name) if _valid_username(name) else None
                usable = u is not None and u.active
                ok = verify_password(password, u.password_hash if usable else _dummy_hash()) and usable
                if not ok:
                    self.audit(name, "login", "failed", {"client": client}, session=s)
                else:
                    token = secrets.token_urlsafe(32)
                    s.add(ApiSessionRow(token_sha256=_sha(token), username=name, expires_at=now + SESSION_TTL))
                    self.audit(name, "login", "ok", {"client": client}, session=s)
                    role = u.role
        if locked:
            raise AuthError("too many failed logins; try again later")
        if not ok:
            raise AuthError("invalid credentials")
        return {"token": token, "username": name, "role": role, "expires_at": (now + SESSION_TTL).isoformat()}

    def resolve(self, token: str) -> dict:
        now = self.clock()
        if not token or len(token) > 256:
            raise AuthError("invalid or expired session")
        with self.sf() as s:
            row = s.get(ApiSessionRow, _sha(token))
            if row is None or row.revoked or _aware(row.expires_at) <= now:
                raise AuthError("invalid or expired session")
            u = s.get(ApiUserRow, row.username)
            if u is None or not u.active:
                raise AuthError("invalid or expired session")
            return {"username": u.username, "role": u.role, "expires_at": _aware(row.expires_at).isoformat()}

    def logout(self, token: str) -> None:
        with self.sf.begin() as s:
            row = s.get(ApiSessionRow, _sha(token))
            if row is not None and not row.revoked:
                row.revoked = True
                self.audit(row.username, "logout", "ok", {}, session=s)

    # ---- audit ---------------------------------------------------------------------------------------------------
    def audit(self, username: str, action: str, outcome: str, detail: dict, session: Session | None = None) -> None:
        from ..execution.locks import lock

        def write(s: Session) -> None:
            lock(s, "api_audit")
            last = s.scalar(select(ApiAuditRow).order_by(ApiAuditRow.id.desc()).limit(1))
            prev = last.record_hash if last else GENESIS
            ts = self.clock()
            clean = json.loads(json.dumps(detail, default=str))
            s.add(ApiAuditRow(ts=ts, username=username[:64], action=action[:64], outcome=outcome, detail=clean,
                              prev_hash=prev, record_hash=_record_hash(prev, ts, username[:64], action[:64],
                                                                      outcome, clean)))
        if session is not None:
            write(session)
        else:
            with self.sf.begin() as s:
                write(s)

    def audit_log(self, limit: int = 200) -> list[dict]:
        with self.sf() as s:
            return [{"id": r.id, "ts": r.ts, "username": r.username, "action": r.action, "outcome": r.outcome,
                     "detail": r.detail} for r in s.scalars(select(ApiAuditRow).order_by(ApiAuditRow.id.desc())
                                                            .limit(limit))]

    def verify_audit(self) -> tuple[bool, int]:
        return verify_audit_chain(self.sf)
