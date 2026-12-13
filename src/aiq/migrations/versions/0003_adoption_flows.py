"""Experimental research adoption registry (research_adoptions) and external capital flows (capital_flows).

Revision ID: 0003_adoption_flows
Revises: 0002_integration_corrections
Create Date: 2026-12-13

ADDITIVE ONLY: two new tables; no existing record is changed or dropped.
"""
import sqlalchemy as sa
from alembic import op

revision = "0003_adoption_flows"
down_revision = "0002_integration_corrections"
branch_labels = None
depends_on = None

APPEND_ONLY = ("research_adoptions", "capital_flows")


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "research_adoptions" not in existing:
        op.create_table(
            "research_adoptions",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("component_id", sa.String(length=64), nullable=False),
            sa.Column("event", sa.String(length=16), nullable=False),
            sa.Column("scope", sa.String(length=32), nullable=False),
            sa.Column("code_hash", sa.String(length=64), nullable=False),
            sa.Column("actor", sa.String(length=32), nullable=False),
            sa.Column("checks", sa.JSON(), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("prev_hash", sa.String(length=64), nullable=False),
            sa.Column("record_hash", sa.String(length=64), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_research_adoptions_component_id"), "research_adoptions", ["component_id"],
                        unique=False)
        op.create_index("uq_research_adoptions_prev_hash", "research_adoptions", ["prev_hash"], unique=True)
    if "capital_flows" not in existing:
        op.create_table(
            "capital_flows",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("account", sa.String(length=64), nullable=False),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("amount_usd", sa.Float(), nullable=False),
            sa.Column("reason", sa.String(length=200), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_capital_flows_account"), "capital_flows", ["account"], unique=False)
        op.create_index(op.f("ix_capital_flows_ts"), "capital_flows", ["ts"], unique=False)
    for t in APPEND_ONLY:
        op.get_bind().exec_driver_sql(f"""DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='{t}_append_only')
            THEN CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t}
            FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$""")


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
