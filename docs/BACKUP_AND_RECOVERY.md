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

* `aiq db backup [--out DIR]` takes a FINGERPRINT of the live database (schema revision, row counts, hash-chain heads
  of the experiment ledger and the dashboard audit log, append-only triggers, kill-switch modes), then runs
  `pg_dump --format=custom` (a consistent snapshot; services may keep running), and writes
  `<dump>.manifest.json` with the fingerprint and the dump's SHA-256. The password reaches `pg_dump` through the
  environment, never the command line; files are written as `.partial` and renamed, mode 0600 in a 0700 directory.
  Every backup is recorded as a `BACKUP` event in the append-only `dr_events` table (migration 0013).
* Docker hosts (VPS, owner laptop): `bash infrastructure/vps/dr_drill.sh` does the same with `pg_dump` inside the
  postgres container (client = server version) and the fingerprint/manifest in the orchestrator image.
  `AIQ_OFFHOST_DIR=/mnt/target` also copies dump + manifest there and re-checks the SHA-256.
* Run it **before every upgrade** and at least daily; keep 7 daily and 4 weekly copies (`aiq db prune
  --keep-daily 7 --keep-weekly 4`; the script keeps 35 days on the host). Copy them off the host, encrypted (e.g.
  `restic` to storage you control): a backup on the same disk is not disaster recovery.
* A backup is only TRUSTED after a restore drill (below). The System Guardian check `backups` is WARN without a
  backup in 26 h or a verified drill in 35 days, CRITICAL without a backup in 72 h or after a failed drill.

## Restore drill (verification)

`aiq db drill [--out DIR] [--dump FILE]` (hosts with PostgreSQL client tools) or
`bash infrastructure/vps/dr_drill.sh --drill` (Docker hosts), monthly and after every upgrade:
1. backup as above (or `--dump` an existing one; its SHA-256 must match its manifest);
2. restore into a NEW scratch database `aiq_drill_<UTC>_<random>` with `pg_restore --exit-on-error` (never into an
   existing database);
3. verify against the pre-dump fingerprint: same schema revision; all tables present; every append-only table at
   least as large as before the dump; the same append-only triggers; experiment ledger and dashboard audit hash
   chains intact AND still containing the pre-dump head records (the restored history is the live history);
4. drop the scratch database (only names with the `aiq_drill_` prefix can be dropped) and record a `DRILL` event
   (`OK` / `FAILED` with the problems) in the live database. Exit code 2 on a failed verification.
The report measures the restore duration (RTO of the database step) and the dump age (RPO at drill time). The live
database is only read and appended to; a drill never migrates it.

## Restore

1. Engage the kill switch (`aiq kill-switch engage --mode HALT_NEW_ORDERS`) and stop the orchestrator and dashboard.
2. Check the file: `sha256sum FILE` must equal `sha256` in `FILE.manifest.json`. Restore into a **new** database:
   `createdb aiq_restored && pg_restore --no-owner --exit-on-error -d aiq_restored FILE`.
3. `AIQ_DATABASE_URL=<restored url> aiq verify-ledger` must report the ledger intact, `aiq db current` a known
   revision, and the row counts of the append-only tables must be at least those in the manifest fingerprint
   (the monthly drill has already proven this procedure on the same kind of file).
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
