# Backup and disaster recovery — acceptance evidence

Date: 2026-12-19. Branch `claude/backup-dr-verification`, based on `main` `30d3eec`. Environment: development
container, PostgreSQL 16.15 (server and client). Database: `aiq_guardian_run`, populated by a real orchestrator run
on real datasets on 2026-12-18 (276 experiment-ledger records, 65 tables). Paper venue SIMULATED; no real money.

## What was built
- `src/aiq/dr.py`: verified backups and restore drills (procedure in `docs/BACKUP_AND_RECOVERY.md`).
  - Fingerprint of the live database BEFORE the dump: schema revision, row counts, experiment-ledger and dashboard
    audit chain heads, append-only triggers, latest kill-switch event per scope.
  - `pg_dump --format=custom` (0600 file, 0700 directory) plus `<dump>.manifest.json` (fingerprint + SHA-256);
    recorded as BACKUP in the append-only `dr_events` (migration `0013_dr_events`, trigger + `roles.sql`).
  - Drill: restore into a NEW scratch database `aiq_drill_<UTC>_<random>` (`pg_restore --exit-on-error`), verify
    (same revision; all tables; append-only tables and the kill-switch journal at least as large as before the
    dump; same triggers; both hash chains intact AND containing the pre-dump heads; pre-dump kill-switch events
    unchanged), always drop the scratch database (only `aiq_drill_` names can be dropped), record DRILL OK/FAILED.
    `--dump` accepts only a dump whose SHA-256 matches its manifest AND a recorded BACKUP.
  - Retention `aiq db prune` (7 daily + 4 weekly, never the newest, never other files).
- `infrastructure/vps/dr_drill.sh` for Docker hosts: `pg_dump`/`pg_restore` inside the postgres container (client =
  server version), fingerprint/manifest/verification in the orchestrator image, atomic files, optional verified
  off-host copy (`AIQ_OFFHOST_DIR`), 35-day host retention, every failed stage recorded as FAILED, scratch database
  dropped by an EXIT trap. Cron entries: `docs/DEPLOYMENT_GUIDE.md` §8.
- System Guardian check `backups` (`config/guardian.yaml` v2): WARN without a backup in 26 h or a verified drill in
  35 days; CRITICAL without a backup in 72 h or after a failed drill.
- `verify_audit_chain` (read-only) replaces the table-creating `AuthService` constructor in the Guardian and the
  drill, so verifying a restored copy never changes it.

## Real drills (PostgreSQL 16, real platform data)
| Run | Path | Result |
|---|---|---|
| `aiq db drill` (Python) | backup 248 245 B, restore 0.38 s, total 0.75 s | OK: revision `0013_dr_events`, 65 tables, 30 append-only tables complete, 29 triggers, ledger 276 records intact, head record 276 hash preserved; scratch dropped (`docs/evidence/dr/drill_python_20261219.json`) |
| step-by-step script path (`db fingerprint` → `pg_dump` → `db manifest` → `createdb` → `pg_restore` from stdin → `db verify-restore`) | real client tools | OK, `problems: []` |
| `dr_drill.sh --drill` with a TEST SHIM for `docker` (maps `compose run/exec` to the local tools) | backup, manifest, record, off-host copy re-verified, restore, verify, drop | OK, exit 0; dump + manifest 0600 |
| same script with the restore input broken on purpose | `pg_restore: input file is too short` | exit 1, `DRILL FAILED (stage restore)` recorded, no scratch database left; `aiq guardian status` → `backups` CRITICAL "last restore drill FAILED … stage restore failed" |

Not yet done on the owner's deployment: the laptop is still on an older `main` (before migrations 0011–0013); the
cron / Task Scheduler entries and an off-host target have to be installed there (see Remaining).

## Independent review
Adversarial review by the development subagent `risk-security-auditor`: no path drops, overwrites or changes the
live or any non-scratch database; no password in outputs, manifests or errors; file modes correct. Findings, all
fixed:

| # | Severity | Finding | Fix + test |
|---|---|---|---|
| 1 | medium | a restore that lost kill-switch events verified OK | kill-switch journal counted as must-survive; pre-dump latest event per scope must be unchanged (`test_verification_detects_a_rewritten_history_and_lost_rows`) |
| 2 | medium | failed `createdb`/`pg_restore` in the script were not recorded | every stage falls through to `fail <stage>` → `aiq db record-failure` (`test_script_stage_failures_are_recorded`, real failure run above) |
| 3 | low | scratch database could leak (missing client, timeout) | tool resolved first; drop on any exception |
| 4 | low | BACKUP recorded before the manifest existed | manifest written atomically, then `aiq db record-backup` |
| 5 | low | partial files left behind | EXIT trap removes them |
| 6 | low | runtime role cannot read restored tables / new tables need grants | drills run as the schema owner (documented); re-apply `roles.sql` after migrations (existing rule) |
| 7 | low | database name hard-coded in the script | `AIQ_POSTGRES_USER` / `AIQ_POSTGRES_DB` |
| 8 | low | replaced dump + regenerated manifest accepted | `--dump` requires a recorded BACKUP with that SHA-256 (`test_a_dump_that_is_not_a_recorded_backup_is_refused`) |

## Tests
`tests/integration/test_dr_drill.py` (7, PostgreSQL), `test_backups_check_requires_recent_backup_and_verified_drill`,
`test_backup_retention_keeps_daily_and_weekly_copies_and_never_other_files`, schema drift test (migration 0013).
Full suite on PostgreSQL 16 + real datasets: **656 passed, 2 skipped** (`docs/TEST_REPORT.md`). shellcheck, ruff and bandit clean.

## Remaining (deployment steps)
- Install on the deployment: daily `dr_drill.sh`, monthly `dr_drill.sh --drill` (VPS cron; on the Windows laptop
  via WSL/Git Bash in Task Scheduler), after updating it to this `main` (backup first, migrations 0011–0013).
- An off-host, encrypted target (`AIQ_OFFHOST_DIR` on a mounted drive, or restic to storage the owner controls):
  choosing and paying for storage is the owner's decision.
- Full-host recovery (new machine from `.env`, `secrets/`, latest dump) is documented in
  `docs/DEPLOYMENT_GUIDE.md` and `docs/BACKUP_AND_RECOVERY.md`; it is exercised for real only with the VPS step.

## Merge record
PR #27 was squash-merged into `main` as `032a463` on 2026-12-19 after the owner's decision card (07:55 UTC). Tested
head commit: `8c1d7be` (required checks lint, tests, security, docker, frontend green on that head; no conflicts).
Thresholds, risk limits, API caps, Full Autonomy (disabled), live trading (impossible) and live capital (0)
unchanged. Follow-up in the VPS readiness PR: `dr_drill.sh` runs its orchestrator commands with `--no-deps`, so a
cron run or drill never starts the `migrate` one-shot.
