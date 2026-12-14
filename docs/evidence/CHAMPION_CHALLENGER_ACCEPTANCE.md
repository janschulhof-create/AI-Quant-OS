# Champion–Challenger — acceptance evidence

Owner instruction 2026-12-14 07:57 UTC, item 9.3; specification §26: "newly validated strategies compete against
existing production strategies through independent forward testing. New strategies may be automatically deployed
only when all predefined statistical, operational and risk requirements are satisfied, using staged capital
allocation." Branch `claude/champion-challenger`. All results below are from software tests on **SYNTHETIC** data
(labelled in the tests); no real contest has run yet, and no strategy is currently in paper trading.

## Before this change

The research loop replaced a symbol's paper champion when a challenger had a higher historical OOS Sharpe (plus
margin) and passed the one-time holdout confirmation. Historical evidence alone decided; there was no forward
comparison.

## Design (`src/aiq/portfolio/champion_challenger.py`, `config/champion_challenger.yaml` v1)

- A slot is a symbol. Its champion is the paper strategy of record (`research_champions`).
- A challenger that passes every research gate, the deterministic promotion gate and the one-time holdout
  confirmation enters PAPER_TRADING **next to** the champion. The champion is not replaced. A contest is opened
  with a frozen protocol and both frozen configurations (spec, params, config hash, OOS Sharpe).
- Contest preconditions are checked **before** the holdout access: protocol readable, no open contest on the slot
  (also while the slot is briefly empty), champion in PAPER_TRADING, champion configuration taken from its frozen
  paper enrolment. If the contest still cannot be opened after the transition, the challenger is RETIRED; it never
  paper-trades outside a contest.
- Window: from the first whole UTC day after the later contestant's next bar open, for `contest_days` (90). Bars
  before the start are only causal indicator warm-up; returns are booked from the start. Bars are loaded for the
  whole window plus 1000 warm-up bars, so 1h contestants are not cut off by the paper engine's lookback.
- Decided **once**, at the scheduled end. Before it: `NOT_DUE`, no statistic is computed (no peeking, no early
  success, no extension).
- Test: paired daily return differences (challenger − champion, compounded per UTC day, inner-joined), one-sided
  mean > 0 with a Newey–West (Bartlett) HAC standard error and a Student-t p-value at the frozen alpha (0.05).
- Sample minima: ≥ 60 overlapping days and ≥ 30 effective observations; otherwise `INSUFFICIENT_EVIDENCE`.
- Risk: the challenger's forward max drawdown may not be worse than `min(champion drawdown, −10 %) × 1.0`.
- The challenger's own prospective validation must not be FAIL / TERMINATED_SAFETY / INVALIDATED_MODIFIED.
- Operational: a decision is only taken while the paper kill switch is NORMAL (`OPERATIONAL_HOLD`); incomplete
  data waits (`DATA_INCOMPLETE`); both only within a 14-day grace period, then `INSUFFICIENT_EVIDENCE`.
- Evaluation errors are ledgered as `ERROR` attempts; still failing after the grace period →
  `INSUFFICIENT_EVIDENCE`. A frozen configuration that no longer reproduces its hash (code or configuration
  change) → `INVALIDATED_MODIFIED`. No contest can block its slot forever.

| Verdict | Effect (paper roles only) |
|---|---|
| CHALLENGER_WINS | champion RETIRED (Auditor), challenger becomes the slot's champion |
| CHAMPION_RETAINED, INSUFFICIENT_EVIDENCE, INVALIDATED_MODIFIED | challenger RETIRED, champion keeps the slot |
| ABORTED (a contestant left PAPER_TRADING early) | the one that left is RETIRED; one still in paper trading holds the slot **without a contest win**, as a first champion of an empty slot does |

