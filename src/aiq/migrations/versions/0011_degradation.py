"""Strategy degradation detection: degradation_references and degradation_checks (both append-only).

Revision ID: 0011_degradation
Revises: 0010_champion_challenger
Create Date: 2026-12-18

ADDITIVE ONLY: two new tables; no existing record is changed or dropped.
"""
import sqlalchemy as sa
from alembic import op

revision = "0011_degradation"
down_revision = "0010_champion_challenger"
branch_labels = None
depends_on = None


def _trigger(t: str) -> str:
    return (f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='{t}_append_only') "  # nosec B608
            f"THEN CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t} "
            "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def upgrade() -> None:
    have = set(sa.inspect(op.get_bind()).get_table_names())
    if "degradation_references" not in have:
        op.create_table(
            "degradation_references",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("strategy_id", sa.String(64), nullable=False),
            sa.Column("config_hash", sa.String(64), nullable=False),
            sa.Column("config_version", sa.Integer(), nullable=False),
            sa.Column("protocol", sa.JSON(), nullable=False),
            sa.Column("validated_sharpe", sa.Float(), nullable=False),
            sa.Column("expected_sharpe", sa.Float(), nullable=False),
            sa.Column("degraded_sharpe", sa.Float(), nullable=False),
            sa.Column("k", sa.Float(), nullable=False),
            sa.Column("h", sa.Float(), nullable=False),
            sa.Column("forward_start", sa.DateTime(timezone=True), nullable=False),
            sa.Column("source", sa.String(128), nullable=False),
            sa.Column("frozen_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("strategy_id", "config_hash", name="uq_degradation_reference"),
        )
        op.create_index("ix_degradation_references_strategy_id", "degradation_references", ["strategy_id"])
    if "degradation_checks" not in have:
        op.create_table(
            "degradation_checks",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("strategy_id", sa.String(64), nullable=False),
            sa.Column("reference_id", sa.Integer(), nullable=True),
            sa.Column("status", sa.String(24), nullable=False),
            sa.Column("statistic", sa.Float(), nullable=True),
            sa.Column("max_statistic", sa.Float(), nullable=True),
            sa.Column("threshold", sa.Float(), nullable=True),
            sa.Column("days", sa.Integer(), nullable=False),
            sa.Column("detail", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["reference_id"], ["degradation_references.id"]),
        )
        op.create_index("ix_degradation_checks_strategy_id", "degradation_checks", ["strategy_id"])
    if op.get_bind().dialect.name == "postgresql":
        for t in ("degradation_references", "degradation_checks"):
            op.get_bind().exec_driver_sql(_trigger(t))


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
