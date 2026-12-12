# Changelog

## 0.4.1 — 2026-12-12 (real Claude API acceptance run)
- Seven genuine AI research runs with the owner's key; evidence in `docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md`
  and `docs/evidence/real_llm/` (logs, DB export, AI-generated code).
- Fixes found by the real runs: JSON-safe dates in run sources; billed usage and request ids kept for schema-invalid
  replies (provider parses itself); probe maps 401/403 to auth errors; pair spelling normalised before the unchanged
  universe check; grammar designs no longer use the daily code budget; prompts describe the sandboxed-code path;
  unusable output from every model is `LLMOutputRejected`, not an outage; two descriptive length limits widened.
- Tests are hermetic against a real key in the environment. New: `scripts/export_ai_evidence.py`.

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
