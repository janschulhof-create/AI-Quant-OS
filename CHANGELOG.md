# Changelog

## Unreleased
- Dashboard redesign: Czech interface, light and dark theme, phone layout, the market holding account first; charts with
  a period switch, CZK or %, a comparison with equities only and a value readout; tables that sort, search and open a row
  in full; a visible warning when data could not be refreshed. `/api/holding` also returns the values of each day.
- Sign-in returns to the page that was asked for (only this app's own pages; anything else opens the start page).
- PR #44 squash `49a5198`.
- Market holding account: paper calculation of 60 % world equities and 40 % CZK cash, outside the strategy registry, orders and risk
  engine (`docs/MARKET_HOLDING.md`, migration 0015, dashboard page, monthly report section, `aiq holding`).
- PR #42 squash `7c1ef71`. Study v2-007 evaluated once: 0 of 1 passed, NO TRADE (`docs/evidence/STUDY_V2_007.md`)
- Study v2-007 prepared: currency value by real exchange rates, 13 currency futures, 1 hypothesis (`docs/STUDY_PROTOCOL_V2.md`
  section 15); reader for exchange rates and consumer prices as known on each day.
- PR #40 squash `02fcef1`. Study v2-006 evaluated once: 0 of 1 passed, NO TRADE (`docs/evidence/STUDY_V2_006.md`)
- Study v2-006 prepared: stock portfolios built with company accounts, long minus short, 1 hypothesis (`docs/STUDY_PROTOCOL_V2.md`
  section 14). The long-short study backtester can replace a share of a position and end a trade on a roll day.
- PR #38 squash `e0f64ad`. Study v2-005 evaluated once: 0 of 1 passed, NO TRADE (`docs/evidence/STUDY_V2_005.md`)
- Study v2-005 prepared: trend and carry on 105 futures markets, long and short, 1 hypothesis (`docs/STUDY_PROTOCOL_V2.md` section 13);
  futures reader and long-short backtester for studies only, no order path. Data survey in `docs/DATA_SURVEY_2026-12-29.md`.
- Fewer failed Claude calls: output limits of market_intelligence (2,500 to 5,000), strategy_developer (6,000 to 12,000)
  and quant_research (5,000 to 8,000) leave room for the model's thinking; descriptive text
  a little too long no longer rejects a paid reply; after a cut-off the fallback model thinks one step less
  (`docs/evidence/LLM_OUTPUT_FAILURES_2026-12-28.md`). USD caps and per-agent daily token budgets are unchanged.
- PR #35 squash `c3071cb`. Study v2-004 evaluated once: 0 of 1 passed, NO TRADE (`docs/evidence/STUDY_V2_004.md`)
- Study v2-004 prepared: the momentum rule of v2-003 on 45 stock portfolios outside the US, 1 hypothesis
- PR #34 squash `fc85002`. Study v2-003 evaluated once: 0 of 2 passed, NO TRADE (`docs/evidence/STUDY_V2_003.md`)
- Study v2-003 prepared: 49 US industry portfolios 1971-2024 from the Kenneth R. French library, 2 hypotheses
  (`docs/STUDY_PROTOCOL_V2.md` section 10).
- PR #32 squash `56ac3fe`. Study v2-001 registered and evaluated once on real data: 0 of 6 hypotheses passed, NO TRADE
  (`docs/evidence/STUDY_V2_001.md`).
- PR #33 squash `d15acfc`. Study v2-002 evaluated once: 0 of 3 passed, NO TRADE (`docs/evidence/STUDY_V2_002.md`): order flow and perpetual funding rates, 100 coins, 3 hypotheses
  (`docs/STUDY_PROTOCOL_V2.md` section 9). `aiq study ... --study <id>`. The v2-001 panel keeps its dataset id.

## 0.19.0 — 2026-12-27 (study protocol v2)
- Owner decision: the mass search on BTC/ETH is paused (`historical_search.paused`), because 265 strategies had used up the
  2023-2024 validation period (`docs/evidence/VALIDATION_FAILURE_ANALYSIS_2026-12-26.md`).
- Study protocol v2 (`docs/STUDY_PROTOCOL_V2.md`): point-in-time panel of 464 USDT pairs including delisted ones, multi-asset
  backtester, 6 fixed portfolio hypotheses, registration in the ledger, one evaluation per study. `aiq study
  data|register|run|status`. Thresholds, risk limits, holdout and trading are unchanged. No real result exists yet.

## 0.18.0 — 2026-12-23 (sandbox kernel filter)
- PR #30 squash `8231ca7`: reinstated paper strategies start from zero (merge record in
  `docs/evidence/CODE_REVIEW_2026-12-23.md`).
