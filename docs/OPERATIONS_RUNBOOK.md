# OPERATIONS_RUNBOOK (Phase 2 scope)

## Start / stop
- `uv run aiq orchestrator --concurrency 2`: runs the scheduler (`config/schedules/default.yaml`) and task workers
  until SIGTERM or Ctrl-C. In-flight tasks finish first; nothing new is claimed after stop.
- `uv run aiq status`: task counts by status, LLM spend today and this month, and whether LLM use is enabled.
- After a crash, just start it again. Tasks whose lease expired are reclaimed automatically. A worker that lost its
  lease can't overwrite results (fencing token).

## Enabling LLM agents (owner decision)
1. Put an Anthropic credential into the runtime environment only (`ANTHROPIC_API_KEY`, or `ant auth login` on the
   host). Never put it in the repo, logs or chat.
2. Set `enabled: true` in `config/agents/llm.yaml` and `AIQ_LLM_ENABLED=true` in the environment.
3. Check `aiq status`. Caps are 2 USD per day and 30 USD per month. A request is refused before sending if its worst-case
   cost could exceed the remaining cap. Refusals are logged in `llm_usage` with status `budget_refused`.
To disable immediately, set `AIQ_LLM_ENABLED=false`. Research agents stop. Data refresh, backtesting, risk and
(later) paper trading keep running.

## Failure handling
| Symptom | Behaviour | Action |
|---|---|---|
| LLM provider down | Bounded retries, fallback model, then `LLMUnavailable`; task retried with backoff, then DEAD | None. Check `llm_usage` errors |
| Budget exhausted | Task ends DEAD (permanent), no spend | Wait for the next day or month, or owner raises the cap |
| Data download fails | Bounded retries, task retried with backoff | Check network or egress |
| Task keeps crashing | DEAD after `max_attempts` | Inspect `tasks.error` |
| Ledger verification fails | `system_health.ledger_ok=false` | Stop research, investigate tampering |

## Useful SQL
`SELECT kind,status,attempts,error FROM tasks ORDER BY updated_at DESC LIMIT 20;`
`SELECT date_trunc('day',ts),sum(cost_usd) FROM llm_usage GROUP BY 1 ORDER BY 1 DESC;`
`SELECT * FROM tool_audit WHERE allowed=0 ORDER BY ts DESC;`
