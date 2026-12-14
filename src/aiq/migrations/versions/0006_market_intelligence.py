"""Market Intelligence (§6.8): intel_items, intel_analyses, intel_conditions (append-only).

Revision ID: 0006_market_intelligence
Revises: 0005_api_auth
Create Date: 2026-12-13

ADDITIVE ONLY: three new tables; no existing record is changed or dropped.
"""
import re

import sqlalchemy as sa
from alembic import op

revision = "0006_market_intelligence"
down_revision = "0005_api_auth"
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
    tz = sa.DateTime(timezone=True)
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "intel_items" not in existing:
        op.create_table(
            "intel_items",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("source", sa.String(64), nullable=False),
            sa.Column("source_kind", sa.String(32), nullable=False),
            sa.Column("category", sa.String(32), nullable=False),
            sa.Column("url", sa.String(500), nullable=False),
            sa.Column("title", sa.String(500), nullable=False),
            sa.Column("summary", sa.Text(), nullable=False),
            sa.Column("published_at", tz, nullable=True),
            sa.Column("ingested_at", tz, nullable=False),
            sa.Column("available_at", tz, nullable=False),
            sa.Column("event_at", tz, nullable=True),
            sa.Column("instruments", sa.JSON(), nullable=False),
            sa.Column("reliability", sa.Float(), nullable=False),
            sa.Column("reliability_tier", sa.String(16), nullable=False),
            sa.Column("context", sa.JSON(), nullable=False),
            sa.Column("fingerprint", sa.String(64), nullable=False),
            sa.Column("content_hash", sa.String(64), nullable=False),
            sa.Column("duplicate_status", sa.String(16), nullable=False),
            sa.Column("duplicate_of", sa.Integer(), nullable=True),
            sa.Column("pit_status", sa.String(24), nullable=False),
            sa.Column("injection_flags", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_intel_items_available_at", "intel_items", ["available_at"])
        op.create_index("ix_intel_items_fingerprint", "intel_items", ["fingerprint"])
    if "intel_analyses" not in existing:
        op.create_table(
            "intel_analyses",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("ts", tz, nullable=False),
            sa.Column("kind", sa.String(32), nullable=False),
            sa.Column("model", sa.String(64), nullable=False),
            sa.Column("item_ids", sa.JSON(), nullable=False),
            sa.Column("window_start", tz, nullable=False),
            sa.Column("window_end", tz, nullable=False),
            sa.Column("sentiment", sa.Float(), nullable=True),
            sa.Column("uncertainty", sa.Float(), nullable=True),
            sa.Column("assessment", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(16), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_intel_analyses_ts", "intel_analyses", ["ts"])
    if "intel_conditions" not in existing:
        op.create_table(
            "intel_conditions",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("ts", tz, nullable=False),
            sa.Column("symbol", sa.String(20), nullable=False),
            sa.Column("timeframe", sa.String(8), nullable=False),
            sa.Column("as_of", tz, nullable=False),
            sa.Column("dataset_id", sa.String(64), nullable=False),
            sa.Column("metrics", sa.JSON(), nullable=False),
            sa.Column("regime", sa.String(32), nullable=False),
            sa.Column("regime_changed", sa.Boolean(), nullable=False),
            sa.Column("warnings", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_intel_conditions_ts", "intel_conditions", ["ts"])
        op.create_index("ix_intel_conditions_symbol", "intel_conditions", ["symbol"])
    for t in ("intel_items", "intel_analyses", "intel_conditions"):
        op.get_bind().exec_driver_sql(_trigger_sql(t))


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
