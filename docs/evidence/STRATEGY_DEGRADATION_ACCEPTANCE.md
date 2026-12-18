# Strategy degradation detection and automatic replacement: acceptance evidence

Date: 2026-12-18. Branch `claude/project-thread-shffes` (from main `93d9ec2`). Spec §6.13 (Performance Auditor:
suspend on deterioration), §26 (automatic suspension / replacement, paper roles only), implementation plan item 9.
All results below come from SYNTHETIC data or SIMULATED returns: software and statistical engineering evidence,
not trading results. No real strategy is in paper trading yet (all real research runs: NO TRADE), so no real
degradation check has run.

## What was built
| Part | Where | Behaviour |
|---|---|---|
| Detector | `src/aiq/monitoring/degradation.py`, `config/degradation.yaml` v1 | One-sided Page CUSUM on causally standardised daily forward returns of the frozen paper configuration. In control: validated OOS Sharpe x 0.5 haircut; out of control: Sharpe 0 (edge gone). Threshold h from the Siegmund run-length approximation for a 3650-day false-alarm target. 30-day burn-in, z clipped at ±4. OK / WATCH / DEGRADED / INSUFFICIENT_DATA / NO_REFERENCE / ERROR |
| Frozen reference | tables `degradation_references`, `degradation_checks` (migration 0011, append-only, PG triggers) | Protocol, mu0, mu1, k, h frozen per (strategy, config hash) at the first audit; later config edits apply to new references only; every check recorded |
| Auditor wiring | `src/aiq/monitoring/paper_auditor.py` | Daily `paper_audit`: DEGRADED -> SUSPENDED (actor performance_auditor), prospective validation terminated (TERMINATED_SAFETY), champion slot vacated; WATCH / ERROR announced once per episode as a warning exec event (Telegram via the existing notifier) |
| Replacement | `src/aiq/portfolio/replacement.py`, scheduled `strategy_replacement` (daily), `aiq degradation [status|replace]` | Retires auditor paper suspensions not reversed within 30 days; gives a vacated slot back to an owner-reinstated strategy; otherwise offers the best VALIDATED, APPROVED_FOR_PAPER candidate with an unspent holdout check through the unchanged promotion path (gate, one-time ledgered holdout confirmation, re-check); at most 2 per slot and run; no candidate -> slot empty, NO TRADE |
| Slot safety | `research/loop.py`, `portfolio/champion_challenger.py` | An empty slot is claimed under its lock before the PAPER_TRADING transition; a contest never hands the slot to a winner that is no longer in PAPER_TRADING |

Unchanged: validation thresholds, risk limits, API caps, Full Autonomy (disabled), live trading (impossible), live
capital 0. No code path here reaches LIVE_CANDIDATE / LIVE_APPROVED / ACTIVE.

## Operating characteristics (honest limits)
`uv run python scripts/degradation_power.py --runs 300 --seed 0` runs the production functions on simulated returns
(`docs/evidence/degradation/power_simulation_seed0.json`). Probability of an alarm within 1 and 2 years:

| Validated Sharpe | Returns | Edge intact: false alarm 1y / 2y | Edge lost: detection 1y / 2y |
|---|---|---|---|
| 1.0 | Gaussian | 3 % / 10 % | 4 % / 23 % |
| 1.0 | Student-t(3) | 0 % / 7 % | 2 % / 15 % |
| 1.0 | AR(1) 0.2 | 6 % / 22 % | 9 % / 33 % |
| 2.0 | Gaussian | 3 % / 11 % | 19 % / 54 % |
| 2.0 | Student-t(3) | 2 % / 9 % | 13 % / 46 % |
| 2.0 | AR(1) 0.2 | 9 % / 21 % | 30 % / 67 % |

Reading: this is a slow backstop for gradual edge decay, not an early warning. Detecting the loss of a daily edge
needs years of data; positive autocorrelation roughly doubles false alarms. Fast and large losses are handled by
the existing hard auditor limits (15 % drawdown of allocation, execution shortfall), the preregistered prospective
looks (90/180/365 days) and the risk engine. A false alarm costs a paper suspension (owner can reinstate within
30 days), never capital.

## Independent review
Adversarial quant review of `5631dd7` (development subagent `quant-critic`): no look-ahead, CUSUM and Siegmund
formula correct, holdout only via the ledgered path. Findings and fixes (`347afb1`):

| # | Severity | Finding | Fix + test |
|---|---|---|---|
| 1 | high | contest `_apply` could install a champion suspended between decision and application | winner state re-checked under the slot lock (`test_contest_never_hands_the_slot_to_a_suspended_winner`) |
| 2 | high | two concurrent fillers of an empty slot could both reach PAPER_TRADING | slot claimed under its lock before the transition, claim released on failure (`test_concurrent_filler_cannot_take_an_already_claimed_slot`) |
| 3 | medium | weak power, docstring said "months" | measured and documented above; false-alarm target raised to 3650 days |
| 4 | medium | "conservative" claim unsupported for non-iid returns | claim removed; t(3) and AR(1) measured above |
| 5 | medium | retirement hit every SUSPENDED strategy | only auditor suspensions out of PAPER_TRADING (`test_risk_and_owner_suspensions_are_never_retired`) |
| 6 | medium | owner reinstatement + replacement -> two uncontested paper strategies | reinstated strategy gets the slot back (`test_owner_reinstatement_gets_the_slot_back_without_a_second_strategy`) |
| 7 | medium | holdout-spent candidates could block a slot forever | excluded (`test_holdout_spent_candidates_are_never_offered`) |
| 8 | low | one bad enrolment could abort the audit; retire loop stopped on first error; realised Sharpe incl. burn-in | caught per enrolment / per strategy / per slot; realised Sharpe over monitored days |

## Tests
`tests/unit/test_degradation.py` (10), `tests/integration/test_strategy_replacement.py` (13),
`tests/integration/test_degradation_audit.py` (2). Full suite on PostgreSQL 16 at `30a4f99`: **624 passed, 5 skipped** (3 real-data tests skipped: datasets not built in this container), ruff clean (`docs/TEST_REPORT.md`).

## Merge record
PR #25 was squash-merged into `main` as `fa240b0` on 2026-12-18 after the owner's decision card (19:23 UTC). Tested
head commit: `b4e67c7` (required checks lint, tests, security, docker, frontend green on that head). Thresholds, risk
limits, API caps, Full Autonomy (disabled), live trading (impossible) and live capital (0) unchanged.
