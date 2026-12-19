"""System Guardian runs: guardian_runs (append-only).

Revision ID: 0012_guardian
Revises: 0011_degradation
Create Date: 2026-12-18

ADDITIVE ONLY: one new table and one new index on tasks (kind, created_at); no record is changed or dropped.
"""
import sqlalchemy as sa
from alembic import op

revision = "0012_guardian"
down_revision = "0011_degradation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "guardian_runs" not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            "guardian_runs",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("source", sa.String(32), nullable=False),
            sa.Column("config_version", sa.Integer(), nullable=False),
            sa.Column("overall", sa.String(16), nullable=False),
            sa.Column("checks", sa.JSON(), nullable=False),
            sa.Column("actions", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_guardian_runs_ts", "guardian_runs", ["ts"])
    idx = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("tasks")}
    if "ix_tasks_kind_created_at" not in idx:
        op.create_index("ix_tasks_kind_created_at", "tasks", ["kind", "created_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.get_bind().exec_driver_sql(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='guardian_runs_append_only') "
            "THEN CREATE TRIGGER guardian_runs_append_only BEFORE UPDATE OR DELETE ON guardian_runs "
            "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
