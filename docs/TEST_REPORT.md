# TEST_REPORT

## Latest run
- Date: 2026-12-31. Dashboard redesign (branch `claude/project-thread-1viofr`, on main `49a5198`): `tests/unit/test_holding.py` and `tests/unit/test_api_dashboard.py` **61 passed** (one mistake in the new test fixed and its file re-run), TypeScript and build OK, browser check in `docs/evidence/DASHBOARD_REDESIGN.md` (SYNTHETIC prices). The whole suite runs in CI on the PR head.

## Run before that
- Date: 2026-12-29. Market holding account (branch `claude/project-thread-1viofr`, on main `3429706`): `uv run pytest` on PostgreSQL 16 in four parallel parts at `a563428`: **885 passed, 5 skipped, 1 failed**. The failure (`test_drill_backs_up_restores_verifies_drops_and_records`) found a scratch database it did not expect, probably of an earlier, stopped run on the same server; the file passes alone (7 passed). New `tests/unit/test_holding.py` (34, SYNTHETIC prices), one dashboard test; ruff and bandit clean, frontend build OK. The skips include the real-data tests, datasets were not built in the container.

## Run before that
- Date: 2026-12-27. Study protocol v2 (branch `claude/project-thread-1wzbds`, on main `67c9005`): `uv run pytest` on PostgreSQL 16 + real datasets in three parallel parts at `c03dc70`: **775 passed, 2 skipped, 0 failed** (skips: the 2 opt-in real Claude API tests). After the review fixes `tests/unit/test_study_v2.py` (29, SYNTHETIC data) was re-run and passed; CI runs the whole suite on the PR head.

## Run before that
- Date: 2026-12-23. Sandbox kernel filter (branch `claude/project-thread-qtu9m7`, on main `8231ca7`): `uv run pytest` on PostgreSQL 16 in three parallel parts at `837deb1`: **743 passed, 5 skipped, 0 failed** (skips: 3 real-data tests without datasets here, 2 opt-in real Claude API tests). After the review fixes the sandbox, AI engine and review-regression tests were re-run and passed; CI runs the whole suite on the PR head. New `tests/security/test_sandbox_kernel_filter.py` (27, SYNTHETIC data).

## Run before that
- Date: 2026-12-23. Reinstatement of suspended paper strategies (branch `claude/project-thread-p0dgku`, on main `76e6e58`): `uv run pytest` on PostgreSQL 16 in three parallel parts: **722 passed, 5 skipped, 0 failed** (one test-clock mistake fixed and its file re-run) (skips: 3 real-data tests without datasets here, 2 opt-in real Claude API tests). New `tests/integration/test_reinstatement.py` (SYNTHETIC data).
- Date: 2026-12-23. Full-code review fixes (branch `claude/project-thread-p0dgku`, on main `98f8e31`): `uv run pytest` on PostgreSQL 16, run as three parallel parts on separate databases, **0 failed**; skips are the 3 real-data tests (datasets not built in this container) and the 2 opt-in real Claude API tests. 697 passed, 5 skipped. New `tests/integration/test_review_regressions.py` (SYNTHETIC data); ruff clean. Findings: `docs/evidence/CODE_REVIEW_2026-12-23.md`.

## Run before that
- Date: 2026-12-19. VPS readiness (branch `claude/vps-readiness`, on main `032a463`): `uv run pytest` on PostgreSQL 16 + real datasets **664 passed, 2 skipped, 0 failed** (skips: the 2 opt-in real Claude API tests); new `tests/unit/test_vps_scripts.py` (8, SIMULATED host with labelled command shims); ruff and shellcheck clean. Staging run in CI: `docs/evidence/VPS_READINESS_ACCEPTANCE.md`.

## Run before that
- Date: 2026-12-19. Backup + disaster recovery (branch `claude/backup-dr-verification`, on main `30d3eec`): `uv run pytest` on PostgreSQL 16 (migrations incl. 0013) + real datasets **656 passed, 2 skipped, 0 failed** (skips: the 2 opt-in real Claude API tests); new `tests/integration/test_dr_drill.py` (7), 2 Guardian/retention tests (SYNTHETIC records); ruff, bandit, shellcheck clean. Real drills: `docs/evidence/BACKUP_DR_ACCEPTANCE.md`.