- AI-written strategy code runs under a mandatory seccomp filter that also works in an unprivileged container: no files,
  sockets, processes, signals or new native code. A host that cannot enforce it runs no AI code and makes no paid code
  generation call. One supervisor process per request; strategy replies are validated as untrusted. `aiq sandbox-check`,
  also in the CI `docker` job. Review: 7 findings fixed (`docs/evidence/SANDBOX_KERNEL_FILTER.md`).

## 0.17.0 — 2026-12-19 (VPS deployment readiness)
- PR #27 squash `032a463`: verified backups and restore drills (merge record in `docs/evidence/BACKUP_DR_ACCEPTANCE.md`).
- Read-only host readiness audit `infrastructure/vps/preflight.sh`, managed host schedule `install_cron.sh`
  (Guardian dead-man, daily verified backup, monthly drill); `deploy.sh` stops on an unverifiable pre-update dump and
  drills + audits after every update; `dr_drill.sh --no-deps`; CI `docker` job runs the drill and the audit on the
  staging stack. Review: 2 high, 7 medium, 9 low fixed.

## 0.16.0 — 2026-12-19 (backup and disaster recovery)
- PR #26 squash `30d3eec`: System Guardian (merge record in `docs/evidence/OPERATIONAL_MONITORING_ACCEPTANCE.md`).
- Verified backups (pre-dump fingerprint + SHA-256 manifest) and automated restore drills into scratch databases
  with schema, row, trigger, hash-chain-head and kill-switch verification (`src/aiq/dr.py`, `aiq db
  backup|drill|prune`, `infrastructure/vps/dr_drill.sh`); append-only `dr_events` (migration 0013); Guardian check
  `backups` (`config/guardian.yaml` v2). Review: 2 medium, 6 low fixed.

## 0.15.0 — 2026-12-18 (operational monitoring)
- PR #25 squash `fa240b0`: strategy degradation detection and automatic replacement (merge record added to
  `docs/evidence/STRATEGY_DEGRADATION_ACCEPTANCE.md`).
- §6.14 System Guardian (`monitoring/guardian.py`, `config/guardian.yaml` v1, migration 0012 `guardian_runs` +
  index `tasks(kind, created_at)`): deterministic health checks, append-only run records, alerts on change through
  the notification outbox, bounded recovery; `aiq guardian check|status|history`; dashboard Operations section and
  Command Center alerts. The hourly `system_health` task now runs the Guardian.
- Fixed: the dashboard never listed failed tasks (queried a non-existent `FAILED` status; failed tasks are `DEAD`),
  and execution `incident` events were missing from the active alerts. `roles.sql` now also protects the
  degradation tables.

## 0.14.0 — 2026-12-15 (portfolio optimisation)
- PR #23 squash `da101f4`: Champion–Challenger forward contests; owner laptop updated to `da101f4` (migration 0010).
- §6.10 risk-budget portfolio optimiser (`portfolio/optimizer.py`, `config/portfolio.yaml` v1, `config/paper.yaml`
  v3): equal risk contribution on a shrunk daily covariance of the traded symbols, hard risk-limit caps applied last,
  inverse-volatility fallback. §26 staged capital: non-champions (challengers) trade at a quarter of a full risk
  budget until they win their contest. Allocation report in every paper step. Review: 2 high, 2 medium fixed.

