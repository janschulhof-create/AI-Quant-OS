# IMPLEMENTATION_PLAN

| Phase | Scope | Exit criteria | Status |
|---|---|---|---|
| 0 | Environment + connector discovery, reference review, spec, architecture, ADRs | Docs in `docs/`, assumptions recorded | **Done 2026-12-12** |
| 1 | Repo, config, DB registry, market data pipeline, strategies, deterministic backtester, validation gates, risk core, tests | End-to-end research on real data with Critic verdicts; tests green | **Done 2026-12-12** (see TEST_REPORT) |
| 2 | Durable task store + orchestrator (restart recovery, bounded concurrency), model-provider interface (budgets, caching, fallback, structured output), tool gateway, prompt-injection defences, runtime agent skeletons | Tests: workflow persistence, restart recovery, LLM failure, spending-limit enforcement, malicious-content resistance | **Done 2026-12-12** (LLM budget approved: 2 USD/day, 30 USD/month; real calls not yet switched on) |
| 3 | Strategy Factory: hypothesis intake, sandboxed code generation, budgeted optimisation, portfolio-level evaluation, cross-run trial accounting, regime analysis, ML baselines (logistic regression, LightGBM) with purged CV | Automated loop produces ledgered, deduplicated candidates | Planned |
| 4 | Paper trading: exchange adapter (CCXT, testnet), simulated execution with idempotent ids, reconciliation, partial fills, rate limits; portfolio tracking; performance auditor | Paper engine runs unattended; acceptance tests for duplicates, partial fills, stale data, connectivity loss | **Done (paper, simulated venue) 2026-12-12**: acceptance tests green; CCXT/testnet not added (exchange APIs blocked, needs owner approval). No strategy has reached PAPER_TRADING yet |
| 5 | FastAPI + Next.js dashboard (8 modules), reports (daily/weekly/monthly), Telegram, auth/RBAC, deployment | Dashboard on real backend data only | Planned |
| 6 | Extended paper validation, robustness, failure drills, cost tracking | ≥ 3 months paper data per candidate | Planned |
| 7 | Live readiness docs and procedures | Owner decision; no activation without explicit approval | Planned |

Next increments (Phase 3, in order):
1. Switch on real LLM calls (owner provides an Anthropic credential in the runtime environment). First live smoke test of Alpha Discovery stays under 0.10 USD.
2. Source fetchers (arXiv, Semantic Scholar) as tools that return `UntrustedContent` with publication timestamps.
3. Quant Research agent: hypothesis → formal parameterised spec, mapped onto library strategy families.
4. Sandboxed strategy code generation (container without network or secrets), with look-ahead and reproducibility tests.
5. Cross-run trial counter feeding DSR; portfolio-level evaluation; regime analysis.
6. Daily (not only monthly) Binance archives, so data is at most about 1 day old.
