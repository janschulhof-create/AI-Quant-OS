# Operational monitoring (System Guardian, §6.14) — acceptance evidence

Date: 2026-12-18. Branch `claude/project-thread-v9cbuf`, based on `main` `fa240b0`. Environment: development
container, PostgreSQL 16, real Binance monthly-archive datasets (BTC/ETH 1h/4h/1d, built with `aiq data-build`).
Paper venue is SIMULATED; no real money, no live venue, live capital 0, Full Autonomy disabled.

## What was built
- `src/aiq/monitoring/guardian.py`, `config/guardian.yaml` v1: deterministic checks (no LLM) of database
  (latency, schema at Alembic head, connections), scheduler liveness, punctuality of every scheduled job (an
  intentional DEFER counts as alive), permanent task failures / stuck leases / backlog, paper-feed connectivity,
  research-data freshness and dataset hashes, agents and the RECORDED AI availability, API spend vs the 2/30 USD
  caps, disk / memory / load, experiment-ledger and dashboard-audit hash chains, kill switch, connectors, alert
  delivery. Full rules and operator procedures: `docs/OPERATIONS_RUNBOOK.md` → "System Guardian".
- Append-only `guardian_runs` (migration `0012_guardian`, PostgreSQL trigger + `roles.sql`), index
  `tasks(kind, created_at)` for the liveness queries.
- Alerts through the notification-only outbox: compared with the last alerted status, CRITICAL at once, other
  changes at most every 30 min per check, CRITICAL re-announced every 12 h, recovery notices, one notification for
  concurrent runs.
- Bounded recovery: one `data_refresh` per 6 h when research data is stale (never after a dataset integrity failure,
  so evidence is kept); HALT_NEW_ORDERS on the paper account when a hash chain is verified broken (protective stops
  stay; release needs the owner's signature). Each action is isolated; a failing action never drops the run.
- Three entry points: hourly `system_health` task; `aiq guardian check [--notify] [--no-recover]` from host cron /
  Task Scheduler (dead-man path, also when the database is down: exit 2 and one direct message if a Telegram
  credential exists); read-only dashboard (Operations "System Guardian" card, Command Center alerts).
- Fixes found on the way: the dashboard never showed failed tasks (it queried status `FAILED`; failed tasks are
  `DEAD`); execution `incident` events were missing from the active alerts; `Notifier.enqueue` returned False on
  PostgreSQL for a new item (psycopg rowcount -1; now RETURNING); `roles.sql` did not protect the degradation tables.

The Guardian cannot trade, release a kill switch, change a limit, threshold, cap or lifecycle state, delete data or
restart a process (`test_guardian_never_changes_limits_thresholds_or_lifecycle`).

## Real run (PostgreSQL 16, real datasets, real orchestrator)
Fresh database `aiq_guardian_run`; `aiq orchestrator --concurrency 2` ran about 7 minutes (20:02 to 20:10 UTC),
then stopped. Records (paths redacted): `docs/evidence/operations/guardian_check_running_20261218.json` and
`guardian_check_stopped_20261218.json`.

| Run | When (UTC) | Source | Overall | Findings |
|---|---|---|---|---|
| 1 | 20:03 | scheduler (`system_health`) | CRITICAL | research data 428 h old judged CRITICAL by the first thresholds (see below) |
| 2 | 20:09 | `aiq guardian check` | CRITICAL | orchestrator OK (tick 249 s ago), 17 jobs on time; 2 DEAD tasks (AI calls answered HTTP 403 in this container); 13 connectors DEGRADED (hosts blocked by this container's network policy); no Telegram credential; ledger intact (276 records); bounded refresh correctly rate-limited |
| 3 | 20:36 | `aiq guardian check --notify` | WARN | orchestrator stopped 27 min earlier → `orchestrator` WARN "scheduler late: last tick 27 min ago", `scheduled_jobs` WARN "overdue: notify_dispatch"; alerts queued for both; market-data recovery notice; delivery `NO_CREDENTIAL` (items stay queued) |

`UPDATE guardian_runs` on PostgreSQL was refused: "append-only table guardian_runs".

Finding from the real run, corrected before this commit: research datasets come from MONTHLY archives, so on
2026-12-18 the newest closed bar is 2026-12-01 00:00 (428 h). The first freshness levels (warn 60–84 h) would have
kept every deployment CRITICAL all month. Levels are now warn 34 days / critical 45 days (1d: 35 / 46) and only
flag a refresh that stopped working; paper decisions keep their own strict risk-engine freshness limits.

Observation (not changed here): in this container the AI calls failed with HTTP 403, which the gateway classified
as `LLMUnavailable`; the recorded AI state stayed ACTIVE. The Guardian still reported the failures through
`task_failures` and `agents`. This cost nothing (no successful call).

## Independent review
Adversarial review by the development subagent `risk-security-auditor` of the first version: no critical or high
finding; capital safety, read-only API path, migration additivity and roles confirmed. All findings fixed:

| # | Severity | Finding | Fix + test |
|---|---|---|---|
| 1 | medium | jobs that DEFER on purpose (AI paused) became CRITICAL after 18 h | deferred runs count as alive (`test_deferred_jobs_are_alive_not_overdue`) |
| 2 | medium | an exception in a recovery action dropped the run and its alerts; concurrent enqueue race | each action isolated, IntegrityError handled (`test_integrity_failure_is_never_rebuilt_and_recovery_errors_never_drop_the_run`) |
| 3 | medium | an unverifiable tamper check (UNKNOWN) was silent | UNKNOWN is alerted; only a verified break halts (documented) (`test_flapping_warning_is_rate_limited_and_unknown_is_alerted`) |
| 4 | low | alert storms on flapping values, false "Recovered" after UNKNOWN | compare with the last alerted status + 30 min cooldown (same test) |
| 5 | low | host CLI crashed when the database was down | caught, exit 2, direct message (`test_cli_reports_an_unreachable_database_as_critical`) |
| 6 | low | raw error text / paths in summaries | error type only, links removed |
| 7 | low | LIKE scans and Alembic re-read on every dashboard poll | kind filters + index, cached head revision |
| 8 | low | deprecated raw sqlite datetime binding | ORM query |
| 9 | low | automatic rebuild could overwrite a tampered dataset | no refresh after an integrity failure |

## Tests
`tests/unit/test_system_guardian.py` (18), `test_operations_shows_guardian_live_checks_and_last_run_alerts`,
`test_postgres_notification_enqueue_reports_inserts_and_guardian_runs_are_append_only`, schema drift
(`test_fresh_database_reaches_head_without_schema_drift`). Full suite on PostgreSQL 16 with real datasets at
the final branch head: **647 passed, 2 skipped** (the 2 opt-in real Claude API tests); ruff, bandit and the
frontend type check + build clean.

## Remaining
- Telegram delivery needs the owner's bot token on the server (free; never in chat).
- The host cron / Task Scheduler entry (`docs/DEPLOYMENT_GUIDE.md` → "Operational monitoring") has to be installed
  on the deployment; the laptop is not updated yet (still before migration 0011).
- Hosted error tracking (e.g. Sentry) is not connected: it would be a new external service (owner approval).

## Merge record
PR #26 was squash-merged into `main` as `30d3eec` on 2026-12-19 after the owner's decision card (07:19 UTC). Tested
head commit: `935c20e` (required checks lint, tests, security, docker, frontend green on that head; no conflicts).
Thresholds, risk limits, API caps, Full Autonomy (disabled), live trading (impossible) and live capital (0)
unchanged.
