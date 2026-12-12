# ARCHITECTURE

## 1. Overview
```
                ┌──────────────── Research plane (sandbox, no trading credentials) ────────────────┐
 external data  │ Runtime agents (Phase 2+, LLM)  ──►  structured hypotheses / specs (validated)    │
 (untrusted) ──►│        │ tool gateway (allow-listed)                                              │
                │        ▼                                                                          │
                │ Deterministic research core (Phase 1, done): market_data → strategies →           │
                │ backtesting → optimization (dev split) → validation/Critic → registry + ledger    │
                └───────────────────────────────┬──────────────────────────────────────────────────┘
                                                │ only VALIDATED strategy versions
                ┌───────────────────────────────▼──────────────── Trading plane ───────────────────┐
                │ portfolio (proposals) → RISK ENGINE (deterministic, versioned limits, kill switch)│
                │        → execution service (paper first; live only with owner authorization)     │
                │ monitoring: performance auditor, system guardian, alerts                         │
                └──────────────────────────────────────────────────────────────────────────────────┘
 UI (Phase 5): FastAPI read models + Next.js dashboard. Live and paper shown separately.
```

## 2. Module map (`src/aiq/`)
| Module | Status | Responsibility |
|---|---|---|
| `config.py` | done | Environment settings; fail-closed live checks |
| `market_data/` | done | Binance archive download + SHA-256 verification, normalisation (ms/µs), quality checks, quarantine, content-hashed datasets, DuckDB queries |
| `strategies/` | done | `Strategy` interface (target exposure at bar close), 7 baseline strategies, 4 benchmarks |
| `backtesting/` | done | Deterministic bar engine (next-open fills, fees/spread/slippage, lot/min-notional, participation cap, delay), metrics incl. block-bootstrap CI, PSR and DSR |
| `optimization/` | done | Budgeted grid with plateau selection (median + worst neighbour) |
| `validation/` | done | Chronological splits, ledgered holdout guard, look-ahead detection, Critic gates and verdicts |
| `registry/` | done | Strategies, versions, lifecycle state machine with actor permissions, hash-chained experiment ledger, holdout ledger, live authorizations, hypothesis dedup; append-only enforced by ORM and Postgres triggers |
| `risk/` | core done | Deterministic Risk Engine, versioned limits, kill switch modes |
| `orchestration/` | done (Phase 2) | Research pipeline; durable task store (leases + fencing, restart recovery, bounded attempts/backoff, idempotency keys, spawn-depth limit); orchestrator with bounded concurrency and safe shutdown; period-idempotent scheduler |
| `agents/` | done (Phase 2) | LLM gateway (hard USD caps checked before sending, per-agent token budgets, cache, bounded retries, model fallback, structured-output validation, usage/latency ledger); Anthropic provider; untrusted-content wrapper; tool gateway with allow-lists + hard deny-list + audit; Alpha Discovery agent with deterministic scope guard |
| `connectors/`, `portfolio/`, `execution/`, `monitoring/`, `api/`, `machine_learning/` | planned | Phases 3–5 |

## 3. Reference project review (Phase 0)
Licences were read from each repository's LICENSE file on 2026-12-12. Release status comes from PyPI.

| Project | Licence | Status (latest release) | What we take | Why not adopt wholesale |
|---|---|---|---|---|
| Freqtrade | GPL-3.0 | 2026.11 (2026-11-30), active | Dry-run/paper execution with exchange adapters, reconciliation (Phase 4 candidate, run as a separate process) | GPL obligations if linked into our code; research workflow is indicator/hyperopt-centric with weak overfitting controls |
| NautilusTrader | LGPL-3.0 | 1.231.0 (2026-08), active | Future execution engine (event-driven, Rust core, realistic order book sim) | Operational complexity is not justified for 1h–1d long-only spot MVP |
| Qlib | MIT | 0.9.7 (2025-08), slower cadence | Ideas: dataset/feature layer, model zoo, workflow recorder | Equity-cross-section oriented; heavy; release cadence slowed |
| RD-Agent | MIT | 1.0.0 (2026-09), active | Pattern: LLM research → code → evaluate loop with feedback; useful for Phase 3 design | Tightly coupled to Qlib and its own runtime; we need hard permission boundaries |
| TradingAgents | Apache-2.0 | active | Pattern: role-specialised analyst/debate agents | LLM agents decide trades directly, which conflicts with §4 |
| ai-hedge-fund | MIT | educational | Pattern: persona agents + risk manager node | Explicitly educational; no realistic execution/validation |
| FinRL-Trading | Apache-2.0 | active | RL environments for later experimental work (§9) | RL is explicitly deferred until simpler baselines are evaluated |
| AlgoOperator (algooperator.io) | Commercial course, closed | waitlist | Validates our shape: Scout/Backtester/Critic/Guardian agents, registry, holdout ledger | Not software we can use; its performance figures are self-reported marketing |

None of these projects is evidence of profitability.

## 4. Architecture decisions (ADRs)
- **ADR-001 Smallest stack.** Python 3.13, uv, pandas/numpy/scipy, DuckDB + Parquet (market data), SQLAlchemy +
  PostgreSQL (state), pytest. Redis, workflow platforms and distributed workers are excluded until measured need.
