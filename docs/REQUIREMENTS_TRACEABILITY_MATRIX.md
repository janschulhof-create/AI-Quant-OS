# Requirements Traceability Matrix — MASTER PROJECT SPECIFICATION

_Audit of 2026-12-12 against branch `ai-research-engine` (PR #3), updated for Phase 4 paper trading, the seven genuine
Claude API research runs (`docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md`), the Phase 4 execution audit
(`docs/evidence/PHASE4_EXECUTION_AUDIT.md`) and, on 2026-12-13, the integration of PRs #7–#11
(`docs/evidence/INTEGRATED_SYSTEM_ACCEPTANCE.md`). This is an honest audit. A requirement is ✅
only when code exists **and** a test or a real run executed successfully._

| Symbol | Status |
|---|---|
| ✅ | Real-world verified: implemented, tested, and exercised on real data or real external systems |
| 🧪 | Implemented and verified by tests with a simulated or mock component (e.g. scripted LLM, synthetic data) |
| 🟡 | Partially implemented |
| ⏳ | Implemented; real verification pending (named blocker) |
| ❌ | Not implemented yet (phase noted) |
| 🚫 | Intentionally out of scope / disabled by policy |

Evidence paths are relative to the repo root. "Tests" lists the main test modules.

## §1–3 Role, vision, reference projects
| Req | Status | Implementation / evidence |
|---|---|---|
| Real executable system, no superficial PoC | ✅ | 6.3k lines in `src/aiq`; 155 tests; real-data research runs (`docs/evidence/AUTONOMY_EVIDENCE.md`) |
| Czech with owner, English in code/docs | ✅ | CLAUDE.md conventions |
| Profitability only from reproducible evidence | ✅ | System output so far: **NO TRADE**; `docs/BACKTEST_REPORT.md` |
| Operates without an interactive Claude session | ✅ | Docker `orchestrator` service with restart policy, kill -9 / restart run (`AUTONOMY_EVIDENCE.md`) |
| Reference projects reviewed, smallest stack | ✅ | `docs/ARCHITECTURE.md` (decisions: own backtester, Freqtrade only for paper, no Redis/Temporal) |

## §4 Architectural principles
| Req | Status | Implementation / evidence |
|---|---|---|
| Separation of research / computation / validation / portfolio / risk / execution / monitoring / UI | 🟡 | Separate packages; `execution/`, `portfolio/` implemented in Phase 4 (paper); UI is Phase 5 |
| AI agents have no account access or execution privileges | ✅ | `tool_gateway.py` allow-lists; `tests/security/test_prompt_injection.py`; `test_deterministic_core_never_imports_llm_code` |
| Structured, validated signals / order intents | ✅ | `risk/engine.py` `OrderIntent` (pydantic) |
| Deterministic risk engine approves every order | ✅ paper | `ExecutionService.submit` authorises every generation of every order under an account DB lock with reservations of all working orders (`evaluate` for risk-increasing, `evaluate_reducing` for exits/stops); never retransmits without a fresh check (`test_p0_1_*`, `test_p1_4_*`, `test_pg_simultaneous_submissions_cannot_double_spend_headroom`); real-data replays (`docs/evidence/PHASE4_EXECUTION_AUDIT.md`) |
| Research agents cannot change risk limits or activate live | ✅ | Lifecycle actor permissions (`registry/lifecycle.py`); `test_thresholds_and_risk_limits_unchanged` |
| Isolated environments; fail closed | 🟡 | `Settings._fail_closed`, sandbox isolation ✅; paper stack refuses live env and non-simulated venues (`test_live_environment_and_real_venues_are_refused`); no live deployment exists |

## §5 Market and scope
| Req | Status | Evidence |
|---|---|---|
| BTC/ETH spot, 1h/4h/1d | ✅ | `config/research.yaml`; real Binance archives (`docs/DATA_SOURCES.md`) |
| No leverage, margin, shorts, derivatives, martingale, HFT, real money | ✅ | `check_scope` (AI hypotheses), risk limits `config/risk/limits.v1.yaml`, live disabled |
| Extensible market adapters | 🟡 | `config/markets/`, data store keyed by symbol/timeframe; no second asset class |

## §6 Multi-agent architecture
| Agent | Status | Implementation | Tests / evidence |
|---|---|---|---|
| 6.1 Chief Orchestrator (durable state machine, no loops/dupes, budgets) | ✅ | `orchestration/{orchestrator,task_store,scheduler}.py` (Postgres tasks, leases, idempotency keys, bounded attempts, Defer) + AI `research_orchestrator` agent ✅ (real, Haiku 5.5, `docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md`) | `test_task_store.py`, `test_orchestrator.py`, `test_research_loop.py`; real run with kill -9 |
| 6.2 Alpha Discovery (sources, rationale, rules, weaknesses, validation; untrusted input) | ✅ | `agents/alpha_discovery.py`, literature from real connectors | `test_prompt_injection.py`, `test_ai_engine.py`, `test_alpha_scope.py`; 17 real hypotheses with citations (`docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md` §6) |
| 6.3 Quantitative Research | ✅ | `research_agents.py` `StrategyDesign` (features, params, failure modes) | `test_ai_engine.py`; real designs incl. new features (`docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md` §7) |
| 6.4 Strategy Development (standard interface, tests, isolated until reviewed) | ✅ (repair escalation 🧪) | `research_agents.py` + `research/sandbox.py` (✅ isolation real) + look-ahead check; grammar extension review | `test_sandbox.py`, `test_ai_engine.py`; real code `ai:7:0`, `ai:8:0` passed sandbox + look-ahead (`docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md` §7) |
| 6.5 Backtesting (costs, spread, slippage, delays, constraints; no fabricated data) | ✅ | `backtesting/{engine,costs}.py`, next-bar-open fills | `test_backtest_engine.py`; real runs |
| 6.6 Optimization (dev data only, plateaus, budgets, all trials recorded) | ✅ / 🧪 | `optimization/grid.py` (plateau, budget 64), ledgered trials; AI optimization agent ✅ (real, 2 runs) | `test_metrics_optimizer.py`, `test_ai_engine.py` |
| 6.7 Independent Critic (REJECTED/NEEDS_REVIEW/APPROVED_FOR_PAPER; no edits; no live approval) | ✅ | `validation/critic.py` gates; LLM critic (Opus 5.5) can only veto: real reviews incl. one veto (`docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md` §7) | `test_splits_and_critic.py`, `test_ai_engine.py` |
| 6.8 Market Intelligence (source + timestamp, point-in-time, LLM leakage caveat) | ✅ | 12 free sources; collector with full provenance, fingerprint + near-duplicate detection, `available_at` = ingestion time, PIT vs prospective-only status, injection flags, SSRF guard, streamed size cap, redirects refused (`src/aiq/intelligence/`); deterministic market conditions; LLM output stored separately as AI interpretation, citations verified, sources balanced; append-only tables (migration 0006); `/api/intelligence` + dashboard page; scheduled. Real acceptance 2026-12-14: real collection on GitHub runners (3 runs, 11–12/12 sources), 5 real Claude API interpretations (claude-haiku-5-5, 0.049 USD), claims checked against cited items, scheduler and dashboard verified (`docs/evidence/MARKET_INTELLIGENCE_ACCEPTANCE.md`). Limits: sources unreachable from the dev container; current items are holdout-period → monitoring/prospective only; no strategy consumes them yet | `tests/unit/test_market_intelligence.py` (40) |
| 6.9 Market Regime (interpretable first) | 🟡 | Causal SMA200 / volatility regimes in `memory.regime_sharpes` and grammar filters; HMM ✅ evaluated (`machine_learning/hmm.py`, causal forward filter, BIC-selected 2/3 states, real run: no edge over buy & hold, `ML_BASELINE_REPORT.md`); no runtime regime agent | `test_ai_engine.py`, `test_hmm_uses_filtered_not_smoothed_probabilities` |
| 6.10 Portfolio Management | 🧪 | `portfolio/optimizer.py`: equal-risk-contribution on a shrunk daily symbol covariance (`config/portfolio.yaml` v1, `config/paper.yaml` v3), staged challengers, hard caps last, inverse-volatility fallback; allocation report in every paper step; `portfolio/tracker.py` event-sourced book | `tests/unit/test_portfolio_optimizer.py`, `test_paper_step_reports_the_allocation_and_falls_back_safely`, `test_inverse_vol_weights_respect_position_group_and_gross_caps` (SYNTHETIC); `docs/evidence/PORTFOLIO_OPTIMISATION_ACCEPTANCE.md`; no strategy in paper yet, so no real allocation |
| 6.11 Risk Guardian (deterministic hard limits) | 🧪 | `risk/engine.py` (increasing vs reducing orders, aggregate planned risk ≤ daily loss limit), durable kill switch with emergency actions independent of new bars, protection policy (stop → exit → incident + HALT) | `test_risk_engine.py`, `test_paper_hardening.py`, `test_pg_durable_kill_switch_is_enforced_across_connections` |
| 6.12 Execution Service (idempotent ids, reconciliation, partial fills, …) | 🧪 / ✅ replay | `execution/service.py`, `paper_venue.py` (SIMULATED venue): decision identity vs per-generation authorisation, NOT_SENT recovery (no blind retransmission), strictly causal fills, venue-attached protective stops, atomic reservations under DB locks, DB unique constraints, bounded retries, lookup after lost responses, rate limits, precision/min-notional, partial fills, amend/cancel, reconciliation on a consistent snapshot → kill switch, lifecycle timestamps | `tests/unit/test_paper_venue.py`, `tests/unit/test_execution_hardening.py`, `tests/integration/test_paper_engine.py`, `tests/integration/test_paper_hardening.py`, `tests/integration/test_postgres_execution.py` (PostgreSQL 16), `tests/integration/test_review_findings.py` (independent review, 10/10 fixed), `tests/integration/test_oco_protection.py` (OCO exit hand-over: the stop stays until the exit fills; partial, simultaneous, rejected, crash, restart), `tests/integration/test_migrations_and_pool.py` (pool liveness with pool_size=1, Alembic migrations, DB role); real-data replays: parity 729/729 and multi-strategy 2,183/2,183 steps reconciled, 0 unprotected positions, 0 fills before acceptance (`docs/evidence/PHASE4_EXECUTION_AUDIT.md`) |
| 6.13 Performance Auditor (suspend on deterioration, no auto-promotion to live) | 🧪 | `monitoring/paper_auditor.py`: shortfall vs cost assumption, drawdown on allocation, forward validation → SUSPENDED; never LIVE_CANDIDATE; sequential degradation detector (one-sided CUSUM vs validated Sharpe x haircut, frozen append-only reference, migration 0011) → SUSPENDED + slot vacated (`monitoring/degradation.py`, `docs/evidence/STRATEGY_DEGRADATION_ACCEPTANCE.md`; simulated power: slow backstop, years to detect a lost edge) | `test_auditor_suspends_but_never_promotes`, `tests/unit/test_degradation.py`, `tests/integration/test_degradation_audit.py`, `test_monitor_rejects_validated_strategy_that_no_longer_passes` |
| 6.14 System Guardian (health, freshness, budgets, alerts) | 🧪 | System Guardian (`monitoring/guardian.py`, `config/guardian.yaml`, migration 0012): deterministic checks of database (latency, schema head, connections), scheduler liveness, every scheduled job's punctuality (deferred = alive), permanent task failures / stuck leases / backlog, paper-feed connectivity, research-data freshness + dataset hashes, agents + recorded AI availability, API budget vs caps, disk/memory/load, ledger + audit hash chains, kill switch, connectors, alert delivery; append-only `guardian_runs`; alerts on change via the notification outbox (cooldown, 12 h re-alert, recovery notices, concurrent-run dedupe); bounded recovery (one `data_refresh` per 6 h, never after an integrity failure; HALT_NEW_ORDERS on a verified broken log); runs hourly (`system_health`), from host cron (`aiq guardian check --notify`, dead-man path incl. DB outage) and read-only on the dashboard (Operations, Command Center alerts). Real run on PostgreSQL 16 + real data: `docs/evidence/OPERATIONAL_MONITORING_ACCEPTANCE.md`. Telegram delivery still needs the owner's bot token; external error tracking (Sentry) not connected | `tests/unit/test_system_guardian.py` (18), `test_operations_shows_guardian_live_checks_and_last_run_alerts`, `test_fresh_database_reaches_head_without_schema_drift` |

## §7 Strategy factory
| Req | Status | Evidence |
|---|---|---|
| Full lifecycle incl. REJECTED/FAILED; logged transitions with version, actor, evidence, reason | ✅ | `registry/lifecycle.py`, `registry/db.py`; `test_registry.py`, `test_postgres_registry.py` |
| Registry fields (id, family, source, rationale, code version, params, dataset version, experiments, metrics, validation, weaknesses, state, deployment history) | ✅ | `registry/db.py`; paper deployment history in `paper_enrollments` (frozen config hash, forward start, status) |
| Tamper-evident experiment records | ✅ | Hash-chained ledger, concurrency-safe (`test_concurrent_ledger_appends_never_fork_the_chain`, `test_postgres_concurrent_ledger_appends_never_fork`), `aiq verify-ledger` |
| Deduplicate hypotheses; no retesting of failures without new evidence | ✅ | Fingerprint dedup, structure fingerprints, behavioural signatures, memory REFUTED; `test_duplicate_and_failed_hypotheses_are_blocked`, `test_repeated_hypothesis_is_not_developed_again` |

## §8 Strategy library
| Req | Status | Evidence |
|---|---|---|
| 7 baseline strategies | ✅ | `strategies/library.py`; real backtests in `BACKTEST_REPORT.md` |
| Benchmarks: cash, buy & hold, SMA | ✅ | `BENCHMARKS` |
| Exposure-/volatility-matched benchmarks | ❌ | planned |
| Market holding account (owner decision 2026-12-29, outside the original specification) | 🧪 | `portfolio/holding.py`, `market_data/fund_prices.py`, `config/holding.yaml`, migration 0015, `docs/MARKET_HOLDING.md`; `test_holding.py`; one real valuation from the public sources; paper calculation only, not a validated strategy |
| Diversified portfolio evaluation | 🟡 | Study protocol v2: multi-asset backtester, point-in-time universe with delisted pairs, 6 preregistered portfolio hypotheses (`docs/STUDY_PROTOCOL_V2.md`, `test_study_v2.py`); study v2-001 evaluated once on real data 2026-12-28: 0 of 6 passed, NO TRADE (`docs/evidence/STUDY_V2_001.md`); study v2-002 (order flow, funding, 100 coins) evaluated once 2026-12-28: 0 of 3 passed (`docs/evidence/STUDY_V2_002.md`); study v2-003 (US industry portfolios) evaluated once: 0 of 2 passed (`docs/evidence/STUDY_V2_003.md`); study v2-004 (markets outside the US) evaluated once: 0 of 1 passed (`docs/evidence/STUDY_V2_004.md`); study v2-005 (105 futures markets, long and short, `test_study_futures.py`) evaluated once: 0 of 1 passed (`docs/evidence/STUDY_V2_005.md`); study v2-006 (accounting factors, 4 regions, `test_study_factors.py`) evaluated once: 0 of 1 passed (`docs/evidence/STUDY_V2_006.md`); study v2-007 (currency value, `test_study_currencies.py`) evaluated once: 0 of 1 passed (`docs/evidence/STUDY_V2_007.md`) |

## §9 Machine learning
| Req | Status | Evidence |
|---|---|---|
| Logistic regression, LightGBM, XGBoost, RF, HMM evaluated | ✅ | `machine_learning/{models,hmm,pipeline}.py`; real study BTC/ETH 4h+1d, 100 configs, 20 validation looks → NO TRADE (`docs/ML_BASELINE_REPORT.md`, `docs/evidence/ml/`) | `test_ml_baselines.py` (17), `test_ml_study.py` (real data) |
| Time-aware features, train-only preprocessing, label construction | ✅ | `features.py` (causal), scaler inside each pipeline, labels aligned to next-open execution, boundary-crossing labels dropped | `test_features_are_causal_prefix_invariant`, `test_preprocessing_is_fitted_on_training_rows_only`, `test_labels_*`, `test_dataset_drops_labels_crossing_the_split_boundary` |
| Temporal CV with purging and embargo | ✅ | `cv.py` purged k-fold + purged walk-forward | `test_purged_kfold_*`, `test_purged_walk_forward_*` |
| Hyperparameter search controls | ✅ | `config/ml.yaml` v2: budget 8 configs/family, seeded, nested per-fold selection, validation-look budget per market, prior ML configs counted in DSR; every config ledgered (`ml_cv`) | `test_search_budget_is_a_hard_cap_and_seeded`, `test_ml_study.py` |
| Feature importance, calibration evaluation | ✅ | native + permutation importance; reliability table, ECE, Brier/log-loss vs base rate | `test_classification_and_calibration_metrics`; real values in the report |
| Model versioning, reproducible training, rollback | ✅ | `registry.py` (2026-12-13): DB-authoritative append-only registry (`ml_models`, `ml_evaluations`, `ml_events`), artifact loaded only if it matches the DB digest, activation re-derives the decision from stored inputs with current gates and verifies dataset/feature/protocol/ledger bindings, production activation owner-signed, rollback revalidates targets or suspends | `test_ml_baselines.py` (31 incl. malicious pickle, symlink, ledger tamper, concurrency), `test_ml_study.py` (real data, incl. validation-look budget) |
| Data drift monitoring | 🧪 | PSI vs stored training profile; scheduled `ml_drift_check` (daily) with automatic rollback for ACTIVE models; research drift validation vs dev measured on real data (PSI > 0.25, volatility features) | `test_drift_*`, `test_scheduled_drift_check_rolls_back_an_active_model_on_alert`; no model active, so no real operational drift run yet |
| Promotion only with incremental value vs simpler baselines after costs | ✅ | `promotion_decision`: all hard gates + DSR (ML-config and validation-reuse contexts) + beat B&H, SMA-200, exposure-matched and simpler ML families by ≥ 0.2 Sharpe; `activate` refuses otherwise; nothing auto-activates | `test_ml_study.py`; real run: 0/20 eligible |
| ML models in the strategy lifecycle / paper | ❌ | Not wired: an eligible model would go to the Critic path first; none eligible |
| Deep learning / RL | ❌ (by design) | §9: only after the simpler approaches; they show no edge yet |

## §10 Validation standards
| Req | Status | Evidence |
|---|---|---|
| Chronological splits, OOS, walk-forward | ✅ | `validation/splits.py`, anchored WF 2020/21/22 |
| Parameter sensitivity | ✅ | Neighbour-positive share (`param_stability` gate) |
| Cost stress | ✅ | 1.5×/2× costs gate |
| Dependence-aware bootstrap | ✅ | Block bootstrap CI of OOS Sharpe |
| Look-ahead detection | ✅ | `check_lookahead` (prefix invariance), also for AI code |
| Data leakage detection | 🟡 | Look-ahead + holdout sealing + sandbox gets no holdout. Data contamination policy v1 (`docs/DATA_CONTAMINATION_POLICY.md`): six information classes, literature screened by publication date before memory/prompts, MI purpose-gated, append-only exposure ledger (migration 0007), lineage labels (`tests/unit/test_information_policy.py`, `docs/evidence/STATISTICAL_INTEGRITY_ACCEPTANCE.md`). Contamination lineage audit (`aiq provenance audit`, `docs/evidence/CONTAMINATION_LINEAGE_AUDIT.md`, `tests/unit/test_contamination_lineage.py`): all artefacts downstream of holdout-period literature recorded, inherited by derived artefacts. Historical and prospective research lanes with separate memory namespaces and eligibility (`test_prospective_lane_uses_contemporary_research_but_never_claims_holdout_independence`). LLM latent knowledge recorded, not measurable or removable (stays 🟡) |
| Survivorship bias | ✅ (n/a) | BTC/ETH only; documented in RESEARCH_METHODOLOGY |
| Regime analysis | 🟡 | Regime Sharpe for AI strategies (dev data) |
| Concentration analysis | ✅ | `trade_concentration` gate (top-5 trade P&L share) |
| Multiple-testing correction, DSR | ✅ | Cross-run DSR + validation-reuse context (`STATISTICAL_INTEGRITY_AUDIT.md`) |
| Benchmark comparison | ✅ | Soft gate vs buy & hold |
| Holdout ledger, no iterative optimisation on holdout, reuse ≠ untouched | ✅ | `holdout_access` (0 accesses); F1 in the audit. Holdout results are labelled `supplementary_robustness_only` (direct or indirect LLM exposure), never definitive independent evidence (policy v1) |
| Count of attempted strategies/configurations | ✅ | Ledger (`grid_dev` 1,212 configs, 121 validation looks at audit time) |
| Prospective forward validation | 🧪 | Mandatory preregistered prospective validation for every strategy (`validation/prospective.py`, `config/prospective.yaml`, migration 0008, `docs/PROSPECTIVE_VALIDATION_PROTOCOL.md`): frozen manifest (code, features, params, model artifacts, sizing, costs, risk policy, protocol, acceptance) before the first observation; looks at 90/180/365 days on fixed windows; sample minima incl. autocorrelation-adjusted effective n; alpha fixed at registration from a convergent spending sequence (FWER ≤ 0.05 over all registrations); INSUFFICIENT_EVIDENCE / TERMINATED_SAFETY / INVALIDATED_MODIFIED verdicts, first verdict terminal; ingestion timestamps + bar digests (late or revised data block a PASS); simulated clocks never production evidence; lifecycle (LIVE_CANDIDATE/LIVE_APPROVED/ACTIVE) and ML production gates bound to the exact version and current configuration. Earlier rolling check `validation/forward.py` kept for monitoring. Two adversarial reviews, all findings fixed (`docs/evidence/PROSPECTIVE_VALIDATION.md`). Engineering simulations only: no strategy has real post-freeze data yet (NO TRADE). ML path not yet registered by production code (gate fails closed) | `tests/unit/test_prospective_validation.py` (33), `test_forward_validation_only_uses_bars_after_forward_start`, `test_pg_frozen_enrollment_trigger`, `test_registry_paper_strategies_are_enrolled_automatically`; 2026-12-23 review fix (`test_review_regressions.py`): audits load the whole forward window on 1h/4h. Owner-signed reinstatement opens a new registration and forward period from zero (`aiq reinstate`, migration 0014, `tests/integration/test_reinstatement.py`) |

## §11 Metrics
| Req | Status | Evidence |
|---|---|---|
| Gross/net/annualised returns, Sharpe, Sortino, Calmar, DSR, MaxDD, PF, expectancy, win rate, avg win/loss, exposure, turnover, trades, costs, tail risk (VaR/CVaR), benchmark-relative | ✅ | `backtesting/metrics.py`; `test_metrics_optimizer.py` |
| Slippage as separate metric | 🟡 | `impact_costs` (modelled) |
| Strategy correlation | 🟡 | Behavioural signature correlation (novelty), no portfolio correlation report |
| AI/infra operating costs | ✅ | Per-agent LLM cost accounting with request ids; real spend 0.70 USD for 7 runs (`docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md` §4) |
| Confidence intervals | ✅ | Sharpe CI95 (block bootstrap) |
| NO TRADE when nothing passes; never lower standards | ✅ | Real runs: all NO TRADE; thresholds unchanged (test) |

## §12 Risk management
| Req | Status | Evidence |
|---|---|---|
| Separate deterministic, versioned, configurable risk engine with defaults (0.25 %, 1 %, 10 %, no leverage/shorts) | ✅ | `risk/engine.py`, `config/risk/limits.v1.yaml`; `test_risk_engine.py`; 2026-12-23 review fix (`test_review_regressions.py`): non-finite inputs, unpriced holdings and future bars are rejected |
| Fee/slippage allowances in sizing | ✅ | `max_quantity_for_risk` |
| Kill switch with distinct modes | ✅ | `KillSwitch`, `Mode`; tests |
| Auditable rejection reasons | ✅ | `RiskDecision.reasons` |
| Enforcement independent of the LLM | ✅ | No LLM import in the deterministic core (test) |

## §13 Technology stack
| Item | Status |
|---|---|
| Python, Postgres, DuckDB/Parquet, pytest, Docker Compose | ✅ |
| Anthropic API for runtime agents | ✅ real calls (`docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md`) |
| Paper execution | 🧪 Own engine instead of Freqtrade (decision in `docs/PAPER_TRADING_GUIDE.md`) |
| FastAPI + Next.js + charts | 🧪 FastAPI backend `src/aiq/api/`, Next.js 16 static export `frontend/`, lightweight-charts; `tests/unit/test_api_dashboard.py`, browser check on real DB, guide `docs/DASHBOARD_GUIDE.md`; redesign 2026-12-31 (`docs/evidence/DASHBOARD_REDESIGN.md`) |
| Telegram | 🧪 notification-only, outbound `sendMessage`; tested with a test adapter and mocked API (`tests/unit/test_notifications.py`); real delivery needs the owner's bot token on the server |
| Pinned dependencies | ✅ `pyproject.toml` + `uv.lock` |

## §14 AI model and cost management
| Req | Status | Evidence |
|---|---|---|
| Provider interface, models by task complexity, verified model ids | ✅ selection + fallback real; escalation 🧪 | `agents/llm.py`, `llm.yaml` v2 (Haiku/Sonnet/Opus 5.5, escalation); `test_model_choice_by_agent_*`, `test_escalation_tier` |
| Daily/monthly caps, per-agent token budgets | 🧪 | Atomic worst-case reservations; `test_daily_spending_cap_*`, `test_concurrent_reservations_never_exceed_the_daily_cap`; 2026-12-23 review fix (`test_review_regressions.py`): timed-out calls are charged at worst case |
| Caching, bounded retries, dedup, fallback, structured output validation, usage + latency | 🧪 | `test_llm_gateway.py`; output limits and over-long replies fixed 2026-12-28 (`docs/evidence/LLM_OUTPUT_FAILURES_2026-12-28.md`), real confirmation pending |
| Deterministic engine continues when the LLM is unavailable | ✅ | Real run without a key: `PAUSED_NO_CREDENTIAL`, deterministic research unaffected (`docs/evidence/ai_engine/`) |

## §15 Data architecture
| Req | Status | Evidence |
|---|---|---|
| Historical OHLCV ingestion with validation, UTC, raw vs processed, versioned datasets, documented sources | ✅ | `market_data/*`, checksums; `test_data_and_config.py` |
| Real-time ingestion | ⏳ | Public, credential-free providers with failover (`market_data/rest_feed.py`, `config/markets/data_feeds.yaml`): Binance public REST primary, checksum-verified daily archives fallback, Coinbase public reference cross-check; decision-time integrity gate (`market_data/integrity.py`: incomplete, duplicates, off-grid/unclosed timestamps, missing bars, inconsistent prices, reference deviation, outages) → NO TRADE. **Externally verified** from a GitHub-hosted runner: all 6 series fresh + valid (`docs/evidence/market_data/ci_binance_rest_check_run49105526385.json`); archive fallback verified here (`archive_check_20261213.json`). Pending: the same check on the owner's VPS. Tests `test_market_data_integrity.py` |
| Extensible interfaces (trades, order book, funding) | 🟡 | `DataNeed` enum; only OHLCV implemented |
| Synthetic data only in labelled tests | ✅ | `synthetic_ohlcv` docstrings, test headers |

## §16 Security
| Req | Status | Evidence |
|---|---|---|
| Env-based config, secure secret storage | ✅ | `credentials.py` (env / *_FILE / .env), Docker secrets template |
| Never expose keys in frontend/logs/git/LLM context | ✅ | Log redaction, secret scan, empty sandbox env; `test_credentials.py` |
| Prompt-injection protection | ✅ | `untrusted.py`, schema-only outputs; `test_prompt_injection.py` |
| Generated code in a restricted environment without secrets | ✅ | Sandbox (kernel filter (seccomp) without files, network or processes, also in the unprivileged container: `test_sandbox_kernel_filter.py`, `docs/evidence/SANDBOX_KERNEL_FILTER.md`; rlimits, empty env); `test_sandbox.py`, `docs/evidence/ai_engine/sandbox_isolation.txt`; 2026-12-23 review fix (`test_review_regressions.py`): no state between requests, so a cache cannot hide look-ahead |
| Least privilege, separate keys, trade-only/no-withdrawal, IP restriction | 🟡 | Policy in `SECURITY.md`; PostgreSQL runtime role without UPDATE/DELETE on audit tables (`infrastructure/postgres/roles.sql`, `test_postgres_database_role_cannot_rewrite_append_only_logs`); runtime container user cannot edit config; exchange keys not used yet |
| Authentication, RBAC, audit logging | 🟡 | Owner actions need Ed25519-signed, scoped, expiring, single-use tokens ✅; owner key `owner-1` registered (owner-confirmed 2026-12-13); key-set pinning against unauthorised key replacement, signed rotation, immediate revocation, 72 h recovery, passphrase-encrypted keys (`security/owner_auth.py`, migration 0004, `tests/security/test_owner_key_security.py`, guide `docs/OWNER_KEY_SECURITY_GUIDE.md`) 🧪; tool-call audit + ledgers with recomputed hash chains ✅; dashboard users with roles viewer/operator/admin, scrypt passwords, expiring revocable sessions, lockout, hash-chained append-only `api_audit` (migration 0005), owner-only actions still need an owner signature; HttpOnly cookie + CSRF, adversarial review with 11 corrected findings (`src/aiq/api/`, `tests/unit/test_api_dashboard.py`, `tests/integration/test_api_postgres.py`, `docs/evidence/DASHBOARD_ACCEPTANCE.md`) 🧪 |
| Dependency scanning, backups | 🟡 | CI (`.github/workflows/ci.yml`, job `security`): pip-audit on the locked export + secret scan, bandit in `lint` ✅ (green on GitHub runners); verified backups (`src/aiq/dr.py`: pre-dump fingerprint + SHA-256 manifest, append-only `dr_events`, migration 0013) and automated restore drills (scratch database, schema/row/trigger/hash-chain-head verification, always dropped; `aiq db drill`, Docker hosts `infrastructure/vps/dr_drill.sh` with optional verified off-host copy; retention `aiq db prune`); System Guardian check `backups`; real drills on PostgreSQL 16 with 276 ledger records OK (0.75 s), Docker script run end to end incl. a recorded failure (`docs/evidence/BACKUP_DR_ACCEPTANCE.md`); drill on the owner's deployment and an off-host target: pending (cron entry + target are deployment steps) | `tests/integration/test_dr_drill.py` (7), `test_backup_and_restore_round_trip`, `test_backups_check_requires_recent_backup_and_verified_drill`, `test_backup_retention_keeps_daily_and_weekly_copies_and_never_other_files` |
| Authorization before paid services / real money | ✅ | Owner approved Claude API with caps; live disabled |

## §17 Dashboard
| Module | Status |
|---|---|
| Agent Control Center (tokens, costs, errors) | 🧪 `/agents/` (roster, tools, status, tokens/cost/latency per agent and model, queue, errors) |
| Strategy Factory, Operations & Logs | 🧪 `/strategies/` (+ detail with ledger, versions, critic, dev/validation backtest re-run matching the ledger), `/operations/` (health, freshness, connectors, tasks, failures, ledger + audit verification) |
| Command Center, Research Lab, Portfolio, Live/Paper, Risk Center | 🧪 `/`, `/portfolio/`, `/paper/` (simulated), `/live/` (always disabled), `/risk/` (capacity, kill switch engage = operator, release = admin + owner signature); evidence `docs/DASHBOARD_GUIDE.md` |

## §18 Autonomous operation
| Req | Status | Evidence |
|---|---|---|
| Scheduled data updates, evaluation, discovery, backtesting, validation, health | ✅ / ⏳ | `config/schedules/default.yaml` (data_refresh, research_cycle watchdog, ai_research_cycle, connector_health, strategy_monitor, system_health, ml_drift_check) |
| Persistent state across restarts, bounded concurrency, recovery, safe shutdown | ✅ | Real kill -9 / Docker restart run; `test_restart_recovery_*`, `test_interrupted_ai_task_resumes_*`; 2026-12-23 review fix (`test_review_regressions.py`): long tasks no longer block time-critical ones |
| Daily/weekly/monthly reports (performance, costs, risks, failed strategies, successful experiments, operational issues, recommended actions) | ✅ | `monitoring/reports.py`, scheduled `periodic_reports` (hourly tick, one report per closed UTC day / ISO week / month), `aiq report`; generated from the real platform DB (`docs/evidence/reports/`); 2026-12-13: bounded catch-up, atomic locked writes, period vs current health, freshness per symbol/timeframe, time-weighted returns excluding `capital_flows` | `test_periodic_reports.py` (9); "report ready" notices via notification-only Telegram 🧪; email ❌ |

## §19 Deployment and promotion
| Req | Status | Evidence |
|---|---|---|
| Default research/paper; live needs owner authorization | ✅ | `Settings._fail_closed`; `test_live_mode_fails_closed`, `test_unauthorized_live_activation_is_blocked` |
| Material modification returns to validation; AI strategies never bypass paper | ✅ | Code-hash versioning; AI strategies max state VALIDATED; validated components are adopted automatically into the isolated experimental RESEARCH registry only (`research/adoption.py`, no lifecycle/paper/live effect; `test_ai_engine.py` adoption tests) |
| Environments 1–5 | 🟡 | Dev, research sandbox, backtesting ✅; paper 🧪 (simulated venue, real data); live ❌ (disabled) |
| Deployment package (VPS), CI | 🟡 | `docs/DEPLOYMENT_GUIDE.md`; hardened `docker-compose.yml` (health checks, limits, log rotation, read-only FS, localhost-only ports, migrate one-shot); GitHub Actions CI: Docker image build + Compose startup + health checks pass on a GitHub-hosted runner (isolated staging) ✅; scripted VPS install/update (`infrastructure/vps/bootstrap.sh`, `deploy.sh`, shellcheck in CI); deployment readiness (2026-12-19): read-only host audit `infrastructure/vps/preflight.sh` (firewall, sshd, NTP, public listeners, compose port binding, `.env`/secret permissions, no exchange credentials, live trading disabled, config drift, services, schedule, off-host backup), managed host schedule `install_cron.sh` (Guardian dead-man, daily verified backup, monthly drill), `deploy.sh` stops on an unverifiable pre-update dump and drills after each update; the CI `docker` job runs `dr_drill.sh --drill` and the audit on the staging stack (`docs/evidence/VPS_READINESS_ACCEPTANCE.md`, `tests/unit/test_vps_scripts.py`); first real deployment 2026-12-14 on the owner's laptop (Docker Desktop, main `2cb4132`: 4 services healthy, migrations 0009, datasets built; concurrent download race found and fixed, `tests/unit/test_binance_download.py`); 24/7 VPS not deployed (owner chose the laptop for now); branch protection must be enabled by the owner (proxy refuses settings writes) |

## §20 Repository structure, CLAUDE.md, subagents
✅ Layout per §20 (`src/aiq/...`, `config/`, `tests/{unit,integration,regression,security}`), `CLAUDE.md`,
`.claude/agents/` dev subagents vs runtime agents (`docs/AGENT_DEFINITIONS.md`).

## §21 Acceptance criteria
See `docs/TEST_REPORT.md`:
- Partial fills, execution-side connectivity loss, crash recovery without retransmission, protection failures and
  emergency cancel/flatten without a new bar are covered for the paper venue (Phase 4 + execution audit, tests in
  `tests/unit/test_execution_hardening.py`, `tests/integration/test_paper_hardening.py`,
  `tests/integration/test_postgres_execution.py`). Live orders don't exist.
- End-to-end research on real data with an independent verdict: ✅. The result was NO TRADE.
- Paper trading support: 🧪 simulated venue on real data (Phase 4, `docs/PAPER_TRADING_GUIDE.md`).

## §22–23 Roadmap and deliverables
- Phases 0–2 are ✅.
- Phase 3 (Strategy Factory) is ✅ deterministic and ✅ AI (real runs; no approved strategy yet).
- Phases 4–7 are ❌.
- Deliverables: all present except `PAPER_TRADING_GUIDE.md` and `DEPLOYMENT_GUIDE.md`. Interim deployment steps
  are in `OPERATIONS_RUNBOOK.md` and `AI_AGENT_RUNTIME.md`.

## §25 Non-negotiable rules
✅ All observed:
- No fabricated results.
- NO TRADE output.
- Holdout accessed 0 times.
- Failed experiments ledgered.
- No AI override of risk.
- Live trading disabled.
- No credentials exposed.
- No auto-promotion.

## §26 Full Autonomy Mode
| Req | Status | Evidence |
|---|---|---|
| Optional mode, disabled by default, owner-authorised | 🧪 | `risk/autonomy.py` + `config/autonomy.yaml` v2 (disabled): owner authorisation by signed token (not a CLI flag) bound to mandate + risk-limits hash, expiry, revocation under a DB lock, kill switch unavailable → SUSPENDED, schema-validated config, evidence read from trusted records only, append-only hash chain with recomputed hashes and unique prev_hash; never-autonomous actions (capital, limits, leverage, permissions) always denied; gated promotion / staged capital checks; `aiq autonomy`. No live path exists, so live promotion is always denied (`docs/FULL_AUTONOMY_MODE.md`) | `test_autonomy_mode.py` (35 incl. adversarial), `tests/acceptance/test_integrated_acceptance.py::test_live_execution_is_impossible` |
| Autonomous discovery, development, backtesting, optimisation, validation | ✅ | Research loop (real) and AI engine (real: 7 runs, 2 code strategies evaluated, `docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md`) |
| Continuous research and improvement; NO TRADE doesn't stop research | ✅ | `test_no_trade_does_not_stop_research_*`, real 14-cycle run |
| Automatic operational recovery | ✅ | Leases, watchdogs, restart recovery (real) |
| Champion–Challenger with independent forward testing | 🟡 | 🧪 Challengers paper-trade next to the champion; frozen 90-day forward contest decided once by a paired HAC test + drawdown + prospective + kill-switch conditions; only paper roles change (`src/aiq/portfolio/champion_challenger.py`, `config/champion_challenger.yaml`, migration 0010, `tests/integration/test_champion_challenger.py`, SYNTHETIC data; `docs/evidence/CHAMPION_CHALLENGER_ACCEPTANCE.md`). Staged paper capital: challengers trade at 0.25 of a full risk budget until they win (`portfolio/optimizer.py`, `docs/evidence/PORTFOLIO_OPTIMISATION_ACCEPTANCE.md`). Open: contest on paper-ledger fills; no real contest yet |
| Autonomous paper trading, promotion, reallocation, execution, suspension/retirement, staged capital | 🟡 | Paper: scheduled `paper_step`/`paper_reconcile`/`paper_audit`, auto-enrolment, reallocation, suspension 🧪; autonomous VALIDATED → PAPER_TRADING promotion through the deterministic, ledgered promotion gate (`registry/promotion.py`, `config/promotion.yaml`, `aiq promotion`; `tests/integration/test_paper_promotion.py` 18, `docs/evidence/AUTONOMOUS_PAPER_PROMOTION.md`) 🧪, no real candidate promoted yet (all real runs NO TRADE). Automatic replacement 🧪: degraded champions vacate their slot, the scheduled `strategy_replacement` retires unreversed auditor suspensions after 30 d and fills the slot through the same promotion path (`portfolio/replacement.py`, `tests/integration/test_strategy_replacement.py`, SYNTHETIC data). Promotion to live and staged capital ❌ (owner only, Phase 7) |
| Never expand capital, limits, leverage or permissions without approval | ✅ | No code path can; config changes need owner (CLAUDE.md, tests) |
| AI code never touches production infrastructure / bypasses pipeline | ✅ | Sandbox, no deployment tools for agents |
| Rollback, emergency suspension, immutable audit logs | 🟡 | Kill switch + ledger ✅; ML model rollback ✅ (automatic on drift, `test_scheduled_drift_check_*`); strategy-version rollback ❌ |
| Runs without Claude Code / browser | ✅ deterministic / 🟡 AI | Docker service with own credentials (real, without LLM); real AI runs used a detached orchestrator process that no Claude Code turn drives, inside the development container. A real-LLM run on an owner host is pending |

## §27 Connectors and integration
| Req | Status | Evidence |
|---|---|---|
| 27.1 Discovery of MCP servers, plugins, skills, directories | ✅ | Phase 0 inventory in `docs/CONNECTORS.md` |
| 27.2 Market data (exchange OHLCV) | ✅ | Binance public archive |
| 27.2 Real-time data, news, macro, sentiment | ❌ | Phase 4 / 3b |
| 27.2 Research: GitHub, arXiv, Semantic Scholar, academic DBs | ✅ | OpenAlex, Crossref, arXiv, GitHub real calls; Semantic Scholar 429 (`CONNECTOR_STATUS.md`) |
| 27.2 Web search | ❌ | No authorised runtime web-search API configured (would be a paid service; needs owner approval) |
| 27.2 Development: GitHub, Docker, Python | ✅ | Used in development; Docker image built |
| 27.2 Infra: Postgres, DuckDB ✅; monitoring 🧪 (System Guardian, own code, no external service); external error tracking ❌ (Sentry connector sign-in expired; hosted error tracking would be a new external service and needs owner approval) | 🟡 | `tests/unit/test_system_guardian.py` |
| 27.2 Telegram/email | 🧪 Telegram / ❌ email | Notification-only Telegram (`src/aiq/notifications.py`, migration 0009, `notify_dispatch` every 5 min, `aiq notify`): incidents, AI pauses, lifecycle, prospective verdicts, dead tasks, reports; redaction, no inbound path, durable outbox, claims, rate limits; security review findings fixed (`docs/evidence/TELEGRAM_ACCEPTANCE.md`). No real message sent yet (no token; host blocked in the dev container) |
| 27.2 Trading: CCXT/Freqtrade/sandbox | 🟡 | Simulated venue behind an `ExchangeAdapter` protocol; CCXT/testnet not added (exchange APIs blocked here, no credentials; needs owner approval) |
| 27.3 Connector registry with name, version, capabilities, auth, permissions, status, limits, costs, quality, security class, fallbacks | ✅ | `config/connectors/*.yaml` |
| 27.3 Tool Gateway, dynamic tool selection | 🟡 | `ToolGateway` (allow-list + audit) ✅; selection = rotated fallback by health, not cost/latency scoring |
| 27.4 Runtime integrations independent of Claude Code; health checks, retries, caching, rate limits, fallback, fail safe | ✅ | `MultiSourceSearch` (cool-down, MIN_INTERVAL), `connector_health` task, LLM availability state machine |
| 27.5 Custom MCP servers / internal services | ❌ | Direct adapters used instead (justified: deterministic, latency-sensitive) |
| 27.6 Least privilege, no trading creds for research, untrusted input, owner approval for sensitive things | ✅ | Tool allow-lists, sandbox, untrusted wrapper |
| 27.7 Periodic evaluation of new integrations, proposals | ❌ | Planned (connector health covers failing connectors only) |
| 27.8 Deliverables CONNECTORS, CONNECTOR_SECURITY_POLICY, templates, health monitoring, integration tests | ✅ | `docs/CONNECTORS.md`, `docs/CONNECTOR_SECURITY_POLICY.md`, `config/connectors/_template.yaml`, `connector_health`, `test_ai_engine.py` (fixture), real calls |
| 27.8 CONNECTOR_REGISTRY.md, INTEGRATION_ARCHITECTURE.md | ❌ | To write (content partly in CONNECTOR_STATUS / AI_RESEARCH_ENGINE) |

## Remaining mandatory requirements (prioritised, 2026-12-13 final integration acceptance)
Resolved since the previous list: Anthropic credit topped up and automatic `PAUSED_BILLING` recovery verified for
real; Docker build + Compose start verified on GitHub-hosted CI; fresh public market data verified from CI
(`docs/evidence/FINAL_INTEGRATION_ACCEPTANCE.md`).

| # | Requirement (spec) | Status | Next step |
|---|---|---|---|
| 1 | Secure deployment + disaster recovery (§13, §16, §19) | 🟡 package + staging CI + laptop deployment; 🧪 verified backups + automated restore drill (real drill in the dev environment, Docker drill + readiness audit in CI) | owner authorises a VPS; `bootstrap.sh` + `deploy.sh` (installs the schedule); `preflight.sh` without FAIL; an off-host target (`install_cron.sh --offhost`) |
| 2 | Real-time market data on the deployment (§15, §27.2) | ⏳ verified from CI | `aiq market-data-check --require-fresh` on the VPS |
| 3 | Prospective forward validation (§10, §26) | 🧪 preregistered protocol + gates implemented and tested (engineering simulations); needs fresh data + a paper strategy for real evidence | runs automatically once 2 holds and a strategy reaches paper |
| 4 | Operational monitoring + Telegram notifications (§6.14, §17, §18, §27.2) | 🧪 System Guardian implemented, tested and run for real on PostgreSQL (`docs/evidence/OPERATIONAL_MONITORING_ACCEPTANCE.md`); 🧪 Telegram (test adapter) | owner creates a bot token (free) and sets it on the server → real delivery; host cron/Task Scheduler entry on the deployment |
| 5 | Professional FastAPI + Next.js dashboard (§13, §17) | 🧪 implemented and tested (`docs/DASHBOARD_GUIDE.md`); deployment with the VPS step | — |
| 6 | Authentication + role-based access control (§16, §17) | 🧪 owner Ed25519 ✅; dashboard users, roles, sessions, lockout, audit (`src/aiq/api/auth.py`) | — |
| 7 | Market Intelligence Agent (§6.8) | ✅ merged (PR #13) and accepted with real sources + real API (`docs/evidence/MARKET_INTELLIGENCE_ACCEPTANCE.md`) | — |
| 8 | Champion–Challenger lifecycle with forward testing (§26) | 🧪 forward contests + staged paper capital for challengers (SYNTHETIC) | real contest needs 2 paper strategies on one symbol + fresh data |
| 9 | Autonomous paper promotion and replacement (§26) | 🧪 promotion gate; replacement by a decided forward contest or, after a degradation suspension, by the best validated candidate through the same gate (`docs/evidence/STRATEGY_DEGRADATION_ACCEPTANCE.md`) | real evidence after 2/3 |
| 10 | Portfolio optimisation (§6.10) | 🧪 risk-budget optimiser with staged challengers (SYNTHETIC tests) | real allocation once ≥1 strategy is in paper |
| 11 | Full Autonomy Mode integration (§26) | 🟡 switch + mandate binding, **disabled** | stays disabled; only with owner-signed authorisation |
| 12 | ML in the strategy lifecycle (§9) | ❌ none eligible | re-run study protocol v2 |
