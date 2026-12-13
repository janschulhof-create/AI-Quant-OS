# Integrated system acceptance — PRs #7–#11 (2026-12-13)

Owner request: integration review, security hardening and continuous implementation (project thread, 2026-12-13
07:42 UTC). Branch `claude/project-thread-em1245`, based on `main` at `af358ab`. Nothing was merged into `main`;
merging needs the owner's explicit authorisation.

Labels used below: **REAL** = real market data / real external system; **SIM** = simulated venue or synthetic data
(software behaviour only, not trading evidence); **MOCK** = scripted LLM provider.

## 1. Integration order and commits

| Step | Commit | Content |
|---|---|---|
| main | `af358ab` | starting point (PR #6 merged) |
| PR #7 merged | `a807337` | real Claude API acceptance run |
| PR #8 merged | `60e25ba` | paper execution hardening |
| PR #10 merged | `758d2fe` | periodic reports |
| PR #9 merged | `9fbae8b` | ML baselines |
| PR #11 merged | `e85a151` | Full Autonomy Mode switch — **integration candidate** (276 passed, 4 skipped) |
| PR #11 corrections | `369e500` | signed owner authorisation, log integrity, trusted evidence |
| PR #9 corrections | `01a4322` | DB-authoritative ML registry, authenticated artifacts |
| PR #8 corrections | `06b3de3` | OCO protection, suspension policy, migrations, pool liveness |
| PR #10 corrections | `8598e42` | catch-up, atomic writes, TWR, data freshness |
| PR #7 corrections | `e2c4be6` | automatic research adoption, redaction, citations, `aiq db` |
| Acceptance | `e2cfa89` | billing-aware AI pause, combined acceptance tests |

Merge conflicts appeared only in `CHANGELOG.md`, `PROGRESS.md`, `REQUIREMENTS_TRACEABILITY_MATRIX.md`,
`TEST_REPORT.md` (union-resolved, no evidence dropped) and `src/aiq/cli.py` (both `report` and `autonomy` kept).
Shared surfaces were checked: CLI sub-commands, runtime task handlers (`periodic_reports`, `paper_*`,
`ml_drift_check`, AI tasks), schedules (`config/schedules/default.yaml`), DB models (all registered in
`src/aiq/schema.py`, one Alembic baseline), configuration files and docs.

**Tested commit for the final full run: `e2cfa89`** — 368 tests on PostgreSQL 16 + real data, see §4.

## 2. Findings per PR

### PR #11 — Full Autonomy Mode (merge-blocking findings: all fixed)
| Finding | Reproduced | Root cause | Correction | Regression tests |
|---|---|---|---|---|
| Log integrity: `verify_log` compared links only; concurrent appends could fork; rows editable | yes (raw-SQL edit passed verification) | hash not recomputed from content; no uniqueness; ORM-only guard | `record_hash` recomputed from canonical content; UNIQUE `prev_hash`; appends under `autonomy:mandate` lock; PostgreSQL append-only trigger | `test_autonomy_mode.py`: raw-SQL tamper, concurrent authorise, trigger |
| `Actor.OWNER` / `--i-am-the-owner` were proof of ownership | yes | label-based authorisation | `security/owner_auth.py`: Ed25519 tokens (action, exact scope, expiry ≤ 7 d, single-use nonce); public keys only in `config/owner_keys.yaml` (empty = fail closed); flag removed; sandbox rejects signing imports | signature/scope/expiry/replay/attacker-key tests; CLI flag absent |
| Caller-supplied evidence (`validation_passed`, `auditor_ok`, `forward_days`, allocations, live counts) trusted | yes | evidence passed as kwargs | `check()` takes no evidence; reads registry, Critic transition, verified ledger, frozen paper enrolment, `forward_evidence` written by the paper auditor (age-limited); allocations journalled in `autonomy_allocations` | trusted-evidence tests (stale/missing/mismatching config hash) |
| Config not validated; kill switch unknown = OK; revocation not atomic | yes | plain dict; default NORMAL | pydantic `AutonomyConfig` (finite, non-negative, consistent stages); kill switch unreadable → SUSPENDED; `execute()` decides+records atomically under the lock; `permits_live` re-checks | parametrised invalid-config, kill-switch-unavailable, revocation-in-flight |
Remaining limitations: no live venue exists, so promotion to live is always denied; key management on the owner's
machine is the owner's responsibility. **Merge readiness: ready.** Defaults: disabled, `live_venue_available: false`,
`max_capital_usd: 0` (`test_live_execution_is_impossible`).

### PR #9 — ML baselines
| Finding | Reproduced | Root cause | Correction | Tests |
|---|---|---|---|---|
| Registry trusted a hash stored next to the artifact; joblib/pickle loaded from editable paths | yes (substituted artifact + matching sidecar hash loaded) | file-based registry | DB-authoritative `ml_models`/`ml_evaluations`/`ml_events` (append-only, chain per model, UNIQUE(model_key, prev_hash)); load only if sha256 == DB digest, inside the model root, no symlink; atomic 0600 writes | malicious pickle, symlink, path escape, digest mismatch |
| Activation trusted an editable `eligible` flag | yes | flag stored in manifest | decision recomputed from stored promotion inputs with current gates; bound to artifact/manifest digest, dataset, feature/protocol/config versions, evaluation age, ledger records; production scope owner-signed | parametrised fail-closed (missing, stale, inconsistent) |
| Rollback could re-activate a rejected/corrupted version | yes | no revalidation | every target revalidated; skipped ones recorded; none eligible → suspend (NO TRADE) | rollback revalidation, chain tamper |
| Concurrency | — | — | single transactions under named locks | concurrent activation test |
| Methodology: selection on inspected validation data; cross-run multiple testing | partly | global config selection; prior runs not counted | nested per-fold selection in walk-forward; prior ML configs added to the DSR trial count; ledgered validation-look budget per market (10); holdout untouched; thresholds unchanged | `test_ml_study.py` (REAL data) incl. `test_validation_reuse_budget_refuses_further_looks` |
Remaining: the committed study report (`docs/ML_BASELINE_REPORT.md`) is protocol v1; a v2 re-run consumes validation
looks and is queued as research work. No model is eligible. **Merge readiness: ready.**

### PR #8 — Paper execution hardening
| Finding | Reproduced | Root cause | Correction | Tests |
|---|---|---|---|---|
| Stop → exit hand-over gap within one bar | yes (stop reduced at decision, exit fills next open) | exit reserved the stop's units at decision time | OCO exits share the stop's units; the stop shrinks only on confirmed exit fills; stop fills trim linked exits; cancel cascades; amend cannot orphan exits; per-stop OCO exit + plain exit for uncovered units | `test_oco_protection.py` (18): partial fill, simultaneous trigger, gap, rejected/oversize/double-claim, crash between acceptance and fill, restart, reconciliation |
| Pool liveness (R10) | yes (pool_size=1 → timeout) | authoriser / kill-switch refresh opened a second connection inside the locked transaction | both read through the locked session; venue has its own pool | `test_locked_execution_path_needs_no_second_pooled_connection` |
| No migrations ("drop and recreate") | yes | `create_all` only | Alembic, additive-only (`0001_baseline`, `0002`, `0003`); legacy DBs verified then stamped; advisory lock; `AIQ_DB_AUTO_MIGRATE=0` fails closed; `aiq db current|upgrade|backup`; `docs/BACKUP_AND_RECOVERY.md` | `test_migrations_and_pool.py` (10): additive scan, no drift, legacy stamp keeps records, mismatching legacy fails closed, concurrent upgrades, DB role, backup round trip |
| Concurrent service start-up raced on guard DDL | found by the new test (`tuple concurrently updated`) | `CREATE OR REPLACE FUNCTION` from several processes | guard DDL under a transaction advisory lock | same test, 3 consecutive runs |
Owner policy implemented: aggregate planned-risk cap stays 1 % (derived); strictly risk-reducing orders allowed in
suspensions (positive quantity, existing position, ≤ free holding: no increase, no reversal); HALT_NEW_ORDERS keeps
protective orders; CANCEL_AND_HALT cancels risk-increasing orders and keeps stops; FLATTEN sends OCO exits; removing
stops needs an owner-signed `kill_switch.cancel_all_protective` token and logs the consequence. Stops do not guarantee
a maximum loss (gaps). Real money stays disabled. **Merge readiness: ready.**

### PR #10 — Periodic reports
| Finding | Correction | Tests |
|---|---|---|
| No catch-up after downtime | oldest-first catch-up bounded at 14 daily / 8 weekly / 6 monthly | `test_bounded_catch_up_writes_missed_periods_oldest_first` |
| Non-atomic writes, concurrent writers | temp + fsync + rename, JSON before the Markdown marker, exclusive lock | crash and 6-thread concurrency tests |
| Period metrics mixed with current health | separate "Current operational health" section | daily report test |
| Data freshness only for 1d per symbol | every active symbol/timeframe (universe + active enrolments) | freshness test |
| Returns from the first snapshot inside the period; deposits counted as profit | boundary snapshot; time-weighted, `capital_flows` excluded | TWR test (+1 %, deposit, −1 % → 1.01·0.99−1) |
| Unrelated `reports/ml/ml_study_*.json` in the PR | removed (evidence copy remains in `docs/evidence/ml/`) | — |
Compatible with the paper and ML registries (same DB, read-only queries). Telegram/e-mail later.
**Merge readiness: ready.**

### PR #7 — Real AI research
| Finding | Result |
|---|---|
| Secrets / sensitive data in committed evidence and history | No credential anywhere (scan of evidence + `git log -p --all`). Provider request/message ids and container paths redacted (stable hashes); export script redacts; `test_evidence_redaction.py`. The original ids stay in the PR #7 branch history: **squash-merge** the integration PR. |
| Citations genuine | `scripts/verify_citations.py`: 3 GENUINE (Crossref ×2, OpenAlex), 0 not found, 0 title mismatch, 6 UNVERIFIED (anonymous GitHub API refused here; all six came from successful searches during the runs). `docs/evidence/real_llm/citation_verification.json` |
| Cycles vs full pipeline | 7 research cycles completed; **2** full pipeline completions (code → sandbox → optimisation → validation → Critic); table in `REAL_AI_AUTONOMY_EVIDENCE.md` §1a |
| Automatic adoption | `research/adoption.py`: validated components adopted into the isolated experimental research registry without owner approval when all checks pass; no lifecycle/paper/live/risk effect; failures stay with the owner; hash-chained log; tests incl. 7 fail-closed cases |
| Budget | unchanged 2 USD/day, 30 USD/month |
**Merge readiness: ready.**

## 3. Combined acceptance (§7)
| Check | Result | Evidence |
|---|---|---|
| Clean install from lock | ✅ fresh clone of `e2c4be6`, `uv sync --frozen`, 260 unit+security tests passed | this document |
| Docker image build | ⛔ blocked: `apt-get` cannot reach deb.debian.org (network allow-list); verify on the owner host | `integration/docker_build_blocked.txt` |
| PostgreSQL 16 + migrations | ✅ fresh, legacy and concurrent upgrades | `test_migrations_and_pool.py` |
| Full test suite | ✅ see §4 | `docs/TEST_REPORT.md` |
| Concurrent research + paper execution (SIM, one PG DB) | ✅ no deadlock/error, ledger verified, every step reconciled, holdout untouched | `tests/acceptance/test_integrated_acceptance.py` |
| Real Claude API within budget | ⛔ **account has no credit**: HTTP 400 "credit balance is too low" (0 USD spent). Found a defect: treated as bad output, all fallback models tried, AI stayed ACTIVE → fixed (`PAUSED_BILLING`), re-verified for real | `integration/real_api_check_{before,after}_fix.json` |
| AI discovery beyond the grammar; continuation after NO TRADE | ✅ REAL (2026-12-12 run, PR #7) + MOCK regression tests | `REAL_AI_AUTONOMY_EVIDENCE.md` |
| ML registry integrity | ✅ | `test_ml_baselines.py` |
| Portfolio / risk reservations, paper execution, reconciliation | ✅ SIM + PG concurrency | `test_postgres_execution.py`, `test_paper_engine.py` |
| Protective stop lifecycle | ✅ SIM | `test_oco_protection.py`, `test_paper_hardening.py` |
| Crash / restart recovery | ✅ SIM | `test_pg_restart_recovery_never_retransmits`, OCO crash tests, orchestrator lease tests |
| Periodic reports | ✅ | `test_periodic_reports.py` |
| Holdout protection | ✅ 0 accesses in every run; `HoldoutLocked` tests | `test_splits_and_critic.py`, acceptance test |
| Secret scanning | ✅ `aiq secret-scan`: 266 files, 0 hits | — |
| Dependency scanning | ✅ pip-audit on the lock: cryptography 46.0.3 had advisories → 51.0.1, now 0 known | — |
| Authorisation boundary | ✅ | `test_autonomy_mode.py`, `test_registry.py`, owner-token tests |
| Live execution impossible | ✅ | `test_live_execution_is_impossible`, `test_live_mode_fails_closed` |

No strategy, return or trade in this document is fabricated; SIM results are software checks only.

## 4. Full test run
See `docs/TEST_REPORT.md` (entry 2026-12-13): commit `e2cfa89`, PostgreSQL 16 (`AIQ_TEST_DATABASE_URL`), real
Binance archive data built locally, ruff clean.

## 5. Open items for the owner
1. Top up the Anthropic API account (caps unchanged); AI research resumes automatically.
2. Allow a fresh public market-data host (1h/4h paper trading and prospective forward validation depend on it).
3. Merge: squash-merge the integration PR (it supersedes #7–#11), then close #7–#11.
4. Owner key: generate on your own machine (`aiq owner keygen`) and add the public key to `config/owner_keys.yaml`;
   until then every owner-only action fails closed.
