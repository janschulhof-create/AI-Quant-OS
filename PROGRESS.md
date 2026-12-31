# PROGRESS

_Last updated: 2026-12-31 (dashboard redesign)_

## Completed (verified by tests or runs)
- [x] Market holding account (`docs/MARKET_HOLDING.md`; paper calculation, 60 % world equities and 40 % CZK cash, owner decision 2026-12-29), separate from strategy validation. PR #44 squash `49a5198` (tested `b7326eb`), laptop updated on 2026-12-29, first calculated purchase on 2026-12-31.
- [x] Dashboard redesign on the owner's request of 2026-12-31 (`docs/evidence/DASHBOARD_REDESIGN.md`): Czech, light and dark, phone layout, interactive charts and tables, the market holding account first. Pending: owner's approval of the merge and the laptop update
- [x] Study v2-007 registered (`docs/evidence/STUDY_V2_007.md`; undervalued against overvalued currencies since 1980) and evaluated once on 2026-12-29: 0 of 1 passed, NO TRADE. PR #42 squash `7c1ef71` (tested `cb0712e`), laptop updated
- [x] PR #41 (result of v2-006) squash-merged with owner approval (`43758ce`, tested `7aa7dea`)
- [x] Study v2-006 registered (`docs/evidence/STUDY_V2_006.md`; value, profitability and investment in the US, Europe, Japan and Asia since 1965) and evaluated once on 2026-12-29: 0 of 1 passed, NO TRADE. PR #40 squash `02fcef1` (tested `8f62cd2`), laptop updated
- [x] PR #39 (result of v2-005) squash-merged with owner approval (`b3b77c2`, tested `232ff7d`)
- [x] Study v2-005 registered (`docs/evidence/STUDY_V2_005.md`; trend and carry on 105 futures markets since 1980) and evaluated once on 2026-12-29: 0 of 1 passed, NO TRADE. PR #38 squash `e0f64ad` (tested `c209272`), laptop updated
- [x] Failed Claude calls: 15 failures since 2026-12-19 traced to output limits (11) and unenforced schema limits (4), fixed with regression tests (`docs/evidence/LLM_OUTPUT_FAILURES_2026-12-28.md`). Pending: confirm on the laptop after merge, no real call was possible from the development container
- [x] Forward watch of two rules defined and frozen by PR #36 (squash `2d13a56`, tested `98c99aa`), first report January 2028 (`docs/STUDY_PROTOCOL_V2.md` section 12)
- [x] Study v2-004 registered (`docs/evidence/STUDY_V2_004.md`; momentum outside the US, 1 hypothesis) and evaluated once on 2026-12-28: 0 of 1 passed, NO TRADE
- [x] Study v2-003 registered (`docs/evidence/STUDY_V2_003.md`; 49 US industry portfolios, 2 hypotheses) and evaluated once on 2026-12-28: 0 of 2 passed, NO TRADE
- [x] Study v2-002 registered (`docs/evidence/STUDY_V2_002.md`; order flow, funding rates, 100 coins) and evaluated once on 2026-12-28: 0 of 3 passed, NO TRADE
- [x] Validation failure analysis: 0 of 265 strategies pass, causes measured (`docs/evidence/VALIDATION_FAILURE_ANALYSIS_2026-12-26.md`)
- [x] Study protocol v2 implemented and the mass search on BTC/ETH paused, owner decision 2026-12-27 (`docs/STUDY_PROTOCOL_V2.md`). PR #32 merged (`56ac3fe`), laptop updated, study v2-001 registered (`docs/evidence/STUDY_V2_001.md`). Evaluated once on 2026-12-28: 0 of 6 passed, NO TRADE
- [x] Kernel filter (seccomp) for AI-written strategy code, effective in the unprivileged container; review (7 findings fixed) (`docs/evidence/SANDBOX_KERNEL_FILTER.md`).
- [x] PR #31 squash-merged with owner approval (`67c9005`, tested `9b1890e`); the owner's laptop runs it, `aiq sandbox-check` OK (seccomp true, network namespace false)
- [x] PR #30 squash-merged with owner approval (`8231ca7`, tested `5d3cc84`)
- [x] Full-code review of `98f8e31`: 3 high and 7 medium findings, all fixed with regression tests (`docs/evidence/CODE_REVIEW_2026-12-23.md`); #8 (reinstating a suspended paper strategy: owner-signed, new period from zero, migration 0014) in the follow-up PR
- [x] PR #28 squash-merged with owner approval (`98f8e31`, tested `e6e1265`)
- [x] PR #27 squash-merged with owner approval (`032a463`, tested `8c1d7be`)
- [x] VPS readiness: read-only host audit (`preflight.sh`), managed schedule (`install_cron.sh`), verified pre-update backup + post-update drill in `deploy.sh`, staging drill + audit in CI; review (2 high, 7 medium, 9 low fixed) (`docs/evidence/VPS_READINESS_ACCEPTANCE.md`). Pending: owner authorises a VPS (cost), off-host target
- [x] PR #26 squash-merged with owner approval (`30d3eec`, tested `935c20e`)
- [x] Backup + DR: verified backups and automated restore drills (scratch DB, chain-head verification, recorded); Docker host script; Guardian check; review (2 medium, 6 low fixed); real drills OK (`docs/evidence/BACKUP_DR_ACCEPTANCE.md`). Pending on the deployment: cron entries, off-host target
- [x] PR #25 squash-merged with owner approval (`fa240b0`, tested `b4e67c7`)
- [x] Operational monitoring (§6.14 System Guardian): deterministic checks, append-only runs, alerts on change, bounded recovery, host dead-man check, dashboard; review (3 medium, 6 low fixed); real run on PostgreSQL detected a stopped orchestrator (`docs/evidence/OPERATIONAL_MONITORING_ACCEPTANCE.md`)
- [x] Strategy degradation detection (CUSUM vs validated Sharpe, frozen reference) and automatic replacement of vacated paper slots through the unchanged promotion gate; adversarial review (2 high, 5 medium fixed); measured power: slow backstop (`docs/evidence/STRATEGY_DEGRADATION_ACCEPTANCE.md`)
- [x] Portfolio optimisation: risk-budget allocation on a correlated covariance, staged capital for challengers, hard caps last; adversarial review (2 high, 2 medium fixed) (`docs/evidence/PORTFOLIO_OPTIMISATION_ACCEPTANCE.md`)
- [x] PR #23 squash-merged with owner approval (`da101f4`); owner laptop updated to `da101f4` (backup, migration 0010, all services healthy, llm-check ACTIVE)
- [x] Champion–Challenger forward contests (§26): challengers paper-trade next to the champion, decided once at a frozen date by a paired HAC test; adversarial review (4 high, 6 medium fixed); staged capital allocation still open (`docs/evidence/CHAMPION_CHALLENGER_ACCEPTANCE.md`)
- [x] Autonomous paper promotion through a deterministic, ledgered promotion gate; adversarial review (1 high, 4 medium fixed) (`docs/evidence/AUTONOMOUS_PAPER_PROMOTION.md`)
- [x] First real deployment: owner's Windows laptop, Docker Desktop, commit `2cb4132`; postgres/orchestrator/web/dashboard healthy, migrations at 0009, BTC/ETH 1h/4h/1d datasets built; LLM disabled (no key on that host). Found and fixed a download race (atomic, locked CHECKSUM writes; `tests/unit/test_binance_download.py`)
- [x] PR #18 squash-merged with owner approval (`ddaf641`). Notification-only Telegram (outbound only, test adapter, mocked API; security review fixed); real delivery waits for the owner's bot token on the server (`docs/evidence/TELEGRAM_ACCEPTANCE.md`)
- [x] PR #17 squash-merged with owner approval (`810207a`). Mandatory preregistered prospective validation for every strategy: frozen manifest, fixed looks, sample minima, convergent alpha spending, terminal verdicts, ingestion/revision checks, version-bound production gates; two adversarial reviews, all findings fixed (`docs/PROSPECTIVE_VALIDATION_PROTOCOL.md`, `docs/evidence/PROSPECTIVE_VALIDATION.md`). Fixed a pre-existing bug: paper enrolment never received the validation drawdown (`oos_max_dd`)
- [x] PR #16 merged (`7813078`); contamination lineage audit of both real-run datasets, recorded in the exposure ledger; historical and prospective research lanes (`docs/evidence/CONTAMINATION_LINEAGE_AUDIT.md`)
- [x] Data contamination and research provenance policy v1: information classes, literature screening, exposure ledger, supplementary-only holdout labels (`docs/DATA_CONTAMINATION_POLICY.md`, `docs/evidence/STATISTICAL_INTEGRITY_ACCEPTANCE.md`); PR #15 squash-merged with owner approval (`f599ccc`)
- [x] PR #14 merged by the owner (`468a9b5`); follow-up PR #15: connection pinning, relay replay protection, AI claims checked against cited items
- [x] PR #13 merged by the owner (`8a45dc1`); post-merge suite 431 passed, CI green (`docs/evidence/POST_MERGE_PR13_ACCEPTANCE.md`)
- [x] Market Intelligence real acceptance: real sources (GitHub runners), 5 real Claude API interpretations, scheduler, dashboard; fetch hardening (SSRF, redirects, size) (`docs/evidence/MARKET_INTELLIGENCE_ACCEPTANCE.md`)
- [x] Dashboard adversarial security review: 11 findings corrected (`docs/evidence/DASHBOARD_ACCEPTANCE.md`); `frontend` added as required check on main
- [x] Market Intelligence (§6.8): provenance, point-in-time status, dedupe, injection flags, market conditions, LLM agent (interpretation only), API + dashboard page (`docs/MARKET_INTELLIGENCE.md`); real-source collection only via CI job `intelligence`
- [x] PR #12 merged (owner, 2026-12-13); branch protection on main (lint/tests/security/docker required, up to date, no force push/deletion); post-merge suite 396 passed
- [x] Professional dashboard: FastAPI backend + Next.js frontend, 8 modules + administration, users/roles/sessions/lockout/audit (`docs/DASHBOARD_GUIDE.md`)
- [x] Phase 0 discovery and architecture docs
- [x] Repository skeleton, pinned dependencies, CLAUDE.md, development subagents
- [x] Market data pipeline on real Binance data (6 datasets, checksums verified)
- [x] 7 baseline strategies + 4 benchmark families; look-ahead check passes for all
- [x] Deterministic backtester with realistic costs/constraints
- [x] Optimiser, walk-forward, Critic gates, registry, ledgers
- [x] Risk Engine core + kill switch
- [x] End-to-end research run (NO TRADE), reproducibility confirmed (two runs, identical results)
- [x] 62 tests green (unit, integration incl. Postgres + real data, security hygiene)
- [x] GitHub repo created; Phase 0-1 on `main`
- [x] Phase 2 agent framework: task store, orchestrator, scheduler, LLM gateway with 2/30 USD caps, tool gateway, Alpha Discovery; 102 tests green
- [x] Continuous Autonomous Research Loop: strategy grammar, failure analysis, generator, cross-run DSR, budgets,
      agent state, restart recovery, champion–challenger, monitor, literature scan, Docker service; 121 tests green; real-data run
      with kill -9/restart documented in `docs/evidence/AUTONOMY_EVIDENCE.md`
