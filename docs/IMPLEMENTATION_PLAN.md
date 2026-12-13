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

Next increments (owner priorities of 2026-12-13, in order; status per requirement lives in
`REQUIREMENTS_TRACEABILITY_MATRIX.md`). Done 2026-12-13: integration of PRs #7–#11 with the review findings fixed
(`docs/evidence/INTEGRATED_SYSTEM_ACCEPTANCE.md`), including automatic research component adoption.
1. Fresh real-time public market data (blocked: needs an allowed public data host; owner decision).
2. Prospective forward validation on that data (paper, independent of the development/validation splits).
3. Autonomous research component adoption: done (experimental research scope); extend to more component types.
4. FastAPI + Next.js dashboard on real backend data only.
5. Telegram delivery (bot token = owner decision).
6. Market Intelligence Agent with point-in-time sources.
7. Operational monitoring (service health, data freshness alerts, budget alerts).
8. Authentication / RBAC for API and dashboard.
9. Backup / disaster recovery (off-host copies, restore drills; `aiq db backup` exists).
10. Secure VPS deployment (owner host; Docker build to verify there).
Constraints: no unnecessary infrastructure, no increase of the approved API spend, real money stays disabled,
continue after milestones without waiting for a re-request.
