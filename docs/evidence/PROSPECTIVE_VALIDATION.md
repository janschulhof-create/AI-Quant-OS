# Evidence: mandatory preregistered prospective validation

Owner instructions 2026-12-14 (items 3 to 8). Protocol: `docs/PROSPECTIVE_VALIDATION_PROTOCOL.md`.
Branch `claude/prospective-validation` (stacked on PR #17, `claude/contamination-lineage`).

**What this evidence is:** executed regression tests of the protocol's mechanics. Every test uses SYNTHETIC
price data and a stepped clock (labelled *engineering simulation* in the test module). They show what the
software allows and refuses. They are **not** prospective performance of any strategy, and no strategy has a
genuine prospective result yet: no strategy is in `PAPER_TRADING` with real post-freeze data (real result:
NO TRADE).

## Acceptance tests required by the owner (item 8)

All in `tests/unit/test_prospective_validation.py` unless noted.

| Requirement | Test(s) | Result |
|---|---|---|
| A profitable strategy cannot pass before its scheduled evaluation | `test_a_profitable_strategy_cannot_pass_before_its_scheduled_evaluation` (strong synthetic edge: no decision before day 90, first look blocked by the autocorrelation-adjusted sample, PASS only at the scheduled 180-day look) | pass |
| Elapsed time alone is insufficient | `test_elapsed_time_alone_is_insufficient` (365 days, NO TRADE strategy → `INSUFFICIENT_EVIDENCE`) | pass |
| Insufficient observations prevent approval | `test_insufficient_observations_prevent_approval_even_with_a_strong_edge`, `test_unknown_validation_drawdown_blocks_a_pass` | pass |
| Parameter change invalidates the protocol | `test_parameter_change_invalidates_and_restarts_from_zero`, `test_running_configuration_differing_from_the_manifest_is_caught_at_evaluation` | pass |
| Model artifact change invalidates the protocol | `test_model_artifact_change_invalidates_the_protocol`; ML gate: `tests/unit/test_ml_baselines.py::test_production_activation_requires_a_signed_owner_token` (PASS of another artifact refused) | pass |
| Contaminated historical evidence is not independent | `tests/unit/test_contamination_lineage.py` (PR #17), `test_holdout_label_follows_the_exposure_ledger_as_well_as_the_origin` | pass |
| Contemporary prospective research stays functional | `test_prospective_lane_uses_contemporary_research_but_never_claims_holdout_independence` (PR #17) | pass |
| Early risk suspension cannot produce a PASS | `test_early_risk_suspension_can_never_produce_a_pass`, `test_a_safety_termination_dominates_a_pass_and_a_late_pass_cannot_override_it`, `test_drawdown_breach_is_a_binding_failure_at_any_look` | pass |
| Concurrent evaluations preserve integrity | `test_concurrent_evaluators_preserve_a_single_decision_per_look` | pass |
| Restart recovery preserves the frozen state | `test_restart_recovery_preserves_the_frozen_state` | pass |
| NO TRADE does not stop research | `test_elapsed_time_alone_is_insufficient` (NO TRADE gives a verdict, nothing blocks); research loop independence: `tests/integration/test_paper_hardening.py::test_research_code_never_reads_paper_or_forward_results`; research cycles run while no strategy is in paper (`tests/integration/test_ai_engine.py`) | pass |

Further protocol tests: no optional stopping (`test_each_look_uses_exactly_its_window_so_evaluation_time_cannot_be_chosen`),
every attempt recorded (`test_no_decision_before_a_pre_registered_window_closes_but_the_attempt_is_recorded`),
retrospective ingestion (`test_retrospective_ingestion_is_not_prospective_evidence`), revised data
(`test_bars_revised_after_first_observation_block_a_pass`), missing data and grace period
(`test_missing_bars_never_decide_and_do_not_consume_the_look`, `test_incomplete_data_cannot_postpone_a_look_beyond_the_grace_period`),
error spending (`test_alpha_is_shared_by_every_registration_opened`, `test_error_spending_parameters_cannot_change_within_the_family`),
terminal verdicts (`test_a_terminal_failure_is_never_replaced_by_editing_the_configuration`), version binding
(`test_the_lifecycle_gate_is_bound_to_the_promoted_registry_version`, `test_a_pass_is_stale_after_the_risk_policy_or_evaluation_configuration_changes`),
simulated clocks (`test_records_from_a_simulated_clock_are_never_production_evidence`, `test_an_advancing_clock_keeps_a_long_real_run_genuine`),
manifest content, protocol minimum, append-only records, lifecycle gate, validation drawdown key.

## Independent adversarial reviews

Two reviews by the `quant-critic` development subagent; every confirmed finding was fixed and covered by a test.

| # | Finding (severity) | Fix |
|---|---|---|
| 1.C1 | A FAIL could be overwritten by INVALIDATED and restarted until lucky (Critical) | first final verdict is terminal; open registrations only are invalidated; new versions are charged separately |
| 1.H1 | Bonferroni over registrations counted at evaluation time diverges (High) | alpha fixed at registration from convergent zeta weights (sum = 1), family-wide parameters enforced |
| 1.H2 | A late PASS could override a safety termination; PASS survived suspension (High) | per-registration lock on every decision; TERMINATED dominates a PASS |
| 1.H3 | Lifecycle gate not bound to the promoted version (High) | gate requires `version_id` and the PASS registration's `config_hash` |
| 1.M1 | Injectable clock enables backfill (Medium) | `clock_simulated` on every record; simulated clocks can't write into genuine registrations; never production evidence |
| 1.M2 | Observed data not frozen (Medium) | OHLCV digest per observation; revised bars block a PASS |
| 1.M3 | DATA_INCOMPLETE could postpone a look forever (Medium) | 14-day grace, then the look is decided without a PASS |
| 1.M4 | Drawdown check skipped without validation drawdown (Medium) | fail closed: no PASS |
| 1.M5 | Forged PASS by a DB principal (Medium) | foreign keys added; residual risk documented (protocol §8) |
| 2.H1 | Enrolment read `oos_max_drawdown`, research stores `oos_max_dd` (pre-existing): drawdown checks never ran (High) | `validation_drawdown()` reads the research key; integration test asserts the frozen value |
| 2.H2 | A PASS stayed valid after engine/cost/risk/sizing/protocol changes (High) | gate rebuilds the manifest from current code/config and requires the same digest; auditor re-registers a stale PASS |
| 2.M3 | Long real runs could be flagged simulated (Medium) | `advancing_clock` in auditor and enrolment |
| 2.M4 | Simulated clock could write terminal verdicts into genuine registrations (Medium) | refused (`ProspectiveError`) |
| 2.M5 | Invalidation in `register` not under the per-registration lock (Medium) | lock order global → per registration |
| 2.L6–L8 | Spending parameters could change; batch observation lost on conflict; attempt rows outside the lock (Low) | enforced; per-bar insert-if-absent; locked |
| 2.L9–L10 | PSR approximation at tiny alpha; doc overclaims (Low) | documented in the protocol |

Accepted limits (documented): PSR and the effective sample size are approximations; simulated execution
(idealised next-open fills); INSERT-capable DB principals; ML strategies are not yet registered by any production
path, so the ML gate always refuses.

## Safety invariants (unchanged)

`config/validation.yaml` and `config/risk/` unchanged; API caps 2 USD/day and 30 USD/month; Full Autonomy Mode
disabled; `live_venue_available: false`; live capital 0; holdout sealed. The prospective gate only adds
conditions to the production path; it removes none.

## Test runs

See `docs/TEST_REPORT.md` (latest run) for the full suite on PostgreSQL 16 with the real data archive.

## Merge record
- PR #18 tested head `6afd95d` (required checks green: lint, tests, security, docker, frontend), squash-merged with
  the owner's approval on 2026-12-14 as `ddaf641`.
