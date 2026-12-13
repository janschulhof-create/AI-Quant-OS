# OPERATIONS_RUNBOOK (Phase 2 + Continuous Autonomous Research Loop)

## Start / stop
- `uv run aiq orchestrator --concurrency 2`: runs the scheduler (`config/schedules/default.yaml`) and task workers
  until SIGTERM or Ctrl-C. In-flight tasks finish first; nothing new is claimed after stop.
- `uv run aiq status`: task counts by status, LLM spend today and this month, and whether LLM use is enabled.
- After a crash, just start it again with the same `--worker-id`: its own RUNNING tasks are re-queued at once
  (`restart recovery: N task(s) ... re-queued`); tasks of other workers are reclaimed when their lease expires. Long
  tasks renew their lease every `lease/3` seconds. A worker that lost its lease can't overwrite results (fencing token).
- Several orchestrator processes (different `--worker-id`) can share one PostgreSQL database for more throughput
  (`SKIP LOCKED` claims). Evaluation is CPU-bound, so threads within one process add little.

## Continuous Autonomous Research Loop
- Nothing to start by hand: the `research_cycle` watchdog in `config/schedules/default.yaml` starts cycle 1 and
  repairs the chain if it ever breaks. Each finished cycle schedules the next one `cycle_interval_seconds` later.
- Budgets (`config/research_loop.yaml`): `max_cycles_per_day`, `candidates_per_cycle`, `max_total_trials` (all dev
  trials ever ledgered; when reached, cycles close as `BUDGET_EXHAUSTED` but the loop and monitoring keep running),
  plus the LLM caps in `config/agents/llm.yaml`. None of these settings changes a validation gate or risk limit.
- Results: `reports/cycles/cycle_NNNN.json` (failure analysis, plan with the reason for each candidate, outcomes,
  champion events, next cycle time) and `aiq status` (cycles, agents, tasks).
- A challenger that passes every gate needs a better OOS Sharpe than the symbol's champion (+0.2) and one ledgered
  holdout confirmation by the Critic before it can enter PAPER_TRADING. Live trading is never reached automatically.
- Literature search (arXiv, `config/connectors/arxiv_api.yaml`) stores material as untrusted data. Only the LLM Alpha
  Discovery agent reads it, and only while LLM use is enabled; its grammar proposals join the next cycle and go
  through the same validation. Set the connector `status: disabled` to switch it off.

## Enabling LLM agents (owner decision)
1. Put an Anthropic credential into the runtime environment only (`ANTHROPIC_API_KEY`, or `ant auth login` on the
   host). Never put it in the repo, logs or chat.
2. Set `enabled: true` in `config/agents/llm.yaml` and `AIQ_LLM_ENABLED=true` in the environment.
3. Check `aiq status`. Caps are 2 USD per day and 30 USD per month. A request is refused before sending if its worst-case
   cost could exceed the remaining cap. Refusals are logged in `llm_usage` with status `budget_refused`.
To disable immediately, set `AIQ_LLM_ENABLED=false`. Research agents stop. Data refresh, backtesting, risk and
(later) paper trading keep running.

## Periodic reports (§18)
- The orchestrator's hourly `periodic_reports` task writes, once per closed UTC period, `reports/periodic/daily/<YYYY-MM-DD>.md`,
  `weekly/<YYYY-Www>.md` and `monthly/<YYYY-MM>.md` (plus `.json`). A missed tick or a restart only delays a report.
- Manually: `uv run aiq report daily|weekly|monthly [--label 2026-12-11|2026-W50|2026-11] [--overwrite]`, or
  `uv run aiq report due` for everything still missing.
- Content: paper performance (SIMULATED venue), LLM and simulated trading costs, kill-switch changes, order rejections,
  execution incidents, holdout accesses, lifecycle transitions (failed and successful), ledgered experiments, task
  failures, LLM availability changes, unhealthy connectors, market-data age, and rule-based recommended actions. A
  section whose source table does not exist yet says so; nothing is estimated.
