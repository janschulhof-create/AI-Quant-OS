# Contamination lineage audit (policy v1)

Owner instruction 2026-12-14 07:57 UTC, item 2. Code: `src/aiq/research/lineage.py` (`aiq provenance audit
[--record] [--details]`), `scripts/audit_lineage_export.py`. Tests: `tests/unit/test_contamination_lineage.py`.

## Method

Roots are literature items recorded as **sent to an LLM** (`research_material.status = SENT_TO_LLM`) and that the
historical-lane screen now excludes. Conservative: the engine recorded every retrieved item as sent, although only the
first `max_material_items` of a run (8; 20 at the time of the 2026-12-12 runs) were placed in a prompt. Recomputed
from the export with cap 8, 30 of the 48 roots were actually in a prompt; all 48 are treated as roots: published on/after 2025-01-01, undated, or a repository (content not bounded
by a date). From the roots the audit follows the platform's own records:

material → AI research run → hypotheses → grammar candidates queued by those hypotheses, AI strategies (designs,
generated code, generalisations) → grammar extensions (derived signal features) → adoption events → candidates →
registry strategies → experiment-ledger decisions (optimisation, validation, Critic). (A branch for deterministic
candidates whose spec names an affected extension exists, but the generator does not consume extensions today.)
Prospective-lane runs are skipped: their contemporary material is intended and labelled by the lane.

Where per-item lineage cannot be reconstructed, the audit is conservative: every LLM-proposed candidate, every
LLM-derived memory entry (direction, hypothesis, observation, opportunity) and every cached LLM output created before
the policy took effect (`effective_from` 2026-12-14T08:00Z) is `potentially_contaminated_unreconstructable`.
Every LLM-assisted artefact additionally carries the `llm_model_knowledge` exposure, which no audit can remove.

Nothing is deleted or modified. With `--record` the audit appends one `contamination_lineage` row per artefact to
the append-only exposure ledger (idempotent); from then on `holdout_evidence_status` returns
`supplementary_robustness_only:direct_llm_exposure` for these artefacts, so none of them can be presented as
independent historical validation evidence. New artefacts derived from them inherit the status
(`ExposureLedger.inherit`, used for AI candidates and generalisations).

## Results

### A. Runs of 2026-12-12 (committed export `docs/evidence/real_llm/db_export.json`; original database no longer exists)

`uv run python scripts/audit_lineage_export.py docs/evidence/real_llm/db_export.json`

| Artefact | Contaminated (reconstructed) | Potentially contaminated (conservative) |
|---|---|---|
| Literature sent to the LLM (distinct URLs) | 48: 25 publications dated ≥ 2025 (OpenAlex 22, Crossref 2, arXiv 1) + 23 GitHub repositories | – |
| AI research runs (8) | 7 (runs 2–8) | 1 (run 1, failed before literature) |
| Hypotheses | 14 | – |
| AI strategies (designs/code) | 8 | – |
| Grammar extensions | 1 (`ext:f1460b8349861ba6`, never adopted: PROPOSED) | – |
| Candidates | 26 (2 AI + 24 grammar candidates queued by affected hypotheses) | – |
| Research memory | exported as counts only: 161 entries (directions 15, hypotheses 21, observations 9, opportunities 30, sources 74, failures 8, weaknesses 4) | all pre-policy |
| LLM cache | not exported | all pre-policy |
| Holdout accesses | 0 | |

### B. Runs of 2026-12-13 (local acceptance database, recorded with `--record`: 233 ledger rows, then 14 more after the review fix that reconstructs queued candidates (upgrades are appended, nothing overwritten))

`AIQ_DATABASE_URL=… uv run aiq provenance audit --record`

| Artefact | Contaminated (reconstructed) | Potentially contaminated (conservative) |
|---|---|---|
| Literature sent to the LLM | 22: 13 OpenAlex publications dated ≥ 2025 + 9 GitHub repositories (8 dated ≥ 2025) | – |
| AI research runs (4) | 3 (runs 2–4) | 1 (run 1, idle) |
| Hypotheses | 7 | – |
| AI strategies incl. generalisations | 9 | – |
| Grammar extensions | 1 (`ext:c0c264252a5330b2`, **adopted** into the experimental research registry) | – |
| Adoption events | 1 | – |
| Candidates | 21 (7 AI + 14 grammar candidates queued by affected hypotheses) | 2 (LLM-proposed, no recorded link) |
| Registry strategies | 7 (all REJECTED or DISCOVERED) | – |
| Experiment-ledger decisions | 7 strategies | – |
| Research memory | 22 stored sources | 107 (opportunities 38, hypotheses 31, observations 29, directions 9) |
| LLM cache | – | 23 |
| Holdout accesses | 0 | |

The earlier disclosure ("21 publications", policy §6) counted only database B's items dated ≥ 2025. The total
across both datasets is 38 publications dated ≥ 2025 and 32 repositories.

## Independent review (quant-critic subagent) and corrections

| Finding | Severity | Resolution |
|---|---|---|
| H1 prospective-lane grammar hypotheses queued shared candidates without a lane label; they fed historical curation | high | fixed: queued candidates and hypotheses labelled `prospective`; historical curation, failure analysis and novelty checks exclude them; regression test with a grammar hypothesis |
| M1 `prospective_only` is a label; the holdout still gates paper for prospective-lane candidates | medium | accepted: the holdout stays a supplementary gate in both lanes (not weakened); eligibility for production is enforced by mandatory prospective validation (next PR) |
| M2 24 export candidates were reconstructable | medium | fixed: linked through `queued_candidates` |
| M3 "sent" overstated | medium | fixed in wording (conservative roots, actual prompt counts stated) |
| M4 shared duplicate checks across lanes | medium | partly fixed (novelty check); an identical hypothesis registered by the other lane is still not re-developed (conservative for multiple testing) |
| L1–L8 | low | L2, L3, L4 fixed; L1, L6 wording fixed; L5 (outcome memory of contaminated candidates) covered by the candidates' labels, not per memory row; L7 documented; L8 accepted (install still fails visibly) |

## Promotion policy check

No affected strategy is or was in PAPER_TRADING, LIVE_CANDIDATE, LIVE_APPROVED or ACTIVE in either dataset; the
holdout was accessed 0 times in both; no strategy of the platform has reached paper trading so far. The adopted
extension `ext:c0c264252a5330b2` is research-scope only (no lifecycle, paper or trading permission); its lineage
label now marks every strategy built from it as not independent historical evidence.

## What is protected going forward

- Historical lane: literature screened, queued tasks re-screened, pre-policy LLM memory not prompted, pre-policy
  hypotheses not developed (PR #16).
- Lineage records make every affected artefact and its descendants `direct_llm_exposure` for any holdout check.
- Prospective validation (next PR) is required for every strategy regardless of lineage.

## Limitations

- The 2026-12-12 database is gone; memory and cache of those runs are known only as counts and are classified
  conservatively. The audit cannot prove that unaffected-looking artefacts are clean (model knowledge).
- Deterministic generator candidates are linked only through extension ids in their specs; a candidate that was
  influenced by contaminated memory in a way not recorded in its spec cannot be detected.

## Merge record
- PR #17 tested head `1377fdb` (all required checks green: lint, tests, security, docker, frontend), squash-merged
  with the owner's approval on 2026-12-14 as `810207a`.