- [x] AI research engine (PR #3): 6 runtime agents, sandbox (real isolation), 5 literature connectors (4 verified
      real), research memory, secure Claude API config, auto pause/resume, atomic budget reservations, per-agent costs,
      dashboard, grammar extension registry, validation-reuse DSR; 155 tests green. Requirements audit:
      `docs/REQUIREMENTS_TRACEABILITY_MATRIX.md`
- [x] Real Claude API acceptance run (2026-12-12): 7 genuine AI research runs (6 started by the scheduler), 17
      hypotheses with real citations, 2 new-mechanism strategies coded by Claude, sandboxed, optimised, validated
      and criticised (both REJECTED → NO TRADE), 1 grammar extension proposed, 0.70 USD. 8 defects found by the real
      runs fixed with regression tests; 162 tests green. Evidence: `docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md`

- [x] Phase 4 paper trading (SIMULATED venue, real market data): execution service (idempotent client ids,
      write-ahead, bounded retries, rate limits, precision, partial fills, cancels, reconciliation), durable kill
      switch, portfolio tracker + allocator, forward-only paper engine, forward validation, paper performance auditor,
      scheduled tasks and CLI; 187 tests green; real-data parity replay and live daily-archive feed check
      (`docs/evidence/paper/PAPER_TRADING_EVIDENCE.md`)