## 0.13.0 — 2026-12-14 (Champion–Challenger)
- PR #22 squash `0672557`: autonomous paper promotion gate.
- §26 Champion–Challenger: a challenger no longer replaces the paper champion on historical evidence. It paper-trades
  next to the champion and a frozen forward contest (`config/champion_challenger.yaml` v1: 90 days, alpha 0.05,
  ≥60 days, ≥30 effective observations) is decided once at its scheduled end by a paired Newey–West test, a
  drawdown limit, the challenger's prospective status and a NORMAL kill switch. Loser RETIRED by the Auditor; paper
  roles only. Append-only `champion_challenger_contests` / `_decisions` (migration 0010), daily task
  `champion_challenger`, `aiq contests`. Adversarial review: 4 high and 6 medium findings fixed.

## 0.12.0 — 2026-12-14 (autonomous paper promotion)
- PR #21 squash `a8b91bb`: replaced API key skips the auth cool-down.
- Deterministic paper-promotion gate (`registry/promotion.py`, `config/promotion.yaml` v1): the research loop
  promotes VALIDATED → PAPER_TRADING only when the latest ledgered verdict approves exactly this configuration under
  the current thresholds, the verdict is fresh, no AI Critic veto, the version is unchanged, the kill switch is
  NORMAL, capacity allows and live trading is impossible. Evaluated before the holdout confirmation and again before
  the transition; every decision is ledgered. `aiq promotion`. Verdicts now record the validation-threshold digest.

## 0.11.2 — 2026-12-14 (key rotation)
- PR #20 squash `a8d2c74`: deployment scripts, download race fix, `aiq user passwd|role`.
- LLM gateway: an auth failure pauses only the credential it was seen with (non-secret fingerprint marker); a
  replaced API key is probed immediately instead of waiting out the 1 h cool-down. Found in the laptop deployment.

