# Research Memory

_2026-12-12, PR #3. Code: `src/aiq/research/memory.py`. Table: `research_memory`, unique on (kind, key)._

## What it stores
| Kind | Key | Written by | Used for |
|---|---|---|---|
| hypothesis | candidate fingerprint / registry id | curate (all candidates), AI engine | status OPEN / SUPPORTED / REFUTED / CLOSED; never repeat a refuted one |
| failure | gate name, `code:<ai id>` | curate, AI developer | dominant failure causes with rates by timeframe |
| weakness | `entry:<x>`, `ai_family:<f>` | curate | family scores; CLOSED (exhausted) when at least 6 tested, mean gate pass < 0.35 and best < 0.6 |
| regime | family | curate (from `metrics.regime`) | Sharpe by causal regime (bull/bear vs 200-bar SMA; high/low realised vol), development data only |
| observation | strategy id, `critic:<id>:<i>` | curate (pass ≥ 80 %), Critic | near misses and lessons, each labelled "not evidence of edge" |
| opportunity | `untested:<component>`, `critic_idea:…` | curate, Critic | unexplored grammar components and follow-up ideas |
| direction | hash of the title | AI orchestrator | research directions chosen, with queries and run |
| source | URL | literature search | provenance: provider, query, URL, retrieved_at, published_at |

Each row has `evidence` (JSON, merged on update), `provenance` (deduplicated list), `priority`, `times_seen` and
timestamps.

## How it drives research
- **Before each AI run**, `refresh_memory()` rebuilds the derived entries from the registry and ledger. The
  rebuild is idempotent. `context()` then gives the Research Orchestrator, Alpha Discovery and Quant Research
  agents a compact summary: failures, weaknesses, regimes, observations, opportunities and the number of tested
  hypotheses.
- **The agents are told** not to propose anything REFUTED or CLOSED without stating new evidence. They may also
  return no direction at all, which is the IDLE outcome.
- **After each AI evaluation**, the following is written to memory:
  - the hypothesis status;
  - its provenance, i.e. the sources the hypothesis cited;
  - the regime breakdown;
  - the Critic's lessons and follow-up ideas.

## Provenance and honesty
- Source rows exist only for items that a connector actually returned. The call record for each one is in
  `source_calls`.
- `source_citation` in a hypothesis must be a URL from the material. The engine links only sources whose URL
  appears in the citation.
- Memory content is system-generated or schema-validated. Raw external text stays wrapped as untrusted data.

## Verification
- 🧪 `tests/integration/test_ai_engine.py` checks that sources carry provenance, that hypotheses link to sources,
  and that the Critic's lessons are stored.
- ✅ The curation functions run in the simulated end-to-end test over the deterministic tables.
- ⏳ Memory contents from a real AI run will be listed in `docs/evidence/AI_RESEARCH_EVIDENCE.md`.
