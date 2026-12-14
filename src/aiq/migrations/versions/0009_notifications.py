"""Notification-only delivery (Telegram): notification_outbox and notification_deliveries (append-only),
notification_cursors.

Revision ID: 0009_notifications
Revises: 0008_prospective_validation
Create Date: 2026-12-14

ADDITIVE ONLY: three new tables; no existing record is changed or dropped.
"""
import sqlalchemy as sa
from alembic import op

revision = "0009_notifications"
down_revision = "0008_prospective_validation"
branch_labels = None
depends_on = None


def _trigger(t: str) -> str:
    return (f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='{t}_append_only') "  # nosec B608
            f"THEN CREATE TRIGGER {t}_append_only BEFORE UPDATE OR DELETE ON {t} "
            "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def upgrade() -> None:
    have = set(sa.inspect(op.get_bind()).get_table_names())
    if "notification_outbox" not in have:
        op.create_table(
            "notification_outbox",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("dedupe_key", sa.String(200), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("severity", sa.String(16), nullable=False),
            sa.Column("category", sa.String(32), nullable=False),
            sa.Column("title", sa.String(200), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("source", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("dedupe_key"),
        )
        op.create_index("ix_notification_outbox_created_at", "notification_outbox", ["created_at"])
    if "notification_deliveries" not in have:
        op.create_table(
            "notification_deliveries",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("notification_id", sa.Integer(), nullable=False),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
            sa.Column("channel", sa.String(32), nullable=False),
            sa.Column("attempt", sa.Integer(), nullable=False),
            sa.Column("outcome", sa.String(16), nullable=False),
            sa.Column("error", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("notification_id", "attempt", "outcome", name="uq_notification_attempt"),
            sa.ForeignKeyConstraint(["notification_id"], ["notification_outbox.id"]),
        )
        op.create_index("ix_notification_deliveries_notification_id", "notification_deliveries", ["notification_id"])
    if "notification_cursors" not in have:
        op.create_table(
            "notification_cursors",
            sa.Column("source", sa.String(64), nullable=False),
            sa.Column("last_id", sa.Integer(), nullable=False),
            sa.PrimaryKeyConstraint("source"),
        )
    if op.get_bind().dialect.name == "postgresql":
        for t in ("notification_outbox", "notification_deliveries"):
            op.get_bind().exec_driver_sql(_trigger(t))


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
