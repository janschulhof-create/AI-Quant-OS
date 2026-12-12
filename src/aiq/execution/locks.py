"""Named row locks for serialising critical sections across processes (PostgreSQL `SELECT ... FOR UPDATE`).

Every check-then-write sequence that must not interleave (risk authorisation + reservation, venue matching, fill
copying, reconciliation) takes the relevant lock inside its database transaction. On SQLite (tests) the database-wide
write lock serialises writers instead; `FOR UPDATE` is a no-op there."""
from __future__ import annotations

from sqlalchemy import String, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from ..registry.db import Base


class NamedLockRow(Base):
    __tablename__ = "named_locks"
    name: Mapped[str] = mapped_column(String(128), primary_key=True)


def lock(s: Session, name: str) -> None:
    """Acquire an exclusive lock on `name` for the rest of the transaction of `s`."""
    dialect = s.get_bind().dialect.name
    ins = pg_insert if dialect == "postgresql" else sqlite_insert
    s.execute(ins(NamedLockRow).values(name=name).on_conflict_do_nothing(index_elements=["name"]))
    s.execute(select(NamedLockRow).where(NamedLockRow.name == name).with_for_update()).scalar_one()