## Run before that
- Date: 2026-12-18. Operational monitoring / System Guardian (branch `claude/project-thread-v9cbuf`, on main `fa240b0`): `uv run pytest` on PostgreSQL 16 (migrations incl. 0012) + real datasets **647 passed, 2 skipped, 0 failed** (skips: the 2 opt-in real Claude API tests); new `tests/unit/test_system_guardian.py` (18, SYNTHETIC data), a dashboard test and a PostgreSQL outbox/append-only regression test; ruff, bandit, frontend tsc + build clean. Real Guardian run on PostgreSQL: `docs/evidence/OPERATIONAL_MONITORING_ACCEPTANCE.md`.

## Run before that
- Date: 2026-12-18. Strategy degradation + replacement (branch `claude/project-thread-shffes`, on main `93d9ec2`): `uv run pytest` on PostgreSQL 16 (migrations incl. 0011 and append-only triggers) **624 passed, 5 skipped, 0 failed** at `30a4f99`; skips: 3 real-data tests (datasets not built in this fresh container) and the 2 usual skips; new `tests/unit/test_degradation.py` (10), `tests/integration/test_strategy_replacement.py` (13), `tests/integration/test_degradation_audit.py` (2) (SYNTHETIC data / SIMULATED returns); ruff clean.

## Run before that
- Date: 2026-12-15. Portfolio optimisation (branch `claude/portfolio-optimisation`, on main `da101f4`): `uv run pytest`
  on PostgreSQL 16 + real data **602 passed, 2 skipped**; new `tests/unit/test_portfolio_optimizer.py` (8), an
  allocation test in `test_paper_hardening.py` and a staged-strategy test in `test_champion_challenger.py`
  (SYNTHETIC data); ruff and bandit clean.

## Run before that
- Date: 2026-12-14. Champion–Challenger (branch `claude/champion-challenger`, on main `0672557`): `uv run pytest` on
  PostgreSQL 16 + real data **591 passed, 1 failed, 2 skipped**; the failure (`test_research_code_never_reads_paper_or_forward_results`:
  research code read the paper enrolment table) was fixed by moving that read into the contest module, and the
  affected files were re-run: paper hardening, Champion–Challenger, research loop, paper promotion and migrations
  (incl. migration 0010 drift and append-only triggers on PostgreSQL) **73 passed**. New
  `tests/integration/test_champion_challenger.py` (16, SYNTHETIC data); ruff and bandit clean.

## Run before that
- Date: 2026-12-14. Autonomous paper promotion gate (branch `claude/autonomous-paper-promotion`, on main `a8b91bb`):
  `uv run pytest` on PostgreSQL 16 + real data **576 passed, 2 skipped**; new `tests/integration/test_paper_promotion.py`
  (18, SYNTHETIC data); ruff clean. PR #20 (`a8d2c74`) and PR #21 (`a8b91bb`) squash-merged with owner approval.

## Previous run
- Date: 2026-12-14. Deployment scripts + download race fix (branch `claude/vps-deploy-prep`, on main `2cb4132`):
  `uv run pytest` on PostgreSQL 16 + real data **553 passed, 2 skipped**; new `tests/unit/test_binance_download.py`
  (7, mocked HTTP, synthetic payloads, incl. 4 concurrent downloads and an empty cached CHECKSUM). `aiq user passwd|role`
  added afterwards: `tests/unit/test_user_cli.py` 3 passed; ruff clean. First real deployment on the owner's laptop
  (Docker Desktop): all services healthy, migrations at 0009.

## Earlier run
- Date: 2026-12-14. Notification-only Telegram (branch `claude/telegram-notifications`, on main `ddaf641`): `uv run pytest` on
  PostgreSQL 16 + real data **546 passed, 2 skipped**; ruff, bandit clean. New `tests/unit/test_notifications.py` (19, test adapter + mocked Telegram API, no
  network). PR #18 squash-merged with owner approval: `ddaf641` (tested head `6afd95d`).