- [x] Phase 4 execution audit / hardening (corrective PR after an independent review): no blind retransmission
      after crashes (NOT_SENT + fresh per-generation authorisation), strictly causal fills, venue-attached protective
      stops + protection policy, atomic reservations under DB locks, emergency actions without a new bar, DB unique
      constraints, PostgreSQL concurrency tests, frozen-config guards, paper vs theoretical metrics; all 7 findings
      reproduced on the pre-fix code; 243 tests green on PostgreSQL 16; independent review: 9 of 10 findings fixed; multi-strategy real-data replay
      (`docs/evidence/PHASE4_EXECUTION_AUDIT.md`)
- [x] §9 ML baselines (logistic, RF, LightGBM, XGBoost, HMM) with purged CV, calibration, versioning, drift
      monitoring and rollback; real study BTC/ETH 4h+1d → NO TRADE (0/20 eligible); 208 tests green
      (`docs/ML_BASELINE_REPORT.md`)
- [x] §26 Full Autonomy Mode switch (disabled by default, owner-only, mandate-bound, fail closed); live promotion
      stays impossible until Phase 7 (`docs/FULL_AUTONOMY_MODE.md`)
- [x] Integration of PRs #7–#11 with the owner's review findings fixed (2026-12-13, branch
      `claude/project-thread-em1245`): signed owner authorisation, trusted autonomy evidence, DB-authoritative ML
      registry, OCO stop protection and suspension policy, Alembic migrations + backups + DB role, robust periodic
      reports, automatic research adoption (experimental scope), evidence redaction and citation check, billing-aware
      AI pause. Full suite on PostgreSQL + real data green (`docs/evidence/INTEGRATED_SYSTEM_ACCEPTANCE.md`)

