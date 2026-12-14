"""Data contamination policy v1: information_exposures (append-only).

Revision ID: 0007_information_exposures
Revises: 0006_market_intelligence
Create Date: 2026-12-14

ADDITIVE ONLY: one new table; no existing record is changed or dropped.
"""
import sqlalchemy as sa
from alembic import op

revision = "0007_information_exposures"
down_revision = "0006_market_intelligence"
branch_labels = None
depends_on = None

_TRIGGER = ("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='information_exposures_append_only') "
            "THEN CREATE TRIGGER information_exposures_append_only BEFORE UPDATE OR DELETE ON information_exposures "
            "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def upgrade() -> None:
    if "information_exposures" not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            "information_exposures",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("artefact_kind", sa.String(32), nullable=False),
            sa.Column("artefact_id", sa.String(128), nullable=False),
            sa.Column("channel", sa.String(40), nullable=False),
            sa.Column("information_class", sa.String(32), nullable=False),
            sa.Column("horizon", sa.String(40), nullable=True),
            sa.Column("policy_version", sa.Integer(), nullable=False),
            sa.Column("detail", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_information_exposures_ts", "information_exposures", ["ts"])
        op.create_index("ix_information_exposures_artefact_id", "information_exposures", ["artefact_id"])
    if op.get_bind().dialect.name == "postgresql":
        op.get_bind().exec_driver_sql(_TRIGGER)


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