## Run before that
- Date: 2026-12-14. Mandatory preregistered prospective validation (branch `claude/prospective-validation`, after
  two adversarial reviews): `uv run pytest` on PostgreSQL 16 + real data **527 passed, 2 skipped** (opt-in paid
  API), no failures; ruff and bandit clean. New: `tests/unit/test_prospective_validation.py` (33, SYNTHETIC data,
  engineering simulations with a stepped clock), `tests/prospective_support.py` (labelled PASS fixture for
  downstream gate tests); autonomy, registry, ML activation and paper enrolment tests updated for the new gates
  (`docs/evidence/PROSPECTIVE_VALIDATION.md`).
- PR #17 squash-merged with owner approval: `810207a` (tested head `1377fdb`, all CI checks green).

## Run before that
- Date: 2026-12-14. Contamination lineage audit + research lanes (branch `claude/contamination-lineage`, on main
  `7813078`): `uv run pytest` on PostgreSQL 16: **491 passed, 5 skipped** in the worktree without the real-data
  archive, plus the 3 real-data tests run separately with the archive (**3 passed**), i.e. 494 passed, 2 skipped
  (opt-in paid API); ruff clean. New: `tests/unit/test_contamination_lineage.py` (5), lane test in
  `test_information_policy.py`, `test_prospective_lane_uses_contemporary_research_but_never_claims_holdout_independence`.