- [x] Final integration acceptance of PR #12 (2026-12-13, `docs/evidence/FINAL_INTEGRATION_ACCEPTANCE.md`):
      GitHub Actions CI (lint/bandit, full suite on PostgreSQL + real data, migrations, secret scan, pip-audit,
      Docker image build + Compose startup + health checks on GitHub runners); real billing recovery from
      `PAUSED_BILLING` after the top-up; 4 genuine autonomous AI runs (2 code strategies beyond the grammar, Critic
      veto, REJECTED → NO TRADE, 1 automatic experimental adoption, 0.71 USD); owner key `owner-1` registered;
      key-set pinning/rotation/revocation/72 h recovery and encrypted owner keys; public market-data failover with an
      integrity gate (Binance REST fresh 6/6 verified from CI); VPS deployment guide. 396 tests green.

## Outstanding
- [x] Anthropic credit topped up 2026-12-13; automatic recovery from `PAUSED_BILLING` verified for real
- [x] Docker image build + Compose startup verified on GitHub-hosted CI (blocked only in the dev container)
- [ ] **Owner action:** enable branch protection on `main` with required checks lint/tests/security/docker (the
      environment's GitHub proxy refuses settings writes)
- [ ] **Owner authorisation:** deploy to a VPS per `docs/DEPLOYMENT_GUIDE.md`; run `aiq market-data-check` there
- [ ] ML study under protocol v2 (`ml-eval-v2`)
- [x] CI (GitHub Actions) running tests on every PR (`.github/workflows/ci.yml`)
- [ ] Portfolio-level evaluation, regime analysis (Phase 3); cross-run trial accounting done for loop candidates
- [ ] Deploy the orchestrator as a long-running service on a host the owner controls (the dev container is ephemeral)
- [ ] A strategy that reaches PAPER_TRADING (none so far: every research run ended NO TRADE)
- [x] Fresh public market data: Binance public REST primary + archive fallback + Coinbase reference, integrity gate;
      verified fresh from CI (still to be checked on the VPS)
- [x] Daily/weekly/monthly reports (§18), scheduled; `docs/evidence/reports/`
- [ ] Dashboard, Telegram/email delivery of reports (Phase 5; Telegram needs a bot token = owner decision)
- [ ] ML study v2: 1h timeframe, volatility-normalised features (pre-register before running); wire an eligible
      model into the Critic / paper path (none eligible so far)
- [x] DEPLOYMENT_GUIDE, OWNER_KEY_SECURITY_GUIDE (Czech), MARKET_DATA_PROVIDERS; runbook production section
- [ ] Deliverables still to write: CONNECTOR_REGISTRY, INTEGRATION_ARCHITECTURE (in their phases)

## Known issues / limitations
- arXiv is blocked by the dev container's network policy; LLM discovery is off until a credential exists. The loop
  currently explores the deterministic grammar only.
- Validation window 2023–2024 is a single bull regime. No strategy beat buy-and-hold's Sharpe there.
- Resolved 2026-12-13: migrations (Alembic), exit hand-over gap (OCO), pool liveness (R10), and the owner's answers to
  the execution-audit questions (1 % cap kept; strictly reducing orders allowed; stops kept under CANCEL_AND_HALT).
- Protective stops are not a guaranteed maximum loss (gaps fill beyond the stop).
- Owner public key `owner-1` registered 2026-12-13 (owner-confirmed). The key set is pinned on first use; changes
  need a signed rotation.
- Development container can't reach exchange APIs (proxy allowlist); CI runners and a VPS can.
- The repository is public: evidence must stay free of secrets (provider request ids in old PR #7 history are not
  credentials; squash merge does not remove them from PR history).
- Datasets end 2026-11-30 (monthly archives only); daily archives are planned for Phase 3.
- Operator jurisdiction / exchange accessibility not confirmed (assumption A8).

## Key decisions
See `docs/ARCHITECTURE.md` ADR-001…008.
