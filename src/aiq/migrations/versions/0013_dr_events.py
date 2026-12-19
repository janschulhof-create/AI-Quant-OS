"""Backups and restore drills: dr_events (append-only).

Revision ID: 0013_dr_events
Revises: 0012_guardian
Create Date: 2026-12-19

ADDITIVE ONLY: one new table; no existing record is changed or dropped.
"""
import sqlalchemy as sa
from alembic import op

revision = "0013_dr_events"
down_revision = "0012_guardian"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "dr_events" not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            "dr_events",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("backup_sha256", sa.String(64), nullable=True),
            sa.Column("backup_bytes", sa.Integer(), nullable=True),
            sa.Column("schema_revision", sa.String(32), nullable=True),
            sa.Column("detail", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_dr_events_ts", "dr_events", ["ts"])
    if op.get_bind().dialect.name == "postgresql":
        op.get_bind().exec_driver_sql(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='dr_events_append_only') "
            "THEN CREATE TRIGGER dr_events_append_only BEFORE UPDATE OR DELETE ON dr_events "
            "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
