"""Integration corrections: OCO exit links, owner nonces, autonomy allocations, forward evidence, ML registry.

Revision ID: 0002_integration_corrections
Revises: 0001_baseline
Create Date: 2026-12-13

ADDITIVE ONLY: new tables and nullable columns; no existing record is changed or dropped.
"""
import re

import sqlalchemy as sa
from alembic import op

revision = "0002_integration_corrections"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None

APPEND_ONLY = ("autonomy_allocations", "forward_evidence", "ml_models", "ml_evaluations", "ml_events",
               "owner_authorization_nonces", "autonomy_authorizations")


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _has_column(table: str, col: str) -> bool:
    return col in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


_TRIGGER_SQL = ("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='@T@_append_only') THEN "
                "CREATE TRIGGER @T@_append_only BEFORE UPDATE OR DELETE ON @T@ "
                "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def _trigger_sql(table: str) -> str:
    """Append-only trigger DDL for a code-defined table name (validated identifier, never user input)."""
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", table):
        raise ValueError(f"invalid table identifier {table!r}")
    return _TRIGGER_SQL.replace("@T@", table)


def upgrade() -> None:
    # Idempotent: a table/column that a newer process already created is kept as it is (never recreated).
    existing = _tables()
    if 'autonomy_allocations' not in existing:
        op.create_table('autonomy_allocations',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('action', sa.String(length=32), nullable=False),
        sa.Column('strategy_id', sa.String(length=64), nullable=False),
        sa.Column('version_id', sa.Integer(), nullable=False),
        sa.Column('config_hash', sa.String(length=64), nullable=False),
        sa.Column('stage', sa.Integer(), nullable=False),
        sa.Column('amount_usd', sa.Float(), nullable=False),
        sa.Column('authorization_hash', sa.String(length=64), nullable=False),
        sa.Column('binding_hash', sa.String(length=64), nullable=False),
        sa.Column('risk_limits_version', sa.String(length=32), nullable=False),
        sa.Column('evidence', sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint('id')
        )
    if 'autonomy_allocations' not in existing:
        op.create_index(op.f('ix_autonomy_allocations_strategy_id'), 'autonomy_allocations', ['strategy_id'], unique=False)
    if 'forward_evidence' not in existing:
        op.create_table('forward_evidence',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('strategy_id', sa.String(length=64), nullable=False),
        sa.Column('config_hash', sa.String(length=64), nullable=False),
        sa.Column('forward_start', sa.DateTime(timezone=True), nullable=False),
        sa.Column('forward_days', sa.Float(), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False),
        sa.Column('eligible', sa.Boolean(), nullable=False),
        sa.Column('kind', sa.String(length=48), nullable=False),
        sa.Column('source', sa.String(length=64), nullable=False),
        sa.Column('report', sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint('id')
        )
    if 'forward_evidence' not in existing:
        op.create_index(op.f('ix_forward_evidence_strategy_id'), 'forward_evidence', ['strategy_id'], unique=False)
    if 'forward_evidence' not in existing:
        op.create_index(op.f('ix_forward_evidence_ts'), 'forward_evidence', ['ts'], unique=False)
    if 'ml_evaluations' not in existing:
        op.create_table('ml_evaluations',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('model_key', sa.String(length=128), nullable=False),
        sa.Column('version', sa.String(length=32), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('body_sha256', sa.String(length=64), nullable=False),
        sa.Column('protocol_version', sa.String(length=32), nullable=False),
        sa.Column('dataset_id', sa.String(length=64), nullable=False),
        sa.Column('ledger_seqs', sa.JSON(), nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id')
        )
    if 'ml_evaluations' not in existing:
        op.create_index(op.f('ix_ml_evaluations_model_key'), 'ml_evaluations', ['model_key'], unique=False)
    if 'ml_events' not in existing:
        op.create_table('ml_events',
        sa.Column('seq', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('model_key', sa.String(length=128), nullable=False),
        sa.Column('event', sa.String(length=16), nullable=False),
        sa.Column('version', sa.String(length=32), nullable=False),
        sa.Column('actor', sa.String(length=64), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('evidence', sa.JSON(), nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('prev_hash', sa.String(length=64), nullable=False),
        sa.Column('record_hash', sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint('seq'),
        sa.UniqueConstraint('model_key', 'prev_hash'),
        sa.UniqueConstraint('record_hash')
        )
    if 'ml_events' not in existing:
        op.create_index(op.f('ix_ml_events_model_key'), 'ml_events', ['model_key'], unique=False)
    if 'ml_models' not in existing:
        op.create_table('ml_models',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('model_key', sa.String(length=128), nullable=False),
        sa.Column('version', sa.String(length=32), nullable=False),
        sa.Column('artifact_sha256', sa.String(length=64), nullable=False),
        sa.Column('manifest', sa.JSON(), nullable=False),
        sa.Column('manifest_sha256', sa.String(length=64), nullable=False),
        sa.Column('dataset_id', sa.String(length=64), nullable=False),
        sa.Column('feature_version', sa.String(length=16), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('model_key', 'version')
        )
    if 'ml_models' not in existing:
        op.create_index(op.f('ix_ml_models_model_key'), 'ml_models', ['model_key'], unique=False)
    if 'owner_authorization_nonces' not in existing:
        op.create_table('owner_authorization_nonces',
        sa.Column('nonce', sa.String(length=64), nullable=False),
        sa.Column('action', sa.String(length=64), nullable=False),
        sa.Column('key_id', sa.String(length=64), nullable=False),
        sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('nonce')
        )
    # a log that already forked keeps failing verify_log (correctly) and gets a warning instead of the index
    op.get_bind().exec_driver_sql("""DO $$ BEGIN
        CREATE UNIQUE INDEX IF NOT EXISTS uq_autonomy_authorizations_prev_hash ON autonomy_authorizations (prev_hash);
        EXCEPTION WHEN unique_violation THEN RAISE WARNING 'autonomy log has forks; see aiq autonomy status'; END $$""")
    if not _has_column('exec_orders', 'oco_with'):
        op.add_column('exec_orders', sa.Column('oco_with', sa.String(length=36), nullable=True))
    if not _has_column('paper_venue_orders', 'oco_with'):
        op.add_column('paper_venue_orders', sa.Column('oco_with', sa.String(length=36), nullable=True))
    for t in APPEND_ONLY:
        op.get_bind().exec_driver_sql(_trigger_sql(t))


def downgrade() -> None:
    raise NotImplementedError("downgrades are not supported: restore from a backup (docs/BACKUP_AND_RECOVERY.md)")
