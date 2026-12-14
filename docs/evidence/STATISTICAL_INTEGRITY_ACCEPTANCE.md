# Statistical integrity acceptance — data contamination and research provenance (policy v1)

Owner instruction 2026-12-14 07:13 UTC, item 2 (and item 4 of 06:31 UTC). Policy: `docs/DATA_CONTAMINATION_POLICY.md`,
`config/information_policy.yaml` v1.

Status labels: **implemented** (code exists), **tested** (executed automated test), **real** (checked against the
local real-run database), **unresolved** (stated limitation).

## 1. What was implemented

| Requirement | Status | Where |
|---|---|---|
| Versioned policy, strict defaults if the file is missing | implemented, tested | `information_policy.py`, `test_missing_policy_file_falls_back_to_strict_defaults` |
| Six information classes; holdout boundary from the research splits (not duplicated) | implemented, tested | `InformationPolicy.information_class`, `test_holdout_boundary_comes_from_the_research_splits` |
| Literature published on/after the holdout start, undated, or from GitHub never reaches memory or prompts | implemented, tested | `screen_literature`; AI engine step 3 + re-screen at step 4; loop literature scan; `test_literature_after_the_sealed_holdout_start_never_reaches_historical_research`, `test_research_loop_literature_scan_stores_but_never_forwards_post_holdout_material` |
| Market Intelligence usable only for operational monitoring / prospective research | implemented, tested | `items_available_at(..., purpose=...)`, `test_market_intelligence_cannot_serve_historical_research` |
| Exposure ledger over channels (LLM knowledge, memory, publications, prompts, cached outputs, candidates) | implemented, tested | `provenance.py`, table `information_exposures` (migration 0007, append-only ORM guard + PG trigger), `test_exposure_ledger_is_append_only_and_never_calls_a_holdout_definitive`, AI engine e2e asserts exposures |
| LLM-assisted lineage = direct model-knowledge exposure | implemented, tested | `lineage`, `direct_llm_exposure`, `test_llm_assisted_lineage_is_direct_model_knowledge_exposure` |
| Holdout result never presented as definitive independent evidence | implemented, tested | loop `_champion_challenger` labels `holdout_evidence = supplementary_robustness_only:*` (origin OR ledger decides direct exposure); transition note requires prospective validation; `test_champion_challenger_uses_holdout_once_and_ledgers_it`, `test_holdout_label_follows_the_exposure_ledger_as_well_as_the_origin` |
| Queued/retried discovery tasks re-screened before the LLM | implemented, tested | `agents/runtime.py` `alpha_discovery`, `test_queued_discovery_tasks_are_rescreened_before_the_llm` |
| Pre-policy LLM-written memory (critic lessons, ideas) kept but never prompted | implemented, tested | `ResearchMemory.context(llm_text_not_before=effective_from)`, `test_pre_policy_llm_memory_never_reaches_prompts` |
| Pre-policy runs: hypotheses from unscreened literature not developed | implemented | AI engine step 5 requires the run's `information_horizon` marker |
| Invalid dates fail closed; provider names normalised; arXiv dated by latest revision | implemented, tested | `test_invalid_publication_dates_fail_closed`, `test_repository_providers_are_recognised_in_any_spelling`, `test_arxiv_items_are_dated_by_their_latest_revision` |
| Prospective window = first bar opening strictly after the freeze | implemented, tested | `prospective_start`, `test_prospective_window_starts_at_the_first_bar_opening_after_the_freeze` |
| Holdout preserved and not redefined | real | `holdout_access_ledger`: 0 accesses (local real DB); splits unchanged in `config/research.yaml` |

## 2. Past exposure found (real, local acceptance DB of 2026-12-12)

Query on `research_material`: 53 items `SENT_TO_LLM`, **21 published ≥ 2025-01-01** (OpenAlex 13, GitHub 8), 32
earlier, 0 undated. Candidates by origin: `llm` 16, `ai` 7, `generator` 6. None reached paper trading. Under policy
v1 those 21 items are no longer forwarded (re-screened at use time) and LLM-origin candidates are labelled
`direct_llm_exposure` at any holdout check, whether or not they have ledger rows.

## 3. Independent review (quant-critic subagent, read-only) and corrections

| Finding | Severity | Resolution |
|---|---|---|
| H1 queued `alpha_discovery` tasks (pre-policy or retried) reach the LLM unscreened | high | fixed: re-screen in the handler |
| H2 memory context carried pre-policy LLM text; ledger labelled it `validation` | high | fixed: `effective_from` cut-off for LLM-text kinds; note corrected |
| M1 in-flight pre-policy runs develop unscreened hypotheses | medium | fixed: step 5 skips runs without the screening marker. Existing DESIGNED/CODE_READY AI strategies keep `origin=ai` (direct exposure label) |
| M2 NaT admitted, other types crash, provider spelling | medium | fixed: fail closed; normalised |
| M3 arXiv summary is the latest version | medium | fixed: date = max(published, updated). OpenAlex/Crossref abstracts: residual, stated in §4 |
| M4 append-only only on migrated PostgreSQL | medium | accepted, same as all append-only tables: production runs migrations (0007 trigger); stated here |
| M5 doc claims without tests | medium | fixed: tests added, TEST_REPORT entry |
| M6 label could contradict the ledger | medium | fixed: origin OR ledger |
| L1 policy loaded from repo config in `queue_candidate`/`items_available_at`; non-atomic exposure record | low | accepted: the origin fallback covers a missing row |
| L2 MI purpose is self-declared | low | accepted: no research module imports intelligence; prospective freeze checks come with the prospective-validation milestone |
| L3 orchestrate/design/critique calls have no own exposure rows | low | accepted: their inputs are screened material and filtered memory; the run-level rows cover them |
| L4 validation-period literature admitted | low | by design: the owner's boundary is the sealed holdout; class recorded |
| L5 holdout still a gate for paper | low | by design (thresholds unchanged); paper only, prospective validation required |

## 4. Unresolved / not claimed

- LLM latent knowledge of 2025–2026 cannot be detected or removed; it is recorded, not measured.
- Publication-date screening cannot prove that earlier literature carries no information about later periods.
- Channels without an automated research path (news, connector responses) are controlled by having no path into
  historical research, not by per-item records.
- Because the platform was designed with LLM assistance in 2026, even deterministic candidates carry indirect
  exposure; hence every holdout result is supplementary only. Independent evidence must be prospective
  (next milestone: `PROSPECTIVE_VALIDATION.md`).

## 5. Invariants

Validation thresholds (`config/validation.yaml`), risk limits (`config/risk/`), API caps (2/30 USD), Full Autonomy
(disabled), `live_venue_available: false`, live capital 0: unchanged by this change (no edits to those files).

## 6. Test run

See `docs/TEST_REPORT.md` (entry "contamination policy v1").