- Verdicts are final once (partial unique index on `final`, slot lock). If a run stops between the verdict and the
  role change, the next run completes the role change (checked by the contest's champion event).
- Contests and decisions are append-only: ORM guards, PostgreSQL triggers (migration 0010) and REVOKE in
  `infrastructure/postgres/roles.sql`.
- Scheduled task `champion_challenger` (daily); read-only view `aiq contests [slot]`.
- The only lifecycle target used is RETIRED, by the Auditor. No path to a live state, capital, limits or
  permissions. Thresholds, risk limits, API caps, holdout, `live_venue_available: false` and live capital 0 are
  unchanged.

## Limitations (documented, not hidden)

1. **Staged capital allocation is not implemented.** During a contest the paper allocator gives the challenger an
   equal, pro-rata share of the symbol's paper cap (this also reduces the champion's paper allocation). A win only
   changes the paper slot. There is no capital ramp, and no automatic deployment to live, which stays impossible.
   The §26 row stays 🟡.
2. **The contest evidence is a theoretical re-run** of both frozen configurations on post-start bars with the
   research cost model (`evidence_kind = prospective_theoretical_post_freeze`), not the paper ledger's simulated
   fills. Paper fill quality is monitored separately by the paper auditor.
3. The archive feed adds at most 62 daily archives on top of the processed dataset; a 90-day contest needs the
   scheduled `data_refresh` to have rebuilt the dataset during the contest. Otherwise it ends as data-incomplete and
   then INSUFFICIENT_EVIDENCE (no win).
4. Each contest is tested at alpha 0.05; there is no alpha spending across sequential contests on one slot.
5. On SQLite the append-only guard is ORM-level only (bulk statements bypass it); PostgreSQL triggers and REVOKE
   are the production guard.

## Independent adversarial review

A quant-critic review of the first implementation found 0 critical, 4 high, 6 medium and 7 low findings. Fixed:

| Finding | Fix | Test |
|---|---|---|
| H1 contest stuck open forever on a hash change / persistent feed error | `INVALIDATED_MODIFIED`; ledgered `ERROR` attempts; `INSUFFICIENT_EVIDENCE` after grace | `test_modified_configuration_voids_the_contest`, `test_persistent_evaluation_errors_end_as_insufficient_after_grace` |
| H2 final verdict without role change after a crash | re-apply on the next run | `test_a_verdict_interrupted_before_the_role_change_is_completed_later` |
| H3 1h contests always cut off by the paper lookback | contest loads window + warm-up itself | `test_contest_loads_the_whole_window_plus_warm_up` |
| H4 staged capital / operational checks | kill-switch hold added; staged capital documented as a limitation | `test_no_decision_while_the_kill_switch_is_not_normal` |
| M5 ABORTED wording misleading | explicit "no contest win" rule, documented | `test_suspended_champion_leaves_the_challenger_as_uncontested_champion` |
| M6 orphan suspended contestants, slot overwrite race | suspended contestant RETIRED; open contest checked with an empty slot; only a contestant's slot is overwritten | `test_early_exit_of_a_contestant_aborts_without_a_win` |
| M7 challenger in paper without a contest | preconditions before the holdout; RETIRED if `open()` fails | `test_loop_checks_contest_preconditions_before_the_holdout`, `test_challenger_is_retired_if_its_contest_cannot_be_opened` |
| M8 stale champion Sharpe | the holder's own OOS Sharpe is stored | `test_suspended_champion_leaves_the_challenger_as_uncontested_champion` |
| M9 champion config not the one trading | frozen paper enrolment is the source; champion must be in PAPER_TRADING | `test_loop_checks_contest_preconditions_before_the_holdout` |
| M10 theoretical evidence | labelled; limitation 2 | — |
| L11 normal approximation | Student-t | all contest tests |
| L15 `assert` live guard | removed; no live transition exists in this code | — |

Not changed: L12 (first day flat, partial days compounded; negligible), L13 (limitation 4), L14 (limitation 5),
L16/L17 (read-only CLI builds the runtime; shared instance updated per tick; harmless).
