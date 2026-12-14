"""Mandatory prospective validation: prospective_registrations, prospective_decisions, prospective_observations
(append-only).

Revision ID: 0008_prospective_validation
Revises: 0007_information_exposures
Create Date: 2026-12-14

ADDITIVE ONLY: three new tables; no existing record is changed or dropped. Decisions and observations reference
their registration (foreign key).
"""
import sqlalchemy as sa
from alembic import op

revision = "0008_prospective_validation"
down_revision = "0007_information_exposures"
branch_labels = None
depends_on = None


def _trigger(t: str) -> str:
    return (f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='{t}_append_only') "  # nosec B608
            f"THEN CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t} "
            "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def upgrade() -> None:
    have = set(sa.inspect(op.get_bind()).get_table_names())
    if "prospective_registrations" not in have:
        op.create_table(
            "prospective_registrations",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("strategy_id", sa.String(128), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("timeframe", sa.String(4), nullable=False),
            sa.Column("manifest", sa.JSON(), nullable=False),
            sa.Column("manifest_digest", sa.String(64), nullable=False),
            sa.Column("protocol_version", sa.Integer(), nullable=False),
            sa.Column("frozen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("start", sa.DateTime(timezone=True), nullable=False),
            sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("family_index", sa.Integer(), nullable=False),
            sa.Column("alpha_budget", sa.Float(), nullable=False),
            sa.Column("clock_simulated", sa.Boolean(), nullable=False),
            sa.Column("previous_registration_id", sa.Integer(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("strategy_id", "version", name="uq_prospective_strategy_version"),
        )
        op.create_index("ix_prospective_registrations_strategy_id", "prospective_registrations", ["strategy_id"])
        op.create_index("ix_prospective_registrations_manifest_digest", "prospective_registrations",
                        ["manifest_digest"])
    if "prospective_decisions" not in have:
        op.create_table(
            "prospective_decisions",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("registration_id", sa.Integer(), nullable=False),
            sa.Column("look", sa.Integer(), nullable=True),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("status", sa.String(24), nullable=False),
            sa.Column("alpha", sa.Float(), nullable=True),
            sa.Column("detail", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["registration_id"], ["prospective_registrations.id"]),
            sa.UniqueConstraint("registration_id", "look", name="uq_prospective_look"),
        )
        op.create_index("ix_prospective_decisions_registration_id", "prospective_decisions", ["registration_id"])
    if "prospective_observations" not in have:
        op.create_table(
            "prospective_observations",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("registration_id", sa.Integer(), nullable=False),
            sa.Column("bar_ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("bar_close", sa.DateTime(timezone=True), nullable=False),
            sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("bar_digest", sa.String(64), nullable=False),
            sa.Column("clock_simulated", sa.Boolean(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["registration_id"], ["prospective_registrations.id"]),
            sa.UniqueConstraint("registration_id", "bar_ts", name="uq_prospective_observation"),
        )
        op.create_index("ix_prospective_observations_registration_id", "prospective_observations",
                        ["registration_id"])
    if op.get_bind().dialect.name == "postgresql":
        for t in ("prospective_registrations", "prospective_decisions", "prospective_observations"):
            op.get_bind().exec_driver_sql(_trigger(t))


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
