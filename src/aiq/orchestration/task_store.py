"""Durable task store: the persistent state of every autonomous workflow.

Properties:
- idempotency keys de-duplicate tasks (re-enqueueing returns the existing task);
- leases with fencing tokens: a worker that lost its lease cannot complete or fail the task;
- expired leases are reclaimed after a crash or restart (restart recovery);
- bounded attempts with exponential backoff, then DEAD (no infinite retry loops);
- bounded spawn depth, preventing runaway agent task chains.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from sqlalchemy import JSON, DateTime, Index, Integer, String, Text, or_, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, _clean, utcnow

MAX_DEPTH = 5


class Status(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    DEAD = "DEAD"          # exhausted attempts or permanent failure
    CANCELLED = "CANCELLED"


class TaskRow(Base):
    __tablename__ = "tasks"
    __table_args__ = (Index("ix_tasks_kind_created_at", "kind", "created_at"),)   # Guardian liveness queries
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(64), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), index=True, default=Status.PENDING.value)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    defers: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    depth: Mapped[int] = mapped_column(Integer, default=0)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LeaseLost(RuntimeError):
    pass


class DepthExceeded(ValueError):
    pass


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)  # SQLite drops tzinfo


class TaskStore:
    def __init__(self, sf: sessionmaker[Session], clock=lambda: datetime.now(UTC)):
        self.sf = sf
        self.clock = clock

    def enqueue(self, kind: str, payload: dict, idempotency_key: str, *, max_attempts: int = 3,
                parent: TaskRow | None = None, not_before: datetime | None = None) -> TaskRow:
        depth = (parent.depth + 1) if parent else 0
        if depth > MAX_DEPTH:
            raise DepthExceeded(f"task chain depth {depth} > {MAX_DEPTH}")
        with self.sf.begin() as s:
            existing = s.scalar(select(TaskRow).where(TaskRow.idempotency_key == idempotency_key))
            if existing is not None:
                return existing
            now = self.clock()
            row = TaskRow(id=str(uuid.uuid4()), kind=kind, idempotency_key=idempotency_key, payload=_clean(payload),
                          max_attempts=max_attempts, depth=depth, parent_id=parent.id if parent else None,
                          not_before=not_before or now, created_at=now, updated_at=now)
            s.add(row)
            return row

    def claim(self, worker: str, kinds: list[str] | None = None, lease_seconds: int = 300,
              limit: int = 1, exclude: set[str] | None = None) -> list[TaskRow]:
        """Claim runnable tasks: PENDING and due, or RUNNING with an expired lease (crash recovery)."""
        now = self.clock()
        out: list[TaskRow] = []
        with self.sf.begin() as s:
            q = select(TaskRow).where(or_(
                (TaskRow.status == Status.PENDING.value) & (TaskRow.not_before <= now),
                (TaskRow.status == Status.RUNNING.value) & (TaskRow.lease_expires_at < now),
            )).order_by(TaskRow.created_at).limit(limit)
            if kinds:
                q = q.where(TaskRow.kind.in_(kinds))
            if exclude:         # still executing in this process although the lease expired: never run it twice
                q = q.where(TaskRow.id.notin_(exclude))
            if s.bind.dialect.name == "postgresql":
                q = q.with_for_update(skip_locked=True)
            for row in s.scalars(q):
                if row.attempts >= row.max_attempts:
                    row.status, row.error = Status.DEAD.value, (row.error or "") + " | attempts exhausted"
                    row.lease_owner = row.lease_token = None
                    row.updated_at = now
                    continue
                row.status = Status.RUNNING.value
                row.attempts += 1
                row.lease_owner = worker
                row.lease_token = str(uuid.uuid4())
                row.lease_expires_at = now + timedelta(seconds=lease_seconds)
                row.updated_at = now
                out.append(row)
        return out

    def _owned(self, s: Session, task_id: str, token: str) -> TaskRow:
        row = s.get(TaskRow, task_id, with_for_update=True)
        if row is None or row.lease_token != token or row.status != Status.RUNNING.value:
            raise LeaseLost(f"task {task_id}: lease no longer held")
        if _aware(row.lease_expires_at) < self.clock():
            raise LeaseLost(f"task {task_id}: lease expired")
        return row

    def heartbeat(self, task_id: str, token: str, lease_seconds: int = 300) -> None:
        with self.sf.begin() as s:
            row = self._owned(s, task_id, token)
            row.lease_expires_at = self.clock() + timedelta(seconds=lease_seconds)

    def complete(self, task_id: str, token: str, result: dict | None = None) -> None:
        with self.sf.begin() as s:
            row = self._owned(s, task_id, token)
            row.status, row.result = Status.SUCCEEDED.value, _clean(result or {})
            row.lease_owner = row.lease_token = None
            row.updated_at = self.clock()

    def fail(self, task_id: str, token: str, error: str, *, permanent: bool = False,
             backoff_base_seconds: int = 30) -> str:
        with self.sf.begin() as s:
            row = self._owned(s, task_id, token)
            from ..agents.credentials import known_secret_values, redact
            row.error = redact(error, known_secret_values())[:4000]     # never persist secrets in task errors
            row.lease_owner = row.lease_token = None
            now = self.clock()
            row.updated_at = now
            if permanent or row.attempts >= row.max_attempts:
                row.status = Status.DEAD.value
            else:
                row.status = Status.PENDING.value
                row.not_before = now + timedelta(seconds=backoff_base_seconds * 2 ** (row.attempts - 1))
            return row.status

    def defer(self, task_id: str, token: str, seconds: int, max_defers: int = 2000) -> str:
        """Re-schedule a task that is waiting on other work. Does not consume an attempt; bounded by max_defers."""
        with self.sf.begin() as s:
            row = self._owned(s, task_id, token)
            row.lease_owner = row.lease_token = None
            now = self.clock()
            row.updated_at = now
            row.defers += 1
            if row.defers > max_defers:
                row.status, row.error = Status.DEAD.value, f"deferred more than {max_defers} times"
            else:
                row.status = Status.PENDING.value
                row.attempts -= 1
                row.not_before = now + timedelta(seconds=seconds)
            return row.status

    def release_owned(self, worker: str) -> int:
        """Restart recovery for a worker id that crashed: its RUNNING tasks become claimable immediately (the
        attempt is already counted). Leases of OTHER workers are left to expire normally."""
        with self.sf.begin() as s:
            rows = list(s.scalars(select(TaskRow).where(TaskRow.status == Status.RUNNING.value,
                                                        TaskRow.lease_owner == worker)))
            for r in rows:
                r.status, r.lease_owner, r.lease_token = Status.PENDING.value, None, None
                r.error = ((r.error or "") + " | recovered after worker restart")[-4000:]
                r.not_before = r.updated_at = self.clock()
            return len(rows)

    def active(self, kinds: list[str], prefix: str | None = None) -> list[TaskRow]:
        with self.sf() as s:
            q = select(TaskRow).where(TaskRow.kind.in_(kinds),
                                      TaskRow.status.in_([Status.PENDING.value, Status.RUNNING.value]))
            if prefix:
                q = q.where(TaskRow.idempotency_key.startswith(prefix))
            return list(s.scalars(q))

    def cancel_pending(self, kinds: list[str] | None = None) -> int:
        with self.sf.begin() as s:
            q = select(TaskRow).where(TaskRow.status == Status.PENDING.value)
            if kinds:
                q = q.where(TaskRow.kind.in_(kinds))
            rows = list(s.scalars(q))
            for r in rows:
                r.status = Status.CANCELLED.value
            return len(rows)

    def get(self, task_id: str) -> TaskRow:
        with self.sf() as s:
            row = s.get(TaskRow, task_id)
            if row is None:
                raise KeyError(task_id)
            return row

    def counts(self) -> dict[str, int]:
        with self.sf() as s:
            out: dict[str, int] = {}
            for r in s.scalars(select(TaskRow)):
                out[r.status] = out.get(r.status, 0) + 1
            return out
