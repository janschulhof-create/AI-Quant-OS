# IMPLEMENTATION_PLAN

| Phase | Scope | Exit criteria | Status |
|---|---|---|---|
| 0 | Environment + connector discovery, reference review, spec, architecture, ADRs | Docs in `docs/`, assumptions recorded | **Done 2026-12-12** |
| 1 | Repo, config, DB registry, market data pipeline, strategies, deterministic backtester, validation gates, risk core, tests | End-to-end research on real data with Critic verdicts; tests green | **Done 2026-12-12** (see TEST_REPORT) |
| 2 | Durable task store + orchestrator (restart recovery, bounded concurrency), model-provider interface (budgets, caching, fallback, structured output), tool gateway, prompt-injection defences, runtime agent skeletons | Tests: workflow persistence, restart recovery, LLM failure, spending-limit enforcement, malicious-content resistance | Next; **needs owner approval for paid Anthropic API use** |
| 3 | Strategy Factory: hypothesis intake, sandboxed code generation, budgeted optimisation, portfolio-level evaluation, cross-run trial accounting, regime analysis, ML baselines (logistic regression, LightGBM) with purged CV | Automated loop produces ledgered, deduplicated candidates | Planned |
| 4 | Paper trading: exchange adapter (CCXT, testnet), simulated execution with idempotent ids, reconciliation, partial fills, rate limits; portfolio tracking; performance auditor | Paper engine runs unattended; acceptance tests for duplicates, partial fills, stale data, connectivity loss | Planned |
| 5 | FastAPI + Next.js dashboard (8 modules), reports (daily/weekly/monthly), Telegram, auth/RBAC, deployment | Dashboard on real backend data only | Planned |
| 6 | Extended paper validation, robustness, failure drills, cost tracking | ≥ 3 months paper data per candidate | Planned |
| 7 | Live readiness docs and procedures | Owner decision; no activation without explicit approval | Planned |

Next increments (Phase 2, in order):
1. `orchestration/task_store.py`: PostgreSQL-backed task table with leases, attempts and idempotency keys, plus restart-recovery test.
2. Scheduler for data refresh + research runs (configurable `config/schedules/`).
3. `agents/provider.py`: model-provider interface with a deterministic fake provider for tests, budget ledger and cache.
4. Tool gateway with per-agent allow-lists; injection test corpus.
5. Cross-run trial counter feeding DSR.
