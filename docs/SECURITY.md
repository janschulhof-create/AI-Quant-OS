# SECURITY

## Implemented (Phase 1)
- Environment-based configuration (`AIQ_*`); `.env` is gitignored and `.env.example` has empty secret values (tested).
- Live trading fails closed: it requires the live environment, an explicit flag, and an owner authorization per strategy version.
- Research code has no access to exchange credentials (none exist yet).
- Append-only experiment ledger, lifecycle log and holdout ledger (ORM guards + PostgreSQL triggers, tested).
- Dataset integrity: SHA-256 archive checksums from the source, plus a content hash re-verified on load.
- Docker Compose binds PostgreSQL to 127.0.0.1 and refuses to start without a password.
- Repository secret scan test (`tests/security/test_repo_hygiene.py`).

## AI-written strategy code (2026-12-23)
- Runs only in the research sandbox (`src/aiq/research/sandbox.py`): static contract, separate process with an empty
  environment, resource limits, Python audit hook, and a mandatory kernel filter (seccomp) that allows computing and
  one reply, nothing else. It works in an unprivileged container. A network namespace is added where the host allows it.
- Fails closed: `aiq sandbox-check` exits 1 when the host cannot enforce the filter, and AI code does not run there.

## Owner authorisation boundary (2026-12-13)
- Owner-only actions require an Ed25519-signed, scoped, expiring, single-use token (`src/aiq/security/owner_auth.py`):
  autonomy.authorize, live.authorize (scope binds the mandate hash), lifecycle.owner_transition (LIVE_CANDIDATE,
  LIVE_APPROVED, ACTIVE, and SUSPENDED -> PAPER_TRADING), kill_switch.release, kill_switch.cancel_all_protective, ml.activate_production.
- Only public keys are stored (`config/owner_keys.yaml`, empty = fail closed). `aiq owner keygen` refuses to write
  the private key inside the repository or data directory. Signing happens on the owner's machine.
- Labels are not proof: `Actor.OWNER` without a valid token is rejected; `--i-am-the-owner` was removed. Agents and
  generated code have no key access; the strategy sandbox rejects imports of the signing modules.
- Nonces are recorded in the append-only `owner_authorization_nonces` table (replay fails).

## Database integrity
- Versioned, additive Alembic migrations; legacy databases verified then stamped (docs/BACKUP_AND_RECOVERY.md).
- Append-only triggers on ledgers and journals (experiments, lifecycle, holdout, autonomy, owner nonces, forward
  evidence, ML registry); hash chains are recomputed from content and `prev_hash` is unique (no forks).
- Least-privilege runtime role `aiq_runtime` (`infrastructure/postgres/roles.sql`): no UPDATE/DELETE/TRUNCATE on
  append-only tables, no schema ownership.
- ML artifacts are treated as executable (joblib/pickle): only artifacts whose digest matches the DB-held registry
  record, inside the controlled model root and without symlinks, are loaded.

## Planned
- Phase 2: tool gateway with per-agent allow-lists. External content is passed to LLMs as quoted data with
  instruction-stripping, structured-output validation, and injection test corpus. Generated strategy code runs in a
  container without network or secrets.
- Phase 4: separate API keys per environment, trade-only (no withdrawal), IP-restricted, held in a secret store and
  never in LLM context or logs.
- Phase 5: authentication + RBAC for API/dashboard, audit log, dependency scanning (pip-audit, npm audit) in CI,
  backups and restore drills.
