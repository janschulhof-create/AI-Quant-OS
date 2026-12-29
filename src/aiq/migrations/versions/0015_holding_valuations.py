"""Market holding account: one append-only valuation per fund price (docs/MARKET_HOLDING.md).

Revision ID: 0015_holding_valuations
Revises: 0014_paper_reinstatements
Create Date: 2026-12-29

ADDITIVE ONLY: one new table; no existing record is changed or dropped.
"""
import sqlalchemy as sa
from alembic import op

revision = "0015_holding_valuations"
down_revision = "0014_paper_reinstatements"
branch_labels = None
depends_on = None

T = "holding_valuations"
AMOUNTS = ("price", "fx", "units", "cash_czk", "value_czk", "equity_target", "interest_czk", "trade_czk", "cost_czk")


def upgrade() -> None:
    if T not in set(sa.inspect(op.get_bind()).get_table_names()):
        op.create_table(
            T,
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("account", sa.String(64), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("price_day", sa.Date(), nullable=False),
            *(sa.Column(c, sa.Float(), nullable=False) for c in AMOUNTS),
            sa.Column("pending", sa.String(32), nullable=True),
            sa.Column("config_version", sa.Integer(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("account", "price_day"),
            sa.UniqueConstraint("account", "seq"),
        )
    if op.get_bind().dialect.name == "postgresql":
        op.get_bind().exec_driver_sql(
            f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='{T}_append_only') "  # nosec B608
            f"THEN CREATE TRIGGER {T}_append_only BEFORE UPDATE OR DELETE ON {T} "
            "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