- Since 2026-12-13: missed periods are caught up oldest first, at most 14 daily / 8 weekly / 6 monthly back
  (`MAX_CATCH_UP`); files are written atomically (temp + fsync + rename, JSON before the Markdown completion marker)
  under an exclusive lock, so two writers or a crash never leave a torn or duplicate report. PERIOD metrics and
  CURRENT HEALTH (kill switch, market-data freshness per active symbol/timeframe, connectors, LLM availability, as of
  generation time) are separate sections. Paper returns are time-weighted from the last snapshot at or before the
  period start, with external capital movements (`capital_flows`) excluded. Telegram / e-mail delivery: later.

## Failure handling
| Symptom | Behaviour | Action |
|---|---|---|
| LLM provider down | Bounded retries, fallback model, then `LLMUnavailable`; task retried with backoff, then DEAD | None. Check `llm_usage` errors |
| Budget exhausted | Task ends DEAD (permanent), no spend | Wait for the next day or month, or owner raises the cap |
| Data download fails | Bounded retries, task retried with backoff | Check network or egress |
| Task keeps crashing | DEAD after `max_attempts` | Inspect `tasks.error` |
| Cycle stuck (finalize keeps deferring) | Bounded by `max_defers`; watchdog starts a new cycle afterwards | Inspect `tasks` for the cycle prefix `cycle:N:` |
| Grammar exhausted | Cycle closes `GRAMMAR_EXHAUSTED`; loop continues | Enable LLM discovery or extend the grammar (new version) |
| Ledger verification fails | `system_health.ledger_ok=false` | Stop research, investigate tampering |

## Useful SQL
`SELECT kind,status,attempts,error FROM tasks ORDER BY updated_at DESC LIMIT 20;`
`SELECT date_trunc('day',ts),sum(cost_usd) FROM llm_usage GROUP BY 1 ORDER BY 1 DESC;`
`SELECT * FROM tool_audit WHERE allowed=0 ORDER BY ts DESC;`
`SELECT n,status,started_at,finished_at,summary->>'outcomes' FROM research_cycles ORDER BY n;`
`SELECT agent,status,runs,failures,last_outcome FROM agent_state;`

## Production operations (2026-12-13)
Deployment, firewall, backups, update/rollback and emergency shutdown on a VPS: `docs/DEPLOYMENT_GUIDE.md`.
- **Health**: `aiq health --orchestrator` (DB reachable, schema at Alembic head, orchestrator heartbeat < 180 s);
  dashboard `GET /healthz`. Docker restarts unhealthy services (`restart: unless-stopped`).
- **Market data**: `aiq market-data-check [--provider binance_public_rest] [--require-fresh]` shows, per provider and
  symbol/timeframe, availability, age, integrity issues and the reference deviation. Paper reports list the provider
  used (`data_provider`) and `feed_unavailable` events; data failing freshness or integrity gives NO TRADE
  (`docs/MARKET_DATA_PROVIDERS.md`).
- **AI research billing**: an exhausted Anthropic balance sets `PAUSED_BILLING` (no retries, no model fallback);
  after the cool-down (`auth_cooldown_seconds`, 1 h) a free probe resumes automatically once credit exists. No manual
  restart. Spend: `aiq cost-report`; hard caps 2 USD/day, 30 USD/month; kill switch `AIQ_LLM_ENABLED=false`.
- **Owner keys**: `aiq owner keyset` (pinned vs configured key set, pending recovery). Rotation / revocation /
  recovery: `docs/OWNER_KEY_SECURITY_GUIDE.md` (Czech). A key-set change without a signed rotation disables every
  owner action (fail closed).
- **CI**: required checks `lint`, `tests`, `security`, `docker` (`.github/workflows/ci.yml`); the informational
  `market-data` job checks the public providers. Paid API tests: `real-api.yml`, manual, environment `paid-api`.
