# PROGRESS

_Last updated: 2026-12-13 (integration of PRs #7–#11)_

## Completed (verified by tests or runs)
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

## Outstanding
- [ ] CI (GitHub Actions) running tests on every PR
- [ ] Switch on real LLM calls (needs an Anthropic credential in the runtime environment)
- [ ] Portfolio-level evaluation, regime analysis (Phase 3); cross-run trial accounting done for loop candidates
- [ ] Deploy the orchestrator as a long-running service on a host the owner controls (the dev container is ephemeral)
- [ ] A strategy that reaches PAPER_TRADING (none so far: every research run ended NO TRADE)
- [ ] Fresher market data for 1h/4h paper trading (exchange API access needs owner approval of a network host)
- [x] Daily/weekly/monthly reports (§18), scheduled; `docs/evidence/reports/`
- [ ] Dashboard, Telegram/email delivery of reports (Phase 5; Telegram needs a bot token = owner decision)
- [ ] ML study v2: 1h timeframe, volatility-normalised features (pre-register before running); wire an eligible
      model into the Critic / paper path (none eligible so far)
- [ ] Deliverables still to write: DEPLOYMENT_GUIDE, CONNECTOR_REGISTRY,
      INTEGRATION_ARCHITECTURE (in their phases); OPERATIONS_RUNBOOK covers Phase 2 only

## Known issues / limitations
- arXiv is blocked by the dev container's network policy; LLM discovery is off until a credential exists. The loop
  currently explores the deterministic grammar only.
- Validation window 2023–2024 is a single bull regime. No strategy beat buy-and-hold's Sharpe there.
- No alembic migrations yet: the schema is created via SQLAlchemy metadata, and Postgres guards come from idempotent SQL.
  The Phase 4 hardening changed the paper tables (`exec_orders`, `paper_venue_*`, `exec_fills`, `exec_cursor`,
  `paper_enrollments` trigger): a database created before it must drop and recreate those tables (they held no
  positions: no strategy has reached PAPER_TRADING).
- Exit hand-over gap (simulation): a stop reduced for a market exit leaves the rest of the current bar uncovered
  until the exit fills at the next open; planned fix: OCO link between exit and stop.
- Connection-pool liveness under many threads per account (review R10): fails closed; one worker per account today.
- Owner decisions pending from the execution audit: aggregate planned-risk cap (= daily loss limit), risk-reducing
  orders exempt from stale-data/breaker checks, stops cancelled under CANCEL_AND_HALT (see the audit's open questions).
- Development container can't reach exchange APIs (proxy allowlist). Only the S3 archive origin is reachable.
- Datasets end 2026-11-30 (monthly archives only); daily archives are planned for Phase 3.
- Operator jurisdiction / exchange accessibility not confirmed (assumption A8).

## Key decisions
See `docs/ARCHITECTURE.md` ADR-001…008.
