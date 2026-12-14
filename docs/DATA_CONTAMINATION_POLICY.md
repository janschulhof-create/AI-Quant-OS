# Data contamination and research provenance policy

Policy version: **1** (`config/information_policy.yaml`, `version: 1`). Owner instruction of 2026-12-14
(items 2 and 4). Any change to this document or the YAML needs a new version; versions are recorded on every
exposure row, so old evidence stays interpretable under the policy it was produced with.

## 1. Why this policy exists

Statistical tests on historical data are only meaningful when the information used to build a strategy did not
already include the period used to test it. In this platform that assumption is weak in a specific way: the
research agents are large language models whose training data extend past the holdout start (2025-01-01), the
platform itself was designed with LLM assistance in 2026, and external research, news and connector responses
can describe the test periods. This policy states what we can control, what we record, and what we cannot know.

**Limits we state openly.**
- We cannot detect or remove what an LLM already knows about 2025–2026 markets. No prompt, filter or ledger
  makes a model "forget". Every LLM exposure is therefore recorded as `potentially_contaminated`.
- Screening by publication date reduces explicit leakage through literature; it cannot prove that a paper
  published before 2025 contains no information about later periods (it cannot), nor that a provider's date is
  accurate.
- Consequently the sealed holdout is **supplementary robustness evidence only**, never definitive independent
  evidence of out-of-sample performance. Only genuinely prospective observations (§5) count as independent
  evidence for production eligibility.

## 2. Information classes

| Class | Definition | Allowed use |
|---|---|---|
| `development` | Market data and information dated before the validation start (2018–2022) | Research, optimisation, training |
| `validation` | 2023–2024; **previously inspected** (validation reuse is counted, see `STATISTICAL_INTEGRITY_AUDIT.md`) | Selection gates, with DSR adjusted for reuse |
| `holdout_sealed` | 2025-01-01 → the data end; accessed only via `ResearchSplits` with a ledger entry by the Critic or owner | One-time robustness check, supplementary only |
| `potentially_contaminated` | Information whose time horizon is unknown or covers the holdout: LLM model knowledge, undated literature, repositories | Recorded; never treated as clean historical evidence |
| `operational_monitoring` | Current information (Market Intelligence, news, connector health) | Risk warnings, regime context, reports. Never historical research input |
| `prospective` | Observations that arrived strictly after a strategy version and its evaluation protocol were frozen | The only independent evidence for production eligibility |

Boundaries come from `config/research.yaml` (splits) and are not duplicated. `InformationPolicy.information_class`
maps a timestamp to its class; a missing timestamp is `potentially_contaminated`.

We do **not** redefine or replace a contaminated dataset with another previously observed dataset. The holdout
stays what it is (2025-01-01 →), stays sealed, and is labelled with its limitation instead.

## 3. Exposure channels and controls

| Channel | Control | Recorded as |
|---|---|---|
| LLM model knowledge | Not controllable. Every AI run and every LLM-origin candidate records it | `llm_model_knowledge` / `potentially_contaminated` |
| Agent memory | The prompt context (`ResearchMemory.context`) carries failures, weaknesses, regimes, observations and opportunities from development/validation evaluation, never raw sources; stored sources are screened before they enter memory; research code never reads paper, forward or holdout results (`test_research_code_never_reads_paper_or_forward_results`). LLM-written entries (observations, opportunities) created before `effective_from` may derive from unscreened literature (§6) and are left out of prompts | `agent_memory` with a context digest |
| External research publications | `screen_literature`: only items published before the holdout start; an unknown date counts as after it; GitHub excluded (dates do not bound content). Invalid dates fail closed; arXiv items are dated by their latest revision (the abstract served is the latest). Excluded items are stored with status `EXCLUDED_HORIZON` and never forwarded; queued discovery tasks are re-screened when they run | `research_publications`, class of the latest admitted date |
| Market Intelligence reports | `items_available_at(..., purpose=...)` refuses any purpose other than `operational_monitoring` or `prospective_research` | Refusal raises `InformationPolicyError` |
| News articles | Collected only by Market Intelligence; same purpose rule | as above |
| Connector responses | Treated as current information; no connector feeds historical research | (no research path) |
| Derived features | Computed from the split they are evaluated on; sandbox receives data only up to the validation end | (code invariant, `sandbox.py`) |
| Cached summaries / LLM outputs | Cache keys hash the full screened prompt, so a cached answer cannot carry unscreened material | `cached_llm_outputs` |
| Research conversations | Agent conversations are built from screened material plus memory; both are recorded | `strategy_generation_prompts` |
| Strategy-generation prompts | Prompt context digest and the list of material sources are recorded per run | `strategy_generation_prompts` |

