# SECURITY

## Implemented (Phase 1)
- Environment-based configuration (`AIQ_*`); `.env` is gitignored and `.env.example` has empty secret values (tested).
- Live trading fails closed: it requires the live environment, an explicit flag, and an owner authorization per strategy version.
- Research code has no access to exchange credentials (none exist yet).
- Append-only experiment ledger, lifecycle log and holdout ledger (ORM guards + PostgreSQL triggers, tested).
- Dataset integrity: SHA-256 archive checksums from the source, plus a content hash re-verified on load.
- Docker Compose binds PostgreSQL to 127.0.0.1 and refuses to start without a password.
- Repository secret scan test (`tests/security/test_repo_hygiene.py`).

## Planned
- Phase 2: tool gateway with per-agent allow-lists. External content is passed to LLMs as quoted data with
  instruction-stripping, structured-output validation, and injection test corpus. Generated strategy code runs in a
  container without network or secrets.
- Phase 4: separate API keys per environment, trade-only (no withdrawal), IP-restricted, held in a secret store and
  never in LLM context or logs.
- Phase 5: authentication + RBAC for API/dashboard, audit log, dependency scanning (pip-audit, npm audit) in CI,
  backups and restore drills.
