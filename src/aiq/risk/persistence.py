"""Durable kill switch: the mode survives restarts and every change is an append-only event.

Same rules as `KillSwitch`: anyone may engage, only the owner may release. An automated (non-owner) engage never
LOWERS the mode another process set (e.g. HALT_NEW_ORDERS after the owner engaged FLATTEN): the check and the append
happen atomically under a database row lock."""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, Integer, String, Text, event, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, utcnow
from .engine import KillSwitch, Mode

SEVERITY = {Mode.NORMAL: 0, Mode.HALT_NEW_ORDERS: 1, Mode.FLATTEN: 2, Mode.CANCEL_AND_HALT: 3}


class KillSwitchEventRow(Base):
    __tablename__ = "kill_switch_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(64), index=True)     # account / environment
    mode: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


@event.listens_for(KillSwitchEventRow, "before_update")
@event.listens_for(KillSwitchEventRow, "before_delete")
def _append_only(*_):
    raise PermissionError("kill switch log is append-only")


class PersistentKillSwitch(KillSwitch):
    def __init__(self, sf: sessionmaker[Session], scope: str, verifier=None):
        super().__init__()
        self.sf, self.scope = sf, scope
        self.verifier = verifier          # security.owner_auth.OwnerVerifier; release needs a signed owner token
        self.refresh()

    def refresh(self, session: Session | None = None) -> Mode:
        """Re-read the durable mode (another process, e.g. the CLI, may have engaged the switch). Pass `session` to
        read inside the caller's transaction (no second pooled connection while a lock is held)."""
        q = select(KillSwitchEventRow).where(KillSwitchEventRow.scope == self.scope).order_by(
            KillSwitchEventRow.id.desc()).limit(1)
        if session is not None:
            last = session.scalar(q)
        else:
            with self.sf() as s:
                last = s.scalar(q)
        self.mode = Mode(last.mode) if last else Mode.NORMAL
        return self.mode

    def _log(self, mode: Mode, actor: str, reason: str) -> None:
        with self.sf.begin() as s:
            s.add(KillSwitchEventRow(scope=self.scope, mode=mode.value, actor=actor, reason=reason,
                                     ts=datetime.now(UTC)))

    def engage(self, mode: Mode, actor: str, reason: str) -> None:
        from ..execution.locks import lock
        if mode is Mode.NORMAL:
            raise ValueError("use release() to return to NORMAL")
        with self.sf.begin() as s:
            lock(s, f"kill:{self.scope}")
            last = s.scalar(select(KillSwitchEventRow).where(KillSwitchEventRow.scope == self.scope)
                            .order_by(KillSwitchEventRow.id.desc()))
            current = Mode(last.mode) if last else Mode.NORMAL
            if actor != "owner" and SEVERITY[current] > SEVERITY[mode]:
                self.mode = current   # never downgrade a stronger mode set elsewhere
                return
            s.add(KillSwitchEventRow(scope=self.scope, mode=mode.value, actor=actor, reason=reason,
                                     ts=datetime.now(UTC)))
        super().engage(mode, actor, reason)

    def release(self, actor: str, reason: str, owner_token: str | None = None) -> None:
        """Owner only, PROVEN by an Ed25519-signed token for action `kill_switch.release` and this scope. The actor
        string alone is a claim, not proof."""
        if actor != "owner":
            raise PermissionError("only the owner may release the kill switch")
        if self.verifier is None or owner_token is None:
            raise PermissionError("releasing the kill switch requires a signed owner authorisation")
        with self.sf.begin() as s:
            self.verifier.verify(owner_token, "kill_switch.release", {"scope": self.scope}, session=s)
            s.add(KillSwitchEventRow(scope=self.scope, mode=Mode.NORMAL.value, actor=actor, reason=reason,
                                     ts=datetime.now(UTC)))
        super().release(actor, reason)          # in-memory mode changes only after the verified release committed

    def events(self) -> list[dict]:
        with self.sf() as s:
            return [{"ts": str(r.ts), "mode": r.mode, "actor": r.actor, "reason": r.reason}
                    for r in s.scalars(select(KillSwitchEventRow).where(KillSwitchEventRow.scope == self.scope)
                                       .order_by(KillSwitchEventRow.id))]
