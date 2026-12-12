# AGENT_DEFINITIONS

Two kinds of agents. Don't confuse them.

## Development subagents (Claude Code, `.claude/agents/`)
Help build this repository. They have repo access and never hold runtime credentials.
- `quant-critic`: adversarial review of strategy/backtest/validation changes (read-only).
- `risk-security-auditor`: review of risk, execution, config, secrets and permissions (read-only).
- `strategy-developer`: implements specified strategies against the `Strategy` interface, with tests.

## Runtime agents (deployed platform, `config/agents/runtime_agents.yaml`, Phase 2+)
| Agent | LLM tier | Can | Cannot |
|---|---|---|---|
| Chief Orchestrator | general | schedule tasks, enforce budgets, dedupe | trade, change limits |
| Alpha Discovery | reasoning | search sources, submit structured hypotheses (source, rationale, rules, data, weaknesses, validation plan) | run code outside sandbox |
| Quantitative Research | reasoning | turn hypotheses into formal specs | approve |
| Strategy Development | general | write strategy code in sandbox + tests | touch config/risk, holdout, secrets |
| Backtesting / Optimization | deterministic | run `aiq research` on dev/validation | access holdout |
| Independent Critic | deterministic gates + optional LLM commentary | issue REJECTED / NEEDS_REVIEW / APPROVED_FOR_PAPER | modify strategies, approve live |
| Market Intelligence | cheap | collect timestamped, sourced items | feed undated info into backtests |
| Market Regime | deterministic first | classify regimes (interpretable stats) | — |
| Portfolio Management | general | propose allocations | bypass Risk Engine |
| Risk Guardian | deterministic | evaluate intents, engage kill switch | release kill switch |
| Execution Service | deterministic | place orders from approved intents only | accept unapproved orders |
| Performance Auditor | general | compare live/paper vs expectations, suspend | promote strategies |
| System Guardian | deterministic | health checks, alerts | — |

Phase 1 implements the deterministic parts (backtesting, optimization, Critic gates, Risk Guardian core) as code.
No LLM agent is running yet.