## 0.11.1 — 2026-12-14 (deployment)
- PR #19 squash `2cb4132`: notification-only Telegram.
- Scripted VPS deployment (`infrastructure/vps/bootstrap.sh`, `deploy.sh`), shellcheck in CI, guide §7/§12 updated.
- `aiq user passwd <name>` (change password, revokes the user's sessions) and `aiq user role <name> --role R`.
- Fix: Binance archive downloads write archives and CHECKSUM files atomically under a per-symbol/timeframe lock and
  refetch an empty or malformed cached CHECKSUM. A concurrent manual `data-build` and scheduled `data_refresh`
  previously read a half-written CHECKSUM and failed with IndexError (found in the first local Docker deployment).

## 0.11.0 — 2026-12-14 (notifications)
- PR #18 squash `ddaf641`: mandatory preregistered prospective validation.
- Notification-only Telegram (`src/aiq/notifications.py`, migration 0009, scheduled `notify_dispatch`, `aiq notify`).
- Task errors are redacted before they are stored; Telegram bot tokens added to the secret patterns.

## 0.10.0 — 2026-12-14 (prospective validation)
- PR #17 squash `810207a`: contamination lineage audit, research lanes.
- Mandatory preregistered prospective validation (`validation/prospective.py`, migration 0008): every production
  path (lifecycle LIVE_CANDIDATE/LIVE_APPROVED/ACTIVE, ML production activation) needs a genuine PASS of the exact
  version under the current configuration.
- Fix: paper enrolment now reads the research key `oos_max_dd`, so drawdown checks run.

## 0.9.0 — 2026-12-14 (statistical integrity)
- PR #15 (squash `f599ccc`): Market Intelligence connection pinning, relay replay protection, claim-support check.
- Data contamination and research provenance policy v1 (`docs/DATA_CONTAMINATION_POLICY.md`): information classes,
  literature screening before memory/prompts, MI purpose gate, append-only exposure ledger (migration 0007),
  holdout results labelled supplementary robustness evidence only. PR #16 squash `7813078`.
- Contamination lineage audit (`aiq provenance audit`, `scripts/audit_lineage_export.py`) with inheritance to derived
  artefacts; historical and prospective research lanes (separate memory namespaces, literature access, labels).
- CI: a failing third-party apt source no longer aborts the tests job.

## 0.8.0 — 2026-12-14 (dashboard, Market Intelligence)
- PR #13 (merged `8a45dc1`): FastAPI + Next.js dashboard, users/roles/sessions/audit, HttpOnly cookie + CSRF,
  adversarial security review (11 findings fixed), Market Intelligence (§6.8) with provenance and point-in-time status.
- PR #14: Market Intelligence fetch hardening (SSRF guard, redirects refused, streamed size cap), balanced agent input,
  `aiq intel export` + relay import, real end-to-end acceptance, dashboard badge/order fixes.

## 0.7.0 — 2026-12-13 (integration of PRs #7–#11, security hardening)
Integration branch `claude/project-thread-em1245`; evidence `docs/evidence/INTEGRATED_SYSTEM_ACCEPTANCE.md`.
- Owner authorisation boundary: Ed25519-signed, scoped, expiring, single-use owner tokens (`security/owner_auth.py`,
  `aiq owner keygen|sign|binding`); `--i-am-the-owner` removed; owner-only actions fail closed without a key.
- Full Autonomy Mode: recomputed hash chain, unique prev_hash, DB lock, append-only trigger, trusted evidence only,
  schema-validated config v2, atomic allocations, kill switch unknown → SUSPENDED.
- ML registry: DB-authoritative and append-only; artifacts loaded only when the DB digest matches; activation
  re-derives the decision with current gates; production activation owner-signed; rollback revalidates or suspends;
  protocol `ml-eval-v2` (nested selection, validation-look budget, cross-run trial count).
- Paper execution: OCO exits keep the protective stop until they fill; owner suspension policy (stops kept, strictly
  reducing orders only, signed cancel-all of protection); R10 pool liveness fixed.
- Versioned PostgreSQL migrations (Alembic, additive, legacy stamping, advisory lock), least-privilege runtime role,
  `aiq db current|upgrade|backup`, `docs/BACKUP_AND_RECOVERY.md`.
- Reports: bounded catch-up, atomic locked writes, period vs current health, freshness per symbol/timeframe,
  time-weighted returns excluding external capital flows.
- Research: automatic adoption of validated components into the isolated experimental research registry
  (`research/adoption.py`, `aiq grammar registry|auto-adopt|retire`); evidence redaction; citation verification.
- LLM gateway: exhausted credit balance → `PAUSED_BILLING` (real finding), no fallback storm.
- cryptography 51.0.1 (pip-audit clean).

## 0.6.3 — Full Autonomy Mode switch (§26, PR #11)
- `risk/autonomy.py`, `config/autonomy.yaml` (disabled by default), `aiq autonomy status|authorize|revoke`:
  owner-only, mandate- and risk-limits-bound, expiring, revocable authorisation in an append-only hash-chained log;
  actions that raise capital, change limits, enable leverage/shorts or expand permissions are never autonomous.

## 0.6.2 — periodic reports (§18, PR #10)
- `monitoring/reports.py`: daily / weekly / monthly operating reports (Markdown + JSON) from the real platform state,
  with rule-based recommended actions. Scheduled `periodic_reports` (hourly tick, idempotent per closed period),
  CLI `aiq report daily|weekly|monthly|due`.

## 0.6.1 — 2026-12-12 (§9 machine-learning baselines, PR #9)
- `src/aiq/machine_learning/`: causal features, next-open-aligned labels, purged k-fold and purged walk-forward CV
  with embargo, logistic regression / Random Forest / LightGBM / XGBoost, Gaussian HMM with a causal forward filter,
  bounded seeded hyperparameter search, calibration and importance diagnostics, promotion decision (hard gates + DSR
  + incremental value vs buy & hold, SMA-200, exposure-matched and simpler ML), content-addressed model registry with
  hash-chained events and rollback, PSI drift monitoring with automatic rollback (`ml_drift_check`, daily).
- CLI `aiq ml study|models|activate|rollback|drift`. Config `config/ml.yaml` v1.
- Real study (BTC/ETH, 4h + 1d): 0/20 models eligible → NO TRADE (ML). `docs/ML_BASELINE_REPORT.md`.
- Dependencies: scikit-learn 1.10.0, lightgbm 4.7.0, xgboost-cpu 3.4.1, hmmlearn 0.3.3, joblib 1.6.0; Docker image
  gains libgomp1. Thresholds and risk limits unchanged.

## 0.5.2 — 2026-12-12 (Phase 4 execution audit / hardening, PR #8)
- Recovery: decision identity separated from per-generation authorisation; crashed or unconfirmed orders become
  NOT_SENT and are never retransmitted; a new generation repeats kill switch, authorisation, portfolio, reservation,
  freshness and risk checks; transmission re-reads the kill switch.
- Strictly causal paper fills (grace period removed, `config/paper.yaml` v2) and per-order lifecycle timestamps.
- Venue-attached protective stops (child stop per entry fill, same-bar check), `amend_quantity`, protection policy
  (top-up → market exit → incident + HALT_NEW_ORDERS), risk-reducing order path `RiskEngine.evaluate_reducing`.
- Atomic reservations of outstanding orders (cash, exposure, correlated exposure, aggregate planned risk ≤ daily loss
  limit) under database row locks; DB unique constraints for client ids, decision generations and fills.
- Emergency FLATTEN / CANCEL_AND_HALT / HALT_NEW_ORDERS actions at every step, independent of new bars.
- Frozen paper configurations guarded by ORM + DB trigger + per-step hash check; auditor reports paper execution and
  theoretical forward backtest separately; forward validation detects missing bars and feed delay.
- PostgreSQL concurrency/crash tests; multi-strategy real-data replay; `docs/evidence/PHASE4_EXECUTION_AUDIT.md`.
  Risk limit values and validation thresholds unchanged.

## 0.5.1 — 2026-12-12 (real Claude API acceptance run)
- Seven genuine AI research runs with the owner's key; evidence in `docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md`
  and `docs/evidence/real_llm/` (logs, DB export, AI-generated code).
- Fixes found by the real runs: JSON-safe dates in run sources; billed usage and request ids kept for schema-invalid
  replies (provider parses itself); probe maps 401/403 to auth errors; pair spelling normalised before the unchanged
  universe check; grammar designs no longer use the daily code budget; prompts describe the sandboxed-code path;
  unusable output from every model is `LLMOutputRejected`, not an outage; two descriptive length limits widened.
- Tests are hermetic against a real key in the environment. New: `scripts/export_ai_evidence.py`.

## 0.5.0 — 2026-12-12 (Phase 4: paper trading)
- Simulated venue (`execution/paper_venue.py`) matched on real closed bars: next-open market fills with spread and
  slippage, limit and protective stop orders (gaps fill through the stop), volume-capped partial fills, fees, symbol
  precision and min-notional filters, venue rate limit, fault injection for tests. Separate persistent book.
- Execution service: risk gate on every order, deterministic idempotent client ids, write-ahead order rows, bounded
  retries with lookup after lost responses, client-side token bucket, cancels, idempotent fill sync, crash recovery
  of unsent orders, reconciliation against the venue (mismatch → incident + HALT_NEW_ORDERS), append-only audit log.
- Durable kill switch (`risk/persistence.py`); FLATTEN and CANCEL_AND_HALT now act on the paper venue.
- Portfolio tracker (event-sourced from fills, per-strategy attribution, snapshots) and inverse-volatility allocator.
- Paper engine: auto-enrols PAPER_TRADING strategies with a frozen config, forward-only, ATR protective stops, stale
  data → NO TRADE; forward validation; paper performance auditor (may suspend, never promotes).
- Real feed from checksum-verified Binance daily archives. Scheduled `paper_step`, `paper_reconcile`, `paper_audit`.
  CLI `aiq paper status|step|reconcile|audit|feed-check`, `aiq kill-switch show|engage|release`.
- Config: `config/paper.yaml` v1, `config/markets/binance_spot.yaml`. Risk limits and validation thresholds unchanged.

## 0.4.0 — 2026-12-12 (AI research engine)
- Hybrid research: AI engine (`ai_research_cycle` → `ai_develop` → `ai_evaluate`) next to the grammar engine,
  sharing registry, validation, lifecycle and the new research memory.
- Runtime agents: research orchestrator, alpha discovery, quant research, strategy developer, optimization, critic.
  Model by task complexity with escalation (Sonnet → Opus) after a failed attempt.
- Sandbox for AI code: AST contract, `nobody`, network namespace, rlimits, empty env; never receives holdout bars.
- Connectors: OpenAlex, Crossref, arXiv, Semantic Scholar, GitHub with call records, health, cool-down fallback.
- Claude API: credentials from env / *_FILE / .env, log redaction, secret scan, automatic activation, pause/resume
  (budget, outage, auth), atomic worst-case budget reservations, request ids, per-agent cost dashboard.
- Grammar extensions: proposed automatically, adopted only by the owner (ledgered), generalised over the universe.
- DSR uses the stricter of dev-trial and validation-reuse contexts. Thresholds and risk limits unchanged.

## 0.3.0 — 2026-12-12 (Continuous Autonomous Research Loop)
- Audit result: Phase 2 had a scheduler and restart recovery, but research was a weekly re-run of the fixed library
  (a re-run skipped everything), with no failure analysis, no new strategy generation and no budgets beyond LLM caps.
- Strategy grammar (`aiq.research.spec`): 2,448 executable, look-ahead-free structures; LLM proposals map onto it.
- Research loop (`aiq.research.loop`): failure analysis → budgeted, diverse planning → evaluation with cross-run DSR →
  champion–challenger with one ledgered holdout confirmation → next cycle, forever. Watchdog schedule, persistent
  cycles/candidates/champions, behavioural de-duplication, strategy monitor (re-validation), literature scan (arXiv,
  untrusted, defusedxml).
- Orchestrator: lease heartbeat, immediate restart recovery for the same worker id, `Defer`, persistent `agent_state`.
- CLI: `aiq orchestrator --lease --worker-id`; `aiq status` shows cycles and agents.
- Validation thresholds and risk limits unchanged.

## 0.2.0 — 2026-12-12 (Phase 2: agent framework)
- Durable task store (leases, fencing tokens, restart recovery, bounded attempts with backoff, idempotency keys,
  spawn-depth limit), orchestrator (bounded concurrency, safe shutdown) and period-idempotent scheduler.
- LLM gateway: owner-approved hard caps of 2 USD/day and 30 USD/month checked before sending, per-agent token budgets,
  response cache, bounded retries, model fallback (Opus 5.5 → Sonnet 5.5 → Haiku 5.5 tiers), structured-output
  validation, usage and latency ledger. Anthropic provider via the official SDK (`messages.parse`).
- Tool gateway with per-agent allow-lists, an ungrantable hard deny-list and an audit log; untrusted-content wrapper.
- Alpha Discovery agent producing scope-checked, deduplicated hypotheses.
- CLI: `aiq orchestrator`, `aiq status`. Docs: OPERATIONS_RUNBOOK, ADR-009..011.
- LLM use remains switched off until a runtime credential is provided.

## 0.1.0 — 2026-12-12 (Phases 0–1)
- Phase 0: environment/connector discovery, reference project review, specification, architecture + ADRs, plans, policies.
- Market data: Binance public archive downloader with SHA-256 verification, ms/µs timestamp normalisation, quality
  validation, off-grid bar quarantine, content-addressed Parquet datasets, DuckDB query helper.
- Strategies: standard interface; MA trend, Donchian breakout, TS momentum, RSI and Bollinger mean reversion,
  volatility breakout, regime filter; benchmarks cash, buy-and-hold, SMA-200, constant/vol-matched exposure.
- Deterministic backtester and metrics (block-bootstrap Sharpe CI, PSR, DSR).
- Plateau grid optimiser, anchored walk-forward, look-ahead detector, Critic gates and verdicts.
- Registry with lifecycle state machine, hash-chained experiment ledger, holdout ledger, live authorization; PostgreSQL triggers.
- Deterministic Risk Engine with versioned limits and kill switch.
- First full research run: 42 jobs, all REJECTED → NO TRADE.
- Fixed during the session: DSR trial variance had pooled per-period Sharpes across timeframes. It now uses annualised
  dispersion rescaled per timeframe. The run made before the fix is superseded and not reported.
