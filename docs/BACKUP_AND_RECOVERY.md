# Backup, schema migrations and recovery

Scope: the PostgreSQL database that holds the experiment ledger, lifecycle transitions, holdout ledger, durable
tasks, LLM cost records, paper execution state (orders, fills, positions, kill-switch events), the ML registry and
the Full Autonomy Mode journal. SQLite is only for tests and single-user development.

## Versioned schema (Alembic)

* Migrations live in `src/aiq/migrations/versions/`. They are **additive only**: no `drop_table`, `drop_column`,
  `alter_column`, `TRUNCATE` or `DELETE` (enforced by `tests/integration/test_migrations_and_pool.py`).
  Downgrades raise `NotImplementedError`: recovery is restore-from-backup, never a destructive downgrade.
* `0001_baseline` is the schema of integration candidate e85a151. `0002_integration_corrections` adds the
  owner-nonce, forward-evidence, autonomy-allocation and ML registry tables, the OCO columns and the unique
  autonomy `prev_hash` index, plus append-only triggers.
* A **legacy** database (created by `create_all` before migrations existed) is checked table by table and column by
  column against `migrations/baseline_schema.json`. Only if it matches is it stamped at `0001_baseline` and upgraded;
  nothing is recreated and no record is deleted. If it does not match, startup fails closed with the list of
  differences.
* On startup every service calls `ensure_current`: with `AIQ_DB_AUTO_MIGRATE=1` (default) it applies pending
  additive migrations under a PostgreSQL advisory lock (two services starting together cannot migrate concurrently);
  with `AIQ_DB_AUTO_MIGRATE=0` it refuses to start until an operator ran `aiq db upgrade`. Production should use `0`
  and follow the procedure below.

```
uv run aiq db current      # {"current": ..., "head": ...}
uv run aiq db backup       # pg_dump -> data/backups/aiq_<UTC>.dump (mode 0600)
uv run aiq db upgrade      # additive migrations to head
```

## Least-privilege runtime role

`infrastructure/postgres/roles.sql` grants the service role `aiq_runtime` read/write access to operational tables
but only SELECT/INSERT on the audit logs, ledgers and journals; it owns nothing, so it cannot drop triggers or alter
the schema. Migrations and backups run as the schema owner. The append-only triggers apply to every role, including
the owner (tested in `test_postgres_database_role_cannot_rewrite_append_only_logs`).

## Backups

* `aiq db backup [--out DIR]` runs `pg_dump --format=custom` (a consistent snapshot; services may keep running).
  The password reaches `pg_dump` through the environment, never the command line; the file is written as
  `.partial` and renamed when complete, with mode 0600 in a 0700 directory.
* Run it **before every upgrade** and at least daily (cron on the host or a scheduled task). Keep at least 7 daily
  and 4 weekly copies; copy them off the host (encrypted) — a backup on the same disk is not disaster recovery.
* Docker: `docker compose exec postgres pg_dump -U aiq -Fc aiq > aiq_$(date -u +%Y%m%dT%H%M%SZ).dump`.
* Verify a backup: `pg_restore --list FILE` must list `alembic_version`, `experiments`, `kill_switch_events`
  (tested in `test_backup_and_restore_round_trip`), and a periodic test restore into a scratch database.

## Restore

1. Engage the kill switch (`aiq kill-switch engage --mode HALT_NEW_ORDERS`) and stop the orchestrator and dashboard.
2. Restore into a **new** database: `createdb aiq_restored && pg_restore --no-owner -d aiq_restored FILE`.
3. `AIQ_DATABASE_URL=... aiq verify-ledger` must report the ledger intact; `aiq db current` must show a known
   revision.
4. Point `AIQ_DATABASE_URL` at the restored database, start the services, and run `aiq paper reconcile`: venue and
   ledger state are compared and every difference becomes an incident (the paper venue state lives in the same
   database, so a restore rolls both back together; with a real venue the exchange is the source of truth for open
   orders and balances, and reconciliation must run before any new order).
5. Release the kill switch only with an owner-signed `kill_switch.release` token.

## Failed migration

Migrations run in one transaction: a failure rolls back completely and the service refuses to start. Do not edit
`alembic_version` by hand. Restore the pre-upgrade backup if needed, fix the migration in a new revision, and upgrade
again. A legacy database that fails the baseline check must be inspected manually (the error lists the missing
tables/columns); never `create_all` over it.
