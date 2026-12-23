-- AI Quant OS: least-privilege runtime role (defence in depth next to the append-only triggers).
--
-- Apply as the schema OWNER after `aiq db upgrade` (the owner role runs migrations and backups; the services
-- connect as aiq_runtime). Idempotent; re-run after every migration that adds tables.
--   psql "$OWNER_URL" -v ON_ERROR_STOP=1 -f infrastructure/postgres/roles.sql
-- Create the login role once, with a password from your secret store (never commit it):
--   CREATE ROLE aiq_runtime LOGIN PASSWORD '...';
--
-- aiq_runtime can read and write operational tables, but it can never UPDATE, DELETE or TRUNCATE the audit logs,
-- ledgers and journals below, and it cannot change the schema or the triggers (it owns nothing).

GRANT USAGE ON SCHEMA public TO aiq_runtime;
REVOKE CREATE ON SCHEMA public FROM aiq_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO aiq_runtime;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO aiq_runtime;

-- Append-only: insert and read only.
REVOKE UPDATE, DELETE, TRUNCATE ON
    experiments,
    lifecycle_transitions,
    holdout_access_ledger,
    kill_switch_events,
    exec_events,
    autonomy_authorizations,
    autonomy_allocations,
    owner_authorization_nonces,
    owner_keyset_pins,
    api_audit,
    intel_items,
    intel_analyses,
    intel_conditions,
    information_exposures,
    prospective_registrations,
    prospective_decisions,
    prospective_observations,
    notification_outbox,
    notification_deliveries,
    champion_challenger_contests,
    champion_challenger_decisions,
    forward_evidence,
    ml_models,
    ml_evaluations,
    ml_events,
    research_adoptions,
    capital_flows,
    degradation_references,
    degradation_checks,
    guardian_runs,
    dr_events,
    paper_reinstatements
FROM aiq_runtime;

-- The migration bookkeeping belongs to the owner role only.
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON alembic_version FROM aiq_runtime;
