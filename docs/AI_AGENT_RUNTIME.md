# AI Agent Runtime

_2026-12-12, PR #3. Runtime agents run inside the platform through `LLMGateway`. They have no repository access,
no shell and no credentials._

## Agents and model choice by task complexity (`config/agents/llm.yaml` v2)
| Agent | Task | Tier → models (primary, fallback) | Effort / max output |
|---|---|---|---|
| research_orchestrator | choose directions from memory | cheap → Haiku 5.5, Sonnet 5.5 | medium / 4k |
| alpha_discovery | hypotheses from literature | general → Sonnet 5.5, Haiku 5.5 | high / 6k |
| quant_research | precise, causal strategy design | general → Sonnet 5.5, Haiku 5.5 | high / 8k |
| strategy_developer | executable code under the sandbox contract | general → Sonnet 5.5, Haiku 5.5; retry after failed code: reasoning → Opus 5.5, Sonnet 5.5 | high / 12k |
| optimization | dev-only grid refinement | cheap → Haiku 5.5, Sonnet 5.5 | medium / 2k |
| critic | adversarial review, veto only | reasoning → Opus 5.5, Sonnet 5.5 | high / 4k |
| market_intelligence | assessment of collected items | cheap → Haiku 5.5, Sonnet 5.5 | low / 5k |

All agents use structured outputs (a JSON schema in `output_config.format`). Each output is re-validated
independently.

"Max output" covers the model's thinking plus its answer. The API does not enforce text or list lengths, so text that
only people read is shortened with the mark `[…]` (`agents/prose.py`) instead of rejecting the whole paid
reply. Code, parameters and strategy rules are never shortened: a reply that breaks their limits is still rejected.
When a reply is cut off at the limit, the fallback model is asked with one step less thinking effort.

## Credentials (secure configuration)
Sources, first match wins (`aiq/agents/credentials.py`):
1. The environment variable `ANTHROPIC_API_KEY`, or `ANTHROPIC_AUTH_TOKEN`. This covers a cloud secret store, a
   systemd `EnvironmentFile`, or a compose variable.
2. `ANTHROPIC_API_KEY_FILE`, a path to a file that holds the key. This is the Docker or Kubernetes secrets route,
   and it is preferred on a server. Use `chmod 600`.
3. A `.env` file in the repository root. It is gitignored, ignored by Docker builds, and never overrides real
   environment variables. A warning is logged when it is group- or world-readable.

How the key is protected:
- The key value is passed only to the Anthropic SDK client constructor.
- `Credential.__repr__` hides it. Logs and the dashboard show only `env:ANTHROPIC_API_KEY (fingerprint 1a2b3c4d)`,
  the first 8 hex digits of its SHA-256.
- `SecretRedactionFilter` rewrites every log record, including tracebacks. It removes known secret values and
  secret-shaped strings (`sk-ant-…`, GitHub tokens, AWS keys, private keys).
- `aiq secret-scan` and `tests/security/test_credentials.py` scan every tracked file. The same test checks that
  `.env` is ignored by both git and Docker.
- The sandbox runs with an empty environment, so AI-generated code never sees the key.
- LLM prompts never contain secrets.

Server setup:
```bash
mkdir -p secrets && umask 077 && printf '%s' "<paste key here>" > secrets/anthropic_api_key   # never commit
# docker-compose.yml: uncomment ANTHROPIC_API_KEY_FILE + secrets (see comments), then:
docker compose up -d --build
docker compose exec orchestrator aiq llm-check
```

## Activation, pause and automatic resume
AI agents are active when all of these hold:
- `llm.yaml enabled: true` (owner-approved 2026-12-12);
- the kill switch `AIQ_LLM_ENABLED` is not `false`;
- a credential exists.

A key added to `.env` while the service runs is picked up on the next availability check, without a restart.

| State | Cause | Resumes when |
|---|---|---|
| `ACTIVE` | everything available | |
| `PAUSED_NO_CREDENTIAL` | no key | a key appears (env/file/.env) |
| `PAUSED_DISABLED` | kill switch or `enabled: false` | the switch is turned back on |
| `PAUSED_BUDGET` | less than 0.05 USD left of the daily or monthly cap | next UTC day or month |
| `PAUSED_PROVIDER` | API unreachable (all models failed) | a free Models API probe succeeds after a 15 min cool-down |
| `PAUSED_AUTH` | 401/403 | a probe succeeds after a 1 h cool-down (e.g. a new key) |
| `PAUSED_BILLING` | provider account has no credit (HTTP 402 or 400 "credit balance is too low"); found in the real check of 2026-12-13 | one real call after the 1 h cool-down succeeds (the free probe cannot see billing) |

Every change of state is appended to `llm_runtime_events`. The `ai_research_cycle` watchdog retries every 3 hours.
Deterministic research never checks availability and keeps running in every state.

## Budget enforcement
Before each request, the gateway computes the worst-case cost: the estimated input plus `max_tokens` of output, at
conservative list prices. The request is refused if that cost could exceed the daily cap (2 USD), the monthly cap
(30 USD) or the agent's daily token budget. Refusals are recorded as `budget_refused`.

## Cost accounting
`llm_usage` stores one row per call with these fields:
- agent, model, status (`ok`, `cached`, `transient_error`, `fatal_error`, `auth_error`, `unavailable`,
  `budget_refused`, `probe_ok`);
- input and output tokens;
- cost in USD;
- latency.

Ways to read it:
- `LLMGateway.usage_by_agent(since)` aggregates the rows.
- `aiq dashboard` (127.0.0.1:8765, optional `AIQ_DASHBOARD_TOKEN`) shows spend today and this month against the
  caps, cost per agent, calls by agent, model and status, pause/resume events, AI runs and AI strategies.
- `/api/costs.json` returns the same data as JSON.
- `aiq cost-report` writes a static HTML file.

## Retries and recovery
- Every model gets at most 2 retries; after that the gateway falls back to the next model of the tier. The SDK's
  own retries are disabled, so this is the only retry layer.
- A request is cached for 24 h by its hash, so a retried task does not pay twice.
- Every AI stage is persisted. A crashed task resumes from the last stored stage. For example, code that already
  passed the sandbox is not developed again (tested).

## Verification status
- ✅ Credential handling, redaction, secret scan, kill switch, the pause/resume state machine, per-agent
  accounting, dashboard: tested.
- ✅ Real run without a key: AI recorded `PAUSED_NO_CREDENTIAL`, deterministic research unaffected
  (`docs/evidence/ai_engine/`).
- ⏳ Real Claude API calls: `aiq llm-check`, `tests/real/test_real_claude.py` (opt-in) and `aiq ai-run` need a
  runtime that holds the owner's key. Results go to `docs/evidence/AI_RESEARCH_EVIDENCE.md`.
