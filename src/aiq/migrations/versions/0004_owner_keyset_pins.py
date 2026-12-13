"""Owner key-set pinning (owner_keyset_pins): protection against unauthorised owner-key replacement.

Revision ID: 0004_owner_keyset_pins
Revises: 0003_adoption_flows
Create Date: 2026-12-13

ADDITIVE ONLY: one new append-only table; no existing record is changed or dropped.
"""
import re

import sqlalchemy as sa
from alembic import op

revision = "0004_owner_keyset_pins"
down_revision = "0003_adoption_flows"
branch_labels = None
depends_on = None

_TRIGGER_SQL = ("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='@T@_append_only') THEN "
                "CREATE TRIGGER @T@_append_only BEFORE UPDATE OR DELETE ON @T@ "
                "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def _trigger_sql(table: str) -> str:
    """Append-only trigger DDL for a code-defined table name (validated identifier, never user input)."""
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", table):
        raise ValueError(f"invalid table identifier {table!r}")
    return _TRIGGER_SQL.replace("@T@", table)


def upgrade() -> None:
    if "owner_keyset_pins" not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            "owner_keyset_pins",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("keyset_hash", sa.String(length=64), nullable=False),
            sa.Column("keys", sa.JSON(), nullable=False),
            sa.Column("method", sa.String(length=16), nullable=False),
            sa.Column("authorized_by", sa.String(length=64), nullable=False),
            sa.Column("effective_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("first_use_guard", sa.String(length=8), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("first_use_guard"),
        )
    op.get_bind().exec_driver_sql(_trigger_sql("owner_keyset_pins"))


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