- **ADR-002 Own research backtester, external engines for execution.** Research needs full control of timing,
  costs, splits, holdout access and ledgering, and that core is small (about 150 lines) and fully tested. Freqtrade is
  evaluated in Phase 4 as an *isolated* paper-execution process (GPL kept at a process boundary). NautilusTrader stays
  a future option.
- **ADR-003 Target-exposure strategy interface.** Strategies emit exposure in [0, 1] at bar close. This is structurally
  long-only and no-leverage, makes look-ahead testable through prefix invariance, and maps cleanly to order intents later.
- **ADR-004 Content-addressed datasets.** The dataset id is the SHA-256 of the processed arrays. Experiments store it, and
  loading re-verifies it.
- **ADR-005 Tamper-evident ledger.** Experiments form a hash chain. Updates and deletes are blocked by an ORM guard and by
  PostgreSQL triggers. `aiq verify-ledger` recomputes the chain.
- **ADR-006 Deterministic Critic.** Verdicts come from versioned gate thresholds. An LLM Critic (Phase 3) may *add*
  qualitative review but can never override a failed deterministic gate.
- **ADR-007 LLM-independent trading plane.** Risk, execution and monitoring never call an LLM. If the provider is
  down, research pauses and trading continues within its mandate, or halts if safety can't be verified.
- **ADR-010 Own paper execution engine instead of Freqtrade (Phase 4, supersedes the Freqtrade part of ADR-002).**
  Freqtrade's dry-run needs live exchange API access (blocked by this deployment's network policy), brings its own
  strategy model, sizing and persistence (a second source of truth next to the registry, risk engine and ledger) and
  is GPL-3.0. Our paper stack reuses the same `Strategy`/grammar code, the same `RiskEngine` and the same cost model
  as research, so paper results are directly comparable with backtests (parity replay in
  `docs/evidence/paper/`). The venue sits behind an `ExchangeAdapter` protocol; a CCXT/testnet adapter can be
  added later as a separate, owner-approved component. See `docs/PAPER_TRADING_GUIDE.md`.
- **ADR-009 Durable workflows in PostgreSQL, no extra platform.** Tasks live in the same database as the registry.
  Leases with fencing tokens, `SKIP LOCKED` claims and idempotency keys give restart recovery and duplicate
  prevention without Redis, Celery or Temporal. Revisit only if throughput or multi-host scheduling requires it.
- **ADR-010 LLM gateway with pre-send budget checks.** Each request's worst-case cost (conservative input-token
  estimate plus `max_tokens` at list price) is checked against the remaining daily and monthly caps *before* it is
  sent, so caps can't be overshot by one large call. The SDK's own retries are disabled so the gateway is the only
  retry layer. Unpriced models are refused.
- **ADR-011 Agents get capabilities, not credentials.** Agents return schema-validated objects (`extra="forbid"`)
  and act only through registered tools. A hard deny-list (execution, risk-limit changes, kill-switch release,
  deployment, live authorization, secrets, config writes, holdout) can't be granted by configuration.
- **ADR-012 Continuous Autonomous Research Loop (CARL).** Research is a self-perpetuating chain of durable tasks:
  `research_cycle` (failure analysis, budgeted planning) → `evaluate_candidate` × N + `literature_scan` →
  `cycle_finalize` (champion–challenger, report) → the *next* `research_cycle`, enqueued top-level with a delay so the
  spawn-depth limit never ends the chain. A NO TRADE outcome is just a cycle result. An hourly scheduled watchdog
  restarts the chain if it is ever broken (no-op while a cycle runs or the next one is scheduled). All loop state
  (`research_cycles`, `research_candidates`, `research_champions`, `agent_state`, `tasks`, the ledger) is in the
  database, so a restart resumes mid-cycle; handlers are idempotent (unique cycle numbers, candidate fingerprints,
  idempotency keys) and long tasks renew their lease with a heartbeat.
- **ADR-013 Strategy grammar instead of generated code.** New hypotheses are data (`StrategySpec`: entry, exit,
  regime filter, sizing, symbol, timeframe) compiled into `ComposedStrategy` from a closed set of causal, unit-tested
  components. 2,448 structures, all pass the look-ahead check. LLM agents can propose grammar specs but never code, so
  automatic research has no code-execution surface. Free-form code generation stays a sandboxed Phase 3+ item.
- **ADR-014 Cross-run multiple-testing accounting.** The deflated Sharpe of every loop candidate uses ALL development
  trials ever ledgered (library runs + every loop candidate), so the bar rises as the system searches more. The
  strategy monitor re-applies the gates under the current burden, so an early approval can be withdrawn later.
- **ADR-008 Package layout.** `src/aiq/<module>` instead of top-level `src/<module>` gives one importable package and
  avoids name clashes. Otherwise this follows §20.

## 5. Environments (§19)
`development` → `research` (default) → `backtest` → `paper` → `live`. `AIQ_ENVIRONMENT=live` refuses to start without
`AIQ_LIVE_TRADING_ENABLED=true`. Live strategy activation also needs an owner authorization record for the exact
strategy version (`registry.authorize_live`, owner actor only).
