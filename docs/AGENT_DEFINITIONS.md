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

**Continuous Autonomous Research Loop** (`src/aiq/research/loop.py`): the Orchestrator runs these task kinds without
user prompts: `research_cycle` (Quant Research role: deterministic failure analysis + candidate planning),
`evaluate_candidate` (Backtesting/Optimization + Critic), `cycle_finalize` (Critic champion–challenger, report, next
cycle), `literature_scan` (Alpha Discovery source search), `strategy_monitor` (Performance Auditor re-validation).
Per-agent persistent state is in the `agent_state` table.

Implemented so far: deterministic backtesting, optimization, Critic gates and Risk Guardian core (Phase 1). Phase 2
added the Orchestrator runtime (durable task store + scheduler) and the **Alpha Discovery** agent. That agent reads
untrusted material, returns structured hypotheses, and a deterministic scope check filters them (long-only, no
leverage, universe and timeframes, OHLCV-only). It submits them through `hypothesis.submit` as DISCOVERED registry
entries, deduplicated by fingerprint. Other LLM agents follow the same pattern in Phase 3.

## Model tiers (config/agents/llm.yaml)
| Tier | Primary → fallback | Used for |
|---|---|---|
| reasoning | claude-opus-5-5 → claude-sonnet-5-5 | discovery, research specs, critique |
| general | claude-sonnet-5-5 → claude-haiku-5-5 | routine agent tasks |
| cheap | claude-haiku-5-5 | classification, extraction |

Budgets approved by the owner on 2026-12-12: **2 USD per day, 30 USD per month** (hard caps). LLM use additionally requires
`enabled: true` in `config/agents/llm.yaml`, `AIQ_LLM_ENABLED=true` and an Anthropic credential in the runtime
environment. All three are currently off or absent.