Exposures go to the append-only table `information_exposures` (migration 0007; ORM guard + PostgreSQL trigger,
no UPDATE/DELETE). Each row: artefact (AI run, candidate), channel, class, information horizon, policy version,
detail.

## 4. Lineage and holdout labelling

- Candidate origins `llm` and `ai` are `llm_assisted` (direct model-knowledge exposure). Deterministic grid and
  generator candidates are `historical`, but the platform design itself is indirectly LLM-exposed.
- Every holdout confirmation records `lineage`, `direct_llm_exposure` and `holdout_evidence`
  (`supplementary_robustness_only:direct_llm_exposure` or `supplementary_robustness_only:indirect_design_exposure`).
- A passed holdout check moves a strategy to paper only, with a note that prospective validation is required.
  Thresholds are unchanged; this policy only adds labels and restrictions.

## 5. Prospective observations

A prospective window starts at the first bar that **opens strictly after** the freeze time
(`InformationPolicy.prospective_start`). Bars that were already observable when the strategy was frozen are never
prospective. Backfilled data are never presented as prospective evidence. The freeze manifest and the
pre-registered evaluation protocol are specified in `docs/evidence/PROSPECTIVE_VALIDATION.md` (next milestone).

## 6. Past exposure disclosed (corrected by the lineage audit)

Before this policy, literature was sent to the LLM without date screening. The first disclosure (PR #16) counted
only the local acceptance database of the 2026-12-13 runs (21 items dated on or after 2025-01-01). The lineage audit
(`docs/evidence/CONTAMINATION_LINEAGE_AUDIT.md`) also covered the committed export of the 2026-12-12 runs:

| Runs | Publications dated ≥ 2025 recorded as sent | Repositories recorded as sent |
|---|---|---|
| 2026-12-12 (export) | 25 (OpenAlex 22, Crossref 2, arXiv 1) | 23 |
| 2026-12-13 (local database) | 13 (OpenAlex) | 9 (8 dated ≥ 2025) |

Every downstream artefact (runs, hypotheses, AI strategies and code, grammar extensions incl. one adopted into the
experimental research registry, candidates, registry strategies, experiment decisions, memory, LLM cache) is
recorded as contaminated or, where lineage cannot be reconstructed, conservatively as potentially contaminated. None
reached paper trading; the holdout was accessed 0 times. Nothing was deleted: memory written by those runs stays in
the table but is no longer put into prompts, hypotheses of pre-policy runs are not developed, and the affected
artefacts carry `direct_llm_exposure` at any holdout check.

## 6a. Research lanes

| | Historical lane | Prospective lane |
|---|---|---|
| Literature | published before the holdout start, dated, no repositories | contemporary: new papers, current repositories, any date |
| Market Intelligence | never | allowed by policy (`prospective_research` purpose); not yet wired into the AI engine |
| Memory namespace | `historical` (legacy rows) | `prospective` (own keys; never shown to the historical lane) |
| Material status | `SENT_TO_LLM` | `PROSPECTIVE_LANE` (not contamination: intended use) |
| Holdout result label | `supplementary_robustness_only:*` | `not_independent:prospective_lane` |
| Validation eligibility | historical gates, then mandatory prospective validation | prospective validation only |

AI research runs alternate over `ai_engine.lane_schedule` (`config/research_loop.yaml`); the lane is stored with each
run, so later config changes never re-label a run. The schedule does not change the number of runs or the API budget.
Prospective-lane artefacts (hypotheses, queued grammar candidates, AI candidates) are labelled in the exposure ledger
and excluded from the historical lane's memory curation, failure analysis and novelty checks.

## 7. Enforcement points

- `src/aiq/research/information_policy.py` — classes, screening, lineage, purpose check, prospective start.
- `src/aiq/research/provenance.py` — exposure ledger, holdout evidence status, lineage inheritance.
- `src/aiq/research/lineage.py` — contamination lineage audit (`aiq provenance audit`).
- `src/aiq/research/ai_engine.py`, `loop.py` — screening before memory and prompts; exposure records; labels.
- `src/aiq/intelligence/collector.py` — purpose-gated point-in-time accessor.
- Tests: `tests/unit/test_information_policy.py`, `tests/integration/test_ai_engine.py`,
  `tests/unit/test_market_intelligence.py`.
