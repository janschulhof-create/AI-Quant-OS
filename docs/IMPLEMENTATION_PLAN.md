# IMPLEMENTATION_PLAN

**Standing rules (owner, 2026-12-12):** the MASTER PROJECT SPECIFICATION (incl. §26 and §27) defines the final
product; `REQUIREMENTS_TRACEABILITY_MATRIX.md` is the central status source; work continues phase by phase without
waiting for the owner to repeat specified requirements; parallel sessions verify `main` and open PRs first and avoid
overlapping changes; blockers are documented and other tasks continue; real-money trading stays disabled until all
validation and authorization conditions are met. Full wording: `CLAUDE.md` → "Standing owner instructions".

| Phase | Scope | Exit criteria | Status |
|---|---|---|---|
| 0 | Environment + connector discovery, reference review, spec, architecture, ADRs | Docs in `docs/`, assumptions recorded | **Done 2026-12-12** |
| 1 | Repo, config, DB registry, market data pipeline, strategies, deterministic backtester, validation gates, risk core, tests | End-to-end research on real data with Critic verdicts; tests green | **Done 2026-12-12** (see TEST_REPORT) |
| 2 | Durable task store + orchestrator (restart recovery, bounded concurrency), model-provider interface (budgets, caching, fallback, structured output), tool gateway, prompt-injection defences, runtime agent skeletons | Tests: workflow persistence, restart recovery, LLM failure, spending-limit enforcement, malicious-content resistance | **Done 2026-12-12** (LLM budget approved: 2 USD/day, 30 USD/month; real calls not yet switched on) |
| 3 | Strategy Factory: hypothesis intake, sandboxed code generation, budgeted optimisation, portfolio-level evaluation, cross-run trial accounting, regime analysis, ML baselines (logistic regression, LightGBM) with purged CV | Automated loop produces ledgered, deduplicated candidates | **Mostly done** (PR #2–#4): research loop, AI engine, sandbox, connectors, memory, cross-run + validation-reuse DSR. Open: real-API verification (in progress), portfolio-level evaluation, ML baselines (§9), Market Intelligence agent |
| 4 | Paper trading: exchange adapter (CCXT, testnet), simulated execution with idempotent ids, reconciliation, partial fills, rate limits; portfolio tracking; performance auditor | Paper engine runs unattended; acceptance tests for duplicates, partial fills, stale data, connectivity loss | **Done (paper, simulated venue) 2026-12-12**: acceptance tests green; CCXT/testnet not added (exchange APIs blocked, needs owner approval). No strategy has reached PAPER_TRADING yet |
| 5 | FastAPI + Next.js dashboard (8 modules), reports (daily/weekly/monthly), Telegram, auth/RBAC, deployment | Dashboard on real backend data only | Planned |
| 6 | Extended paper validation, robustness, failure drills, cost tracking | ≥ 3 months paper data per candidate | Planned |
| 7 | Live readiness docs and procedures | Owner decision; no activation without explicit approval | Planned |

Next increments (in order; status per requirement lives in `REQUIREMENTS_TRACEABILITY_MATRIX.md`):
1. Real Claude API verification: 3 consecutive real AI research cycles, `docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md`
   (in progress in a parallel session).
2. Phase 4 paper trading: done for the simulated venue (PR #6, `docs/PAPER_TRADING_GUIDE.md`). Open: CCXT/testnet
   adapter and a fresher public market-data source for 1h/4h (both need owner approval).
3. Daily Binance archives: used by the paper feed (`ArchiveBarFeed`); research datasets still use monthly archives.
4. Phase 5: FastAPI + Next.js dashboard (8 modules), daily/weekly/monthly reports, Telegram alerts, auth/RBAC,
   dependency scanning, backups; `DEPLOYMENT_GUIDE.md`.
5. §9 ML baselines with purged/embargoed temporal CV; Market Intelligence agent with point-in-time sources;
   HMM regime model only if justified.
6. §26 Full Autonomy Mode (off by default, owner-authorised mandate, staged capital, rollback);
   §27 CONNECTOR_REGISTRY.md, INTEGRATION_ARCHITECTURE.md, periodic connector evaluation.
7. Phases 6–7: extended paper validation (≥ 3 months), live-readiness documentation. No activation without
   explicit owner approval.
