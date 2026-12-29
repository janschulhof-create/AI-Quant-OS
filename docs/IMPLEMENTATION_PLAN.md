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

Next increments (owner autonomy policy of 2026-12-13 13:01 UTC, in this order; full policy in `CLAUDE.md`;
status per requirement in `REQUIREMENTS_TRACEABILITY_MATRIX.md`). Done 2026-12-13: PR #12 merged into `main`
(`8590968`; supersedes #7–#11): integration, CI, billing recovery, owner-key hardening, public market-data failover
with integrity gate (fresh data verified from CI), deployment guide (`docs/evidence/FINAL_INTEGRATION_ACCEPTANCE.md`).
1. Professional FastAPI + Next.js dashboard on real backend data only.
2. Authentication and role-based access control (API + dashboard).
3. Market Intelligence Agent with point-in-time sources.
4. Telegram notifications (bot token = owner account action).
5. Autonomous paper strategy promotion.
6. Prospective forward validation.
7. Complete Champion–Challenger architecture.
8. Autonomous portfolio optimisation.
9. Automatic strategy replacement. (2026-12-18: degradation detector + replacement steward, `docs/evidence/STRATEGY_DEGRADATION_ACCEPTANCE.md`)
10. Operational monitoring. (2026-12-18: System Guardian, `docs/evidence/OPERATIONAL_MONITORING_ACCEPTANCE.md`)
11. Backup and disaster recovery (off-host copies, restore drills). (2026-12-19: verified backups + automated drills, `docs/evidence/BACKUP_DR_ACCEPTANCE.md`)
12. Secure VPS deployment preparation (guide done; 2026-12-19: readiness audit `preflight.sh`, managed schedule `install_cron.sh`, staging drill + audit in CI, `docs/evidence/VPS_READINESS_ACCEPTANCE.md`; deployment needs owner authorisation).
Repository: branch protection on `main` with required checks lint/tests/security/docker (strict), no force pushes
or deletion: being configured through the owner's own gh session (this environment's proxy refuses settings writes).
Research: two rules are watched on future data only since 2026-12-28, first yearly report in January 2028 (`STUDY_PROTOCOL_V2.md`
section 12). On 2026-12-29 the owner asked for one more historical study on as much data as possible: v2-005, futures (section 13).
It was evaluated once on 2026-12-29: NO TRADE (`docs/evidence/STUDY_V2_005.md`). The owner then chose one more
study: v2-006, accounting factors (section 14), evaluated once on 2026-12-29: NO TRADE (`docs/evidence/STUDY_V2_006.md`).
The owner then chose a study on currencies: v2-007 (section 15), evaluated once on 2026-12-29: NO TRADE (`docs/evidence/STUDY_V2_007.md`).
Constraints: no unnecessary infrastructure, no increase of the approved API spend, real money stays disabled,
continue after milestones without waiting for a re-request.
