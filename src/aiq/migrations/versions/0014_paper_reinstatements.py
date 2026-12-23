"""Paper reinstatements: a new forward period after an owner-signed reinstatement (append-only).

Revision ID: 0014_paper_reinstatements
Revises: 0013_dr_events
Create Date: 2026-12-23

ADDITIVE ONLY: one new table; no existing record is changed or dropped.
"""
import sqlalchemy as sa
from alembic import op

revision = "0014_paper_reinstatements"
down_revision = "0013_dr_events"
branch_labels = None
depends_on = None

T = "paper_reinstatements"


def upgrade() -> None:
    if T not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            T,
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("strategy_id", sa.String(64), nullable=False),
            sa.Column("transition_id", sa.Integer(), nullable=False),
            sa.Column("prospective_registration_id", sa.Integer(), nullable=False),
            sa.Column("config_hash", sa.String(64), nullable=False),
            sa.Column("reinstated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("forward_start", sa.DateTime(timezone=True), nullable=False),
            sa.Column("previous_status", sa.String(16), nullable=False),
            sa.Column("previous_reason", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["strategy_id"], ["paper_enrollments.strategy_id"]),
            sa.ForeignKeyConstraint(["transition_id"], ["lifecycle_transitions.id"]),
            sa.UniqueConstraint("transition_id"),
        )
        op.create_index(f"ix_{T}_strategy_id", T, ["strategy_id"])
    if op.get_bind().dialect.name == "postgresql":
        op.get_bind().exec_driver_sql(
            f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='{T}_append_only') "  # nosec B608
            f"THEN CREATE TRIGGER {T}_append_only BEFORE UPDATE OR DELETE ON {T} "
            "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
