"""Dashboard API authentication and RBAC: api_users, api_sessions, api_audit (append-only, hash-chained).

Revision ID: 0005_api_auth
Revises: 0004_owner_keyset_pins
Create Date: 2026-12-13

ADDITIVE ONLY: three new tables; no existing record is changed or dropped.
"""
import re

import sqlalchemy as sa
from alembic import op

revision = "0005_api_auth"
down_revision = "0004_owner_keyset_pins"
branch_labels = None
depends_on = None

_TRIGGER_SQL = ("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='@T@_append_only') THEN "
                "CREATE TRIGGER @T@_append_only BEFORE UPDATE OR DELETE ON @T@ "
                "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def _trigger_sql(table: str) -> str:
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", table):
        raise ValueError(f"invalid table identifier {table!r}")
    return _TRIGGER_SQL.replace("@T@", table)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "api_users" not in existing:
        op.create_table(
            "api_users",
            sa.Column("username", sa.String(length=64), nullable=False),
            sa.Column("role", sa.String(length=16), nullable=False),
            sa.Column("password_hash", sa.String(length=256), nullable=False),
            sa.Column("active", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_by", sa.String(length=64), nullable=False),
            sa.PrimaryKeyConstraint("username"),
        )
    if "api_sessions" not in existing:
        op.create_table(
            "api_sessions",
            sa.Column("token_sha256", sa.String(length=64), nullable=False),
            sa.Column("username", sa.String(length=64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked", sa.Boolean(), nullable=False),
            sa.PrimaryKeyConstraint("token_sha256"),
        )
        op.create_index("ix_api_sessions_username", "api_sessions", ["username"])
    if "api_audit" not in existing:
        op.create_table(
            "api_audit",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("username", sa.String(length=64), nullable=False),
            sa.Column("action", sa.String(length=64), nullable=False),
            sa.Column("outcome", sa.String(length=16), nullable=False),
            sa.Column("detail", sa.JSON(), nullable=False),
            sa.Column("prev_hash", sa.String(length=64), nullable=False),
            sa.Column("record_hash", sa.String(length=64), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_api_audit_ts", "api_audit", ["ts"])
        op.create_index("ix_api_audit_username", "api_audit", ["username"])
        op.create_index("ix_api_audit_action", "api_audit", ["action"])
        op.create_index("uq_api_audit_prev_hash", "api_audit", ["prev_hash"], unique=True)
    op.get_bind().exec_driver_sql(_trigger_sql("api_audit"))


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