- Post-merge main `7813078` (PR #16): **487 passed, 2 skipped**, exit 0 (`docs/evidence/POST_MERGE_PR16_ACCEPTANCE.md`).

## Run before that
- Date: 2026-12-14. Contamination policy v1 (branch `claude/information-isolation`, on main `f599ccc`):
  `uv run pytest` on PostgreSQL 16 + real data **485 passed, 2 skipped**, exit 0; ruff clean. New:
  `tests/unit/test_information_policy.py` (22: holdout boundary, literature screening, invalid dates fail closed,
  provider spellings, arXiv latest revision, MI purpose gate, prospective start, strict defaults, loop scan,
  exposure ledger append-only, queued-task re-screening, pre-policy memory not prompted),
  `test_holdout_label_follows_the_exposure_ledger_as_well_as_the_origin`; champion–challenger test asserts the
  supplementary holdout label (`docs/evidence/STATISTICAL_INTEGRITY_ACCEPTANCE.md`).

## Run before that
- Date: 2026-12-14. PR #14 merged by the owner (`468a9b5`, tree = tested `ec40092`, 462 passed locally).
  Follow-up PR #15 (address pinning, relay replay protection, claim-support check): `uv run pytest` on
  PostgreSQL 16 + real data **464 passed, 2 skipped**, exit 0; ruff clean; frontend build OK
  (`docs/evidence/POST_MERGE_PR14_ACCEPTANCE.md`).

## Run before that
- Date: 2026-12-14. Post-merge check of main `8a45dc1` (PR #13 merged by the owner; tree identical to tested
  `6d774e7`): `uv run pytest` on PostgreSQL 16 + real data **431 passed, 2 skipped**; main CI all success
  (`docs/evidence/POST_MERGE_PR13_ACCEPTANCE.md`).
- Branch `claude/project-thread-em1245` (PR #14): `tests/unit/test_market_intelligence.py` 40 passed (new: hostile-source cases incl.
  decompression bombs and 22 internal targets, relay import re-derivation, balanced selection). Real acceptance: 5 real Claude API calls
  (claude-haiku-5-5, 0.049 USD), scheduler, dashboard (`docs/evidence/MARKET_INTELLIGENCE_ACCEPTANCE.md`).
  Full suite on the PR branch after the security-review corrections (PostgreSQL 16, real data): **462 passed,
  2 skipped**, exit 0; ruff clean.

## Run before that
- Date: 2026-12-13 (PR #13 + Market Intelligence), branch `claude/project-thread-em1245`, PostgreSQL 16, real data.
  `uv run pytest`: **431 passed, 2 skipped** (opt-in paid API tests), exit 0; ruff clean.
  New: `tests/unit/test_market_intelligence.py` (9: parsers, XML entity attacks refused, provenance/PIT/dedupe/injection
  flags, PIT accessor never returns future items, append-only, conditions + regime change, analyst citation filter and
  skip/failure handling, `/api/intelligence` separation of observed vs AI + 401 without session).
  Real `aiq intel conditions` on the local real archive: ran, freshness warning (data ends 2026-11-30).
  Real source collection: not reachable from the development container (proxy); CI job `intelligence` (informational)
  runs it on GitHub runners. First real run (commit `c01ec3d`, GitHub Actions job 151251010968): 11 of 12 sources
  OK (coindesk 25, cointelegraph 30, decrypt 37, federal_reserve 20, ecb 15, sec 25, cftc 10, bls_calendar 7,
  fear_greed 2, coinbase_status 40, kraken_status 40 items), gdelt_crypto HTTP 429 (rate limit, then cool-down);
  250 new items, 1 exact duplicate, 5 near-duplicates; a second collection immediately after stored 0 new and
  counted 251 duplicates. Sampled items published weeks before ingestion were correctly marked `prospective_only`.
  Second real run (commit `46e332a`, job 151256172297): all 12 sources OK incl. gdelt_crypto (5 items; its second
  call within seconds got HTTP 429), 255 new, 6 near-duplicates. PIT status: only items ingested within 6 h of
  publication (e.g. 3 coindesk) and the 7 BLS scheduled events are `point_in_time`; the backlog is
  `prospective_only`, as designed. 2 injection flags, both false positives on benign headlines ("private key
  vulnerability", "transfer funds"); flags are informational and shown on the dashboard, nothing is blocked or executed.

## Run before that
- Date: 2026-12-13 (PR #13 security acceptance), branch `claude/project-thread-em1245`, PostgreSQL 16, real data.
  `uv run pytest`: **422 passed, 2 skipped** (opt-in paid API tests), 318 s; ruff and bandit clean.
  New: 12 adversarial tests in `tests/unit/test_api_dashboard.py` (24 total) and
  `tests/integration/test_api_postgres.py` (2: concurrent lockout + single audit chain; concurrent owner-token use).
  Findings and corrections: `docs/evidence/DASHBOARD_ACCEPTANCE.md`.

## Run before that
- Date: 2026-12-13 (dashboard FastAPI + Next.js with RBAC), branch `claude/project-thread-em1245`, Python 3.13,
  PostgreSQL 16, real Binance archive data. Command: `uv run pytest`. Result: **408 passed, 2 skipped** (the 2 opt-in
  real Claude API tests), 360 s. Ruff and bandit (-ll) clean.
- New: `tests/unit/test_api_dashboard.py` (12: auth, lockout + expiry, session expiry, disable revokes, RBAC with
  audited denials, kill-switch release needs an owner signature, audit tamper evidence, empty and seeded modules,
  security headers, live settings refused). Frontend: `tsc --noEmit` clean, `next build` (13 static pages),
  `npm audit --omit=dev` 0 vulnerabilities; headless-Chromium check of all pages on the real local database: no
  console/CSP errors; validation backtest re-run reproduced the ledgered metrics exactly.
- Post-merge check of main (`8590968` + docs commit): **396 passed, 2 skipped**.

## Run before that
- Date: 2026-12-13 (final integration acceptance), commit `c6c9131` on `claude/project-thread-em1245`, Python 3.13,
  PostgreSQL 16 (`AIQ_TEST_DATABASE_URL`), real Binance archive data, pytest 9.2.0.
- Command: `uv run pytest -ra`. Result: **396 passed, 2 skipped** (the 2 opt-in real Claude API tests), 333 s.
  Ruff and bandit (-ll) clean; `aiq secret-scan` 0 hits; pip-audit 0 known vulnerabilities (CI job `security`).
- GitHub Actions (run 49105526385, same commit): lint ✅, security ✅, docker ✅ (image build, Compose startup with
  health checks), market-data ✅ (informational, real public providers); tests: see
  `docs/evidence/FINAL_INTEGRATION_ACCEPTANCE.md` §9.
- New: `tests/security/test_owner_key_security.py` (8: key generation 0600/encrypted, first-use pinning, silent key
  replacement fails closed, signed rotation single use, immediate revocation, 72 h recovery, concurrent single use,
  expiry/scope/lifetime, no private-key use in runtime code); `tests/unit/test_market_data_integrity.py` (16: each
  integrity failure, reference deviation, failover + cool-down, REST paging without credentials, outage, reference
  hour, config wiring); `tests/unit/test_health.py`; 2 billing-pause tests in `test_llm_gateway.py`.
- Found by CI: tests inherited `AIQ_LLM_ENABLED=false` from the runner (13 failures) → scrubbed in `conftest.py`;
  dashboard container crashed on the read-only filesystem → fixed.

## Run before that (integration of PRs #7–#11)
- Date: 2026-12-13 (integration of PRs #7–#11), commit `e2cfa89` on `claude/project-thread-em1245`, Python 3.13,
  PostgreSQL 16 (`AIQ_TEST_DATABASE_URL`), real Binance archive data built locally (`aiq data-build`), pytest 9.2.0.
- Command: `uv run pytest`. Result: **370 passed, 2 skipped** (the 2 opt-in real Claude API tests), 327 s.
  Ruff: all checks passed. Clean install from the lock in a fresh clone (`uv sync --frozen`): 260 unit + security
  tests passed. `aiq secret-scan`: 0 hits. pip-audit on the lock: 0 known vulnerabilities (after cryptography 51.0.1).
- New: `test_oco_protection.py` (18), `test_migrations_and_pool.py` (10), `tests/acceptance/` (3),
  `test_evidence_redaction.py` (2), adoption tests in `test_ai_engine.py` (9), PR #10 tests (5), billing pause (1);
  rewritten `test_autonomy_mode.py` (35) and ML registry tests (31). Details:
  `docs/evidence/INTEGRATED_SYSTEM_ACCEPTANCE.md`.

## Run before that (integration candidate)
- Commit `e85a151` (PRs #7–#11 merged, before corrections): 276 passed, 4 skipped (PostgreSQL on, real data not yet
  built, 2 real-LLM opt-in).

## Run before that
- Date: 2026-12-12 (Full Autonomy Mode switch), Python 3.13, PostgreSQL 16, pytest 9.2.0
- Command: `uv run pytest`. Result: **195 passed, 2 skipped** (opt-in real Claude API tests). Ruff: only the
  pre-existing E501 in `agents/credentials.py`.
- New: `tests/unit/test_autonomy_mode.py` (6 tests: repository default disabled, owner-only authorisation,
  never-autonomous actions, gated promotion and staged capital, fail closed on mandate/limit edits, expiry,
  revocation and kill switch, append-only log).

## Run before that
- Date: 2026-12-12 (§9 ML baselines), Python 3.13, PostgreSQL 16 (`AIQ_TEST_DATABASE_URL`), pytest 9.2.0
- Command: `uv run pytest`. Result: **208 passed, 2 skipped** (the 2 opt-in real Claude API tests). `ruff check src
  tests scripts`: the 1 pre-existing E501 in `agents/credentials.py`, nothing new. `aiq secret-scan`: 0 hits.
- New: `tests/unit/test_ml_baselines.py` (17 tests, SYNTHETIC data, software behaviour only: causal features, label
  alignment, purging/embargo, train-only scaling, deterministic training of all 4 families, search budget, look-ahead
  check of the ML strategy, causal HMM filter, calibration, drift, registry versioning/promotion gate/rollback/tamper
  detection, scheduled drift check with automatic rollback); `tests/integration/test_ml_study.py` (REAL data,
  BTCUSDT 1d: ledger, reproducible versions, no auto-activation, look-ahead check); `machine_learning` added to
  `test_deterministic_core_never_imports_llm_code`.
- Fix found by the full run: hmmlearn's k-means initialisation made HMM parameters differ between runs under load;
  replaced by a deterministic quantile initialisation (`hmm.py`).
- Real run: `aiq ml study` on BTC/ETH 4h + 1d (`docs/ML_BASELINE_REPORT.md`).

## Run before that
- Date: 2026-12-12 22:00 UTC (real Claude API acceptance run), Python 3.13, PostgreSQL 16 (local), pytest 9.2.0
- Command: `AIQ_TEST_DATABASE_URL=postgresql+psycopg://aiq:***@localhost:5432/aiq_test uv run pytest -o addopts=""`
- Result: **162 passed, 2 skipped** on the run branch; **195 passed, 2 skipped** after merging Phase 4 from `main` (the skips are the opt-in real tests). `AIQ_RUN_REAL_LLM_TESTS=1 uv run pytest -o addopts=""
  tests/real` → **2 passed** against the real API. `ruff check src tests scripts`: all checks passed.
  `aiq secret-scan`: 0 hits.
- New regression tests for the 8 defects found by the real runs: `test_clean_makes_datetimes_json_safe_*`,
  `test_schema_violating_output_is_billed_with_request_id`, `test_probe_maps_401_to_auth_error`,
  `test_invalid_output_on_every_model_does_not_pause_ai_research`, `test_pair_spelling_is_normalised_*`,
  `test_grammar_designs_do_not_consume_the_daily_code_budget`; credential isolation fixture in `tests/conftest.py`.
- Date: 2026-12-12 (Phase 4 execution audit / hardening), Python 3.13, pytest 9.2.0
- `AIQ_TEST_DATABASE_URL=postgresql+psycopg://aiq:***@localhost:5432/aiq_test uv run pytest` (PostgreSQL 16, local):
  **243 passed, 2 skipped** (the 2 opt-in real Claude API tests).
- `uv run pytest` (SQLite only): **231 passed, 14 skipped** (12 PostgreSQL tests, 2 real-API tests).
- `ruff check src tests scripts`: only the pre-existing E501 in `agents/credentials.py`.
- New: `tests/unit/test_execution_hardening.py` (17), `tests/integration/test_paper_hardening.py` (18),
  `tests/integration/test_postgres_execution.py` (10, PostgreSQL: concurrency, crash recovery, constraints, rollback,
  kill switch, frozen-config trigger), `tests/integration/test_review_findings.py` (10, independent review R1–R9). Existing paper tests migrated to the new `submit` API; three expectations
  changed on purpose: crashed unsent orders become NOT_SENT instead of being sent, connectivity-loss orders become
  NOT_SENT instead of REJECTED, and fills are strictly causal.
- Mutation check: with the account lock disabled, 2 PostgreSQL concurrency tests fail (double spend, double fill).
- Real data (engineering simulations): parity and multi-strategy replays, pre-fix reproduction
  (`docs/evidence/PHASE4_EXECUTION_AUDIT.md`).

## Run on branch periodic-reports (PR #10, before integration)
- Date: 2026-12-12 (periodic reports), Python 3.13, PostgreSQL 16, pytest 9.2.0
- Command: `uv run pytest`. Result: **193 passed, 2 skipped** (opt-in real Claude API tests). Ruff: only the
  pre-existing E501 in `agents/credentials.py`.
- New: `tests/unit/test_periodic_reports.py` (4 tests, SYNTHETIC records: calendar-aligned periods, figures read
  only from the period, recommendations, idempotent writing, empty database reports nothing invented).
- Real: `aiq report daily` against the development PostgreSQL (`docs/evidence/reports/`).

## Previous run (Phase 4 paper trading)
- Date: 2026-12-12 (Phase 4 paper trading), Python 3.13, SQLite, pytest 9.2.0
- Command: `uv run pytest`. Result: **187 passed, 4 skipped** (2 PostgreSQL tests: `AIQ_TEST_DATABASE_URL` not set in
  this container; 2 opt-in real Claude API tests). `ruff check src tests scripts`: 1 pre-existing E501 in
  `agents/credentials.py`, nothing new.
- New (33 tests, SYNTHETIC data, software behaviour only): `tests/unit/test_paper_venue.py` (18),
  `tests/integration/test_paper_engine.py` (9), `tests/unit/test_portfolio_forward.py` (4), plus `execution` and
  `portfolio` added to `test_deterministic_core_never_imports_llm_code`.
- Fix: `tests/conftest.py` now also removes `AIQ_ANTHROPIC_API_KEY`; with that variable set in the environment two
  existing tests failed (they assumed no credential).
- Real data: parity replay of the paper engine against the backtester on BTCUSDT 1d 2021–2022 (development split),
  and a feed check / step against the live daily archives (`docs/evidence/paper/PAPER_TRADING_EVIDENCE.md`).

## Earlier run (AI research engine)
- Date: 2026-12-12 (AI research engine, PR #3), Python 3.13, PostgreSQL 16 (local), pytest 9.2.0
- Result: **155 passed, 2 skipped** (the opt-in REAL Claude API tests, `tests/real/`, which need
  `AIQ_RUN_REAL_LLM_TESTS=1` and a key). `ruff check src tests`: all checks passed. `aiq secret-scan`: 0 hits.
- New: `tests/integration/test_ai_engine.py` (6, SIMULATED LLM provider + fixture literature),
  `tests/security/test_sandbox.py` (13, real process isolation), `tests/security/test_credentials.py` (8),
  gateway tests for pause/resume, escalation, per-agent accounting and atomic concurrent budget reservations.
- Real runs: connector calls, sandbox isolation, no-key runtime (`docs/evidence/AI_RESEARCH_EVIDENCE.md`).

## Earlier run
- Date: 2026-12-12 (Continuous Autonomous Research Loop), Python 3.13.18, PostgreSQL 16.15 (local), pytest 9.2.0
- Command: `AIQ_TEST_DATABASE_URL=postgresql+psycopg://aiq:***@localhost:5432/aiq_test uv run pytest`
- Result: **121 passed, 0 failed, 0 skipped** (about 46 s). `ruff check src tests`: all checks passed.
- New: `tests/integration/test_research_loop.py` (10 tests, SYNTHETIC data, software behaviour only),
  `tests/unit/test_research_generator.py` (7 tests) and two ledger concurrency regression tests (SQLite, PostgreSQL)
  for a hash-chain fork found during the first real-data run.
- Real-data evidence of the loop running on its own, including a `kill -9` and restart: `docs/evidence/AUTONOMY_EVIDENCE.md`.
- No test calls the real Claude API. LLM behaviour is tested with scripted fake providers.
- Orchestrator smoke run (scheduler → tasks → handlers): `system_health` succeeded. `alpha_discovery` with the LLM
  disabled ended DEAD (permanent: "LLM use is disabled") after one attempt, with no retries and no spend.

## Coverage of §21 acceptance criteria
| Criterion | Status | Test |
|---|---|---|
| Reproducible backtest execution | ✅ | `test_backtests_are_reproducible[*]`, `test_end_to_end_research_is_reproducible_and_audited` |
| Correct strategy registration | ✅ | `test_registration_and_logged_transitions`, `test_duplicate_and_failed_hypotheses_are_blocked` |
| Persistent autonomous workflow state | ✅ | `test_restart_recovery_reclaims_expired_lease`, `test_scheduler_is_idempotent_per_period_across_restarts` |
| Correct transaction cost accounting | ✅ | `test_transaction_cost_accounting_is_exact` |
| Look-ahead bias detection | ✅ | `test_leaky_strategies_are_detected[*]`, `test_library_strategies_are_causal[*]` |
| Deterministic risk rejection | ✅ | `test_deterministic_rejections[*]`, `test_missing_data_fails_closed` |
| Prevention of duplicate orders | 🧪 | `test_duplicate_client_order_id_rejected`, `test_duplicate_client_order_id_is_refused_by_venue`, `test_submit_is_idempotent_and_rounds_precision`, `test_lost_response_is_found_by_client_id_not_resent`, `test_rerunning_a_step_creates_no_duplicate_orders_and_restart_resumes` |
| Partial fill handling | 🧪 | `test_partial_fills_continue_over_bars_until_filled`, `test_partial_fill_then_cancel_keeps_fills_and_releases_funds`, `test_partial_fills_in_engine_and_stale_remainders_cancelled` |
| Restart recovery | ✅ | `test_restart_recovery_reclaims_expired_lease`, `test_crash_loop_ends_dead` |
| Stale market data handling | ✅ | `test_deterministic_rejections[stale]`, `test_stale_data_means_no_trade`; real: 1h/4h archive data is stale → NO TRADE (`feed_check_real.json`) |
| Exchange connectivity failure | 🧪 | `test_connectivity_loss_marks_unknown_engages_kill_switch_and_resolves`, `test_network_errors_are_retried_with_bounded_backoff`, `test_rate_limited_submit_waits_and_succeeds`, `test_feed_outage_is_no_trade_and_engine_recovers`, `test_archive_feed_verifies_checksums_and_fails_closed` |
| LLM provider failure handling | ✅ | `test_transient_errors_retry_then_fallback_model`, `test_provider_outage_raises_unavailable_and_is_recorded`, `test_fatal_error_and_invalid_output_skip_to_next_model`, `test_deterministic_core_never_imports_llm_code[*]` |
| API spending limit enforcement | ✅ | `test_daily_spending_cap_blocks_before_sending`, `test_monthly_spending_cap`, `test_per_agent_token_budget` |
| Emergency trading suspension | ✅ | `test_kill_switch_modes`, `test_kill_switch_is_durable_and_owner_only`, `test_kill_switch_flatten_and_cancel`, `test_reconciliation_mismatch_is_incident_and_halts` |
| Prevention of unauthorized live activation | ✅ | `test_unauthorized_live_activation_is_blocked`, `test_live_mode_fails_closed` |
| Resistance to malicious external instructions | ✅ (structural) | `tests/security/test_prompt_injection.py`: tag spoofing, extra action fields rejected, out-of-scope ideas rejected, dangerous tools ungrantable, audit of denials. LLM-side resistance with a real model is not yet measured. |
| Tamper-evident experiment records | ✅ | `test_experiment_ledger_is_tamper_evident`, `test_postgres_append_only_triggers`, `test_concurrent_ledger_appends_never_fork_the_chain`, `test_postgres_concurrent_ledger_appends_never_fork` |
| Holdout protection | ✅ | `test_holdout_requires_ledgered_access`, `test_champion_challenger_uses_holdout_once_and_ledgers_it`, holdout untouched in `test_no_trade_does_not_stop_research_next_cycle_starts_automatically` |
| NO TRADE does not end research; next cycle starts automatically | ✅ | `test_no_trade_does_not_stop_research_next_cycle_starts_automatically` (3 cycles, no user input, watchdog no-op while the next cycle is scheduled) |
| Failure analysis drives new, distinct candidates | ✅ | `test_failure_analysis_derives_explicit_adjustments`, `test_generator_plans_untested_diverse_and_reproducible_candidates`, `test_behavioural_duplicate_detection` |
| Restart recovery mid-cycle, idempotent handlers | ✅ | `test_restart_recovery_resumes_a_cycle_after_a_crash`, `test_crash_inside_research_cycle_handler_is_idempotent`, `test_watchdog_repairs_a_cycle_whose_tasks_all_died` |
| Research budgets | ✅ | `test_research_budget_exhaustion_pauses_exploration_but_not_the_loop`, `test_daily_cycle_cap_defers_the_chained_cycle` |
| Monitoring / replacement of existing strategies | ✅ | `test_monitor_rejects_validated_strategy_that_no_longer_passes`, `test_champion_challenger_uses_holdout_once_and_ledgers_it` |
| External sources and LLM proposals (untrusted) | ✅ | `test_llm_grammar_proposals_join_the_next_cycle_through_the_same_validation`, `test_literature_material_is_stored_untrusted_and_outages_do_not_stop_the_loop`, `test_arxiv_parser_refuses_xml_entity_attacks` |

## Files
`tests/unit/` 89, `tests/integration/` 13, `tests/security/` 19 (counts include parametrised cases). Tests that use synthetic
data label it as such (`tests/conftest.py::synthetic_ohlcv`). Synthetic data is never used for research results.
