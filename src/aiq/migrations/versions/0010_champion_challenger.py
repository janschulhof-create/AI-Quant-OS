"""Champion–Challenger forward contests: champion_challenger_contests and champion_challenger_decisions
(both append-only).

Revision ID: 0010_champion_challenger
Revises: 0009_notifications
Create Date: 2026-12-14

ADDITIVE ONLY: two new tables; no existing record is changed or dropped.
"""
import sqlalchemy as sa
from alembic import op

revision = "0010_champion_challenger"
down_revision = "0009_notifications"
branch_labels = None
depends_on = None


def _trigger(t: str) -> str:
    return (f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='{t}_append_only') "  # nosec B608
            f"THEN CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t} "
            "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def upgrade() -> None:
    have = set(sa.inspect(op.get_bind()).get_table_names())
    if "champion_challenger_contests" not in have:
        op.create_table(
            "champion_challenger_contests",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("slot", sa.String(32), nullable=False),
            sa.Column("champion_id", sa.String(64), nullable=False),
            sa.Column("challenger_id", sa.String(64), nullable=False),
            sa.Column("champion", sa.JSON(), nullable=False),
            sa.Column("challenger", sa.JSON(), nullable=False),
            sa.Column("protocol", sa.JSON(), nullable=False),
            sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("start", sa.DateTime(timezone=True), nullable=False),
            sa.Column("scheduled_end", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_champion_challenger_contests_slot", "champion_challenger_contests", ["slot"])
    if "champion_challenger_decisions" not in have:
        op.create_table(
            "champion_challenger_decisions",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("contest_id", sa.Integer(), nullable=False),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("final", sa.Integer(), nullable=True),
            sa.Column("p_value", sa.Float(), nullable=True),
            sa.Column("detail", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("final"),
            sa.ForeignKeyConstraint(["contest_id"], ["champion_challenger_contests.id"]),
        )
        op.create_index("ix_champion_challenger_decisions_contest_id", "champion_challenger_decisions",
                        ["contest_id"])
    if op.get_bind().dialect.name == "postgresql":
        for t in ("champion_challenger_contests", "champion_challenger_decisions"):
            op.get_bind().exec_driver_sql(_trigger(t))


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
