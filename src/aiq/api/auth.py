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


class AuthService:
    def __init__(self, sf: sessionmaker[Session], clock=lambda: datetime.now(UTC)):
        self.sf, self.clock = sf, clock
        from ..execution.locks import NamedLockRow
        bind = sf.kw["bind"]
        Base.metadata.create_all(bind, tables=[ApiUserRow.__table__, ApiSessionRow.__table__, ApiAuditRow.__table__,
                                               NamedLockRow.__table__])
        install_append_only(bind, ["api_audit"])

    # ---- users ---------------------------------------------------------------------------------------------------
    def add_user(self, username: str, role: str, password: str, created_by: str = "cli") -> None:
        if role not in Role.__members__:
            raise ValueError(f"role must be one of {list(Role.__members__)}")
        if len(password) < MIN_PASSWORD_LEN:
            raise ValueError(f"password must have at least {MIN_PASSWORD_LEN} characters")
        if not username or len(username) > 64 or not username.replace("-", "").replace("_", "").isalnum():
            raise ValueError("username: 1-64 letters, digits, - or _")
        with self.sf.begin() as s:
            if s.get(ApiUserRow, username) is not None:
                raise ValueError(f"user {username} exists")
            s.add(ApiUserRow(username=username, role=role, password_hash=hash_password(password),
                             created_by=created_by))
        self.audit(created_by, "user.add", "ok", {"user": username, "role": role})

    def set_active(self, username: str, active: bool, actor: str) -> None:
        with self.sf.begin() as s:
            u = s.get(ApiUserRow, username)
            if u is None:
                raise ValueError(f"unknown user {username}")
            u.active = active
            if not active:
                for row in s.scalars(select(ApiSessionRow).where(ApiSessionRow.username == username)):
                    row.revoked = True
        self.audit(actor, "user.enable" if active else "user.disable", "ok", {"user": username})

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
        now = self.clock()
        with self.sf() as s:
            if self._recent_failures(s, username, now) >= LOCKOUT_FAILURES:
                self.audit(username, "login", "denied", {"reason": "locked", "client": client})
                raise AuthError("too many failed logins; try again later")
            u = s.get(ApiUserRow, username)
            # always run a scrypt computation so that unknown users take as long as known ones
            ok = verify_password(password, u.password_hash if u else hash_password("x" * MIN_PASSWORD_LEN))
        if u is None or not u.active or not ok:
            self.audit(username, "login", "failed", {"client": client})
            raise AuthError("invalid credentials")
        token = secrets.token_urlsafe(32)
        with self.sf.begin() as s:
            s.add(ApiSessionRow(token_sha256=_sha(token), username=username, expires_at=now + SESSION_TTL))
        self.audit(username, "login", "ok", {"client": client})
        return {"token": token, "username": username, "role": u.role, "expires_at": (now + SESSION_TTL).isoformat()}

    def resolve(self, token: str) -> dict:
        now = self.clock()
        with self.sf() as s:
            row = s.get(ApiSessionRow, _sha(token))
            if row is None or row.revoked or _aware(row.expires_at) <= now:
                raise AuthError("invalid or expired session")
            u = s.get(ApiUserRow, row.username)
            if u is None or not u.active:
                raise AuthError("user disabled")
            return {"username": u.username, "role": u.role}

    def logout(self, token: str) -> None:
        with self.sf.begin() as s:
            row = s.get(ApiSessionRow, _sha(token))
            if row is not None:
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
        prev, n = GENESIS, 0
        with self.sf() as s:
            for r in s.scalars(select(ApiAuditRow).order_by(ApiAuditRow.id)):
                if r.prev_hash != prev or r.record_hash != _record_hash(prev, _aware(r.ts), r.username, r.action,
                                                                       r.outcome, r.detail):
                    return False, n
                prev, n = r.record_hash, n + 1
        return True, n
