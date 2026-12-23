# AI Research Engine

_Version 1, 2026-12-12 (PR #3). Status legend: ✅ implemented and verified by execution · 🧪 verified only with a
SIMULATED LLM provider · ⏳ implemented, real-API verification pending · 📋 planned._

## Hybrid design
Two engines run side by side under the same orchestrator. They share one registry, one ledger, one validation
pipeline (`evaluate_strategy` + `judge_and_record`), one lifecycle and one research memory.

| | Deterministic engine (`research/loop.py`) | AI engine (`research/ai_engine.py`) |
|---|---|---|
| Search space | closed grammar, 2,448 structures | open: new features, entry/exit logic, sizing, families (sandboxed code) |
| Ideas from | failure analysis + component weights | research memory + live literature + LLM agents |
| Cost | compute only | Claude API (capped at 2 USD/day, 30 USD/month) |
| When the API is down | unaffected | run recorded as `PAUSED_*`, resumes automatically |
| Schedule | `research_cycle` watchdog every hour, cycles chain | `ai_research_cycle` every 3 h, at most 6 runs/day |

## Pipeline (each stage persisted before the next one starts)
1. **Availability** (`LLMGateway.availability`) checks four things: master switch, kill switch, credential,
   remaining budget, and API health. API health is tested with a free Models API probe after a cool-down. If any
   check fails, the run is stored as `PAUSED` with the reason. ✅ (no-key path run for real) 🧪 (the other paths)
2. **Research Orchestrator agent** reads the research memory and the failure analysis. It returns up to 3
   directions, each with search queries. It may also return none, with an `idle_reason`: no meaningless
   experiments are run. 🧪⏳
3. **Literature**: `MultiSourceSearch` queries OpenAlex, Crossref, arXiv, Semantic Scholar and GitHub. The
   provider order is rotated, and a failing provider goes on cool-down while the others are used. Each source is
   stored with its provenance (provider, query, URL, retrieval time) in `research_material` and in the memory.
   ✅ real calls (see CONNECTOR_STATUS.md)
4. **Alpha Discovery agent** works from untrusted, wrapped material. It returns hypotheses, which then:
   - pass a deterministic scope check (long-only, no leverage, OHLCV, BTC/ETH, 1h/4h/1d);
   - are registered through the audited tool gateway (`hypothesis.submit`);
   - when they are expressible in the grammar, are also queued for the deterministic engine. 🧪⏳
5. **Quant Research agent** turns each new hypothesis into a strategy design. The design either uses the grammar,
   needs new code, or rejects the hypothesis with a reason. 🧪⏳
6. **Strategy Development agent** writes code for the design, which then goes through these checks:
   - a static contract check;
   - an isolated sandbox;
   - a degenerate-signal check;
   - a look-ahead check.
   A failed check sends its error back to the agent, for at most 3 attempts in total. ✅ sandbox (real) 🧪 loop
7. **Optimization agent** sees development-split results only. It may refine the parameter grid (at most 16
   combinations). Every probe trial is written to the ledger as a `grid_dev` trial, so it counts in the DSR. 🧪⏳
8. **Shared validation**:
   - the same plateau grid, anchored walk-forward, one OOS evaluation, cost stress and benchmarks as the
     deterministic engine;
   - behavioural de-duplication against everything evaluated before;
   - a DSR with the validation-reuse context. ✅ (pipeline code shared) 🧪 (AI strategies)
9. **Independent Critic agent** can only add a veto, which moves the strategy from VALIDATED to REJECTED. It can
   never upgrade a verdict. Its lessons and follow-up ideas go into the memory. 🧪⏳

## Dynamic discovery beyond the grammar
- AI strategies are arbitrary causal functions of OHLCV, constrained only by the sandbox contract. Their memory
  family keys are `ai_family:<family>`.
- Code that passes validation is stored in `ai_strategies` (code, hash, attempts, isolation level, optimisation,
  critic review, sources). A component whose source strategy completed the full pipeline is proposed as a grammar
  extension and **adopted automatically into the isolated experimental research registry** when every deterministic
  check passes (owner instruction 2026-12-13, `src/aiq/research/adoption.py`): unchanged code hash, current sandbox
  contract, look-ahead and isolation evidence, Critic review ledgered and no veto, pass fraction >=
  `grammar_extension_min_pass`, verified ledger, untouched holdout, at most `research_adoption.max_per_day` per day.
  Adoption only lets research reuse the component (generalisation runs, each a new ledgered trial with full
  validation); it changes no lifecycle state and grants no paper, live, risk or deployment permission. Every decision
  is in the hash-chained `research_adoptions` log (`aiq grammar registry`); a component that fails any check stays
  with the owner (`aiq grammar adopt|reject`), and the owner can `aiq grammar retire` an adopted one. ✅
- Grammar-expressible hypotheses flow into the deterministic engine through `queue_candidate`. ✅ (PR #2 path)

## Exhaustion handling
- The deterministic engine closes a cycle as `GRAMMAR_EXHAUSTED` or `BUDGET_EXHAUSTED` and keeps the loop
  scheduled (PR #2).
- The research memory marks families CLOSED once they are exhausted (at least 6 tested, mean gate pass below 0.35,
  best below 0.6). Hypotheses that have been tested are marked REFUTED.
- The orchestrator agent is told not to repeat these without new evidence.
- An AI run with no justified direction ends as `IDLE` with the reason.

## Budgets (`config/research_loop.yaml` → `ai_engine`, `config/agents/llm.yaml`)
- Runs: 6 per day.
- Literature: 4 queries per run, 8 material items per run.
- Hypotheses: 2 per run.
- Sandboxed strategies: 4 per day.
- Code attempts: 3.
- Sandbox: 600 CPU seconds, 3 GB per worker; no files, network or processes (kernel filter, `aiq sandbox-check`).
- LLM: 2 USD per day and 30 USD per month, plus per-agent daily token budgets.

## Safety invariants
- The holdout split is never passed to the sandbox, which receives data only up to the end of validation. No AI
  task opens the holdout.
- Validation thresholds and risk limits are unchanged. A test compares them with `origin/main`.
- Live trading stays disabled. Agents hold no trading or credential tools.
- External text is untrusted data. Only schema-validated, scope-checked output is acted on.

## Operating it
- `aiq ai-run` runs one AI research run now and prints the evidence.
- `aiq llm-check` performs a real API check with one tiny call.
- `aiq dashboard` shows costs and status.
- `aiq status` gives an overview.
- In Docker, the `orchestrator` service runs both engines.
