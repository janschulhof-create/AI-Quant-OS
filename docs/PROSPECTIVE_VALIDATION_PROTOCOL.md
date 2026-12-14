# Prospective validation protocol (v1)

Owner instructions of 2026-12-14 (items 3 to 8 of "PR #16 acceptance and prospective validation integrity").
Code: `src/aiq/validation/prospective.py`. Configuration: `config/prospective.yaml` (protocol) and
`config/paper.yaml` `forward_validation` (acceptance criteria). Schema: migration `0008_prospective_validation`.
Tests: `tests/unit/test_prospective_validation.py`. Evidence: `docs/evidence/PROSPECTIVE_VALIDATION.md`.

Prospective validation is **mandatory for every strategy**: deterministic, AI-generated and ML. Without a genuine
PASS of the exact configuration being promoted, no strategy can enter `LIVE_CANDIDATE`, `LIVE_APPROVED` or
`ACTIVE`, and no ML model can be activated in production scope. A PASS never enables real-money trading by itself:
live trading additionally needs an owner-signed authorisation, `live_venue_available` is false and live capital
is 0.

## 1. Pre-registration (before the first observation)

`freeze_manifest` builds one canonical JSON document; its SHA-256 is the manifest digest. It contains:

| Field | Content |
|---|---|
| `strategy_id`, `strategy_version`, `kind` | identity; `strategy_version` digests code, features, parameters and model artifacts |
| `code_digest` | signal code + evaluation code (spec, base, indicators, backtest engine, cost model) or the sandboxed AI code |
| `config_hash` | the registry configuration hash; binds the PASS to the registry version that may be promoted |
| `model_artifacts` | ML artifact digests (required for `kind: ml`) |
| `features`, `params`, `sizing` | feature definitions, parameters, position sizing and allocation |
| `instruments`, `initial_simulated_capital`, `transaction_costs` | eligible instruments, paper capital, fill/cost model |
| `risk_policy` | names and digest of every `config/risk/*.yaml` |
| `benchmark`, `metrics` | buy-and-hold of the same instruments (reported, not a gate); reported metrics |
| `interim_monitoring`, `suspension_and_failure` | permitted interim actions and failure conditions |
| `protocol`, `acceptance` | the whole of `config/prospective.yaml` and `paper.yaml forward_validation` |
| `_schedule` (stored, not digested) | prospective start, each look's window end, scheduled end |

`register` stores it append-only with `frozen_at` = the validator's clock. The prospective start is the first
bar that **opens strictly after** the freeze, so no bar that could have been seen before the freeze counts.

## 2. Pre-registered looks and sample requirements

- Looks at 90, 180 and 365 days after the start. Each look evaluates exactly `[start, start + days)`, never
  "whatever data exists now": the evaluation time cannot be chosen. With the same observed data, evaluating
  right after the window end or months later gives the same metrics (late ingestion, revised data and the grace
  period, see §6, can only block a PASS, never create one).
- A look is decided once (unique per registration and look). Before its window closes an evaluation attempt is
  recorded as `NOT_DUE`.
- Minimum sample per look: `min_bars` (1d: 80), `min_effective_observations` 60 (autocorrelation-adjusted,
  Bartlett-weighted, lags up to n^(1/3); an approximation, not an exact Sharpe-ratio variance), and
  `forward_validation.min_trades` 5.
- **Elapsed time alone is never enough**: a look without the sample, the significance and the acceptance criteria
  cannot pass, however long it has been running.

## 3. Decision at a look

1. Binding risk failure: drawdown beyond `max_drawdown_multiple` × the validation drawdown → `FAIL` at any look.
   An unknown validation drawdown blocks a PASS (fail closed).
2. Sample requirements (bars, effective sample, trades, timely ingestion, unrevised data).
3. Significance: PSR of "Sharpe > 0" on the effective sample ≥ 1 − alpha_look.
4. Acceptance: `min_sharpe`.

All met → `PASS`. Otherwise `CONTINUE` at an interim look; at the last look `INSUFFICIENT_EVIDENCE` if a sample
requirement is unmet, else `FAIL`. An interim PASS is possible only with the pre-specified spent significance: no
early success on favourable returns alone.

## 4. Multiple testing and sequential error control

The i-th registration ever opened (any strategy, any kind, any version, restarts included) receives
`alpha_i = family_alpha × i^-s / ζ(s)` with `s = 1.5`, fixed at registration. The weights sum to 1, so the
family-wise error rate over all registrations, however many and however correlated, is ≤ `family_alpha` (0.05).
Each registration spends its alpha equally over its looks (Bonferroni), a valid sequential procedure under any
dependence between looks. The `family_alpha` and `alpha_spending` parameters can't change within a registration
family (refused). PSR is an asymptotic approximation; at very small alpha (from roughly the 30th registration)
its tail accuracy is limited, which makes the test approximate rather than exact. Consequence: later candidates and restarts face stricter tests (the 10th registration
gets 1.2 % of the budget, the 100th 0.04 %); this is intended.

## 5. Material modification, versions and terminal verdicts

- Any change of the manifest digest (logic, parameters, features, ML artifacts, sizing, costs, risk policy,
  protocol) is a material modification. The open registration gets `INVALIDATED_MODIFIED`; a new version starts
  from zero with a new start, a new alpha and `previous_registration_id` (lineage).
- While a registration is open, the running configuration is re-checked at every evaluation (`running_manifest`).
  After a PASS, the production gates rebuild the manifest from the current code and configuration and refuse a
  PASS whose digest no longer matches; the auditor then registers a new version.
- The **first final verdict is terminal**: a `FAIL`, `INSUFFICIENT_EVIDENCE` or `TERMINATED_SAFETY` verdict is
  never replaced, also not by editing the configuration. A new version is a new, separately charged test; the
  old verdict stays on record.
- Early termination (`terminate`, called on every auditor suspension) is never a PASS and dominates an earlier
  PASS of the same registration. Decisions, terminations and invalidations are written under a per-registration
  lock, so a late PASS cannot override a termination.

## 6. Genuine prospective evidence

- Evidence classes: `historical_backtest`, `historical_engineering_simulation`, `retrospective_analysis`,
  `prospective_theoretical_post_freeze` (this protocol: simulated execution on post-freeze bars),
  `prospective_paper_execution` (paper fills, reported separately by the auditor), `real_money_execution` (does not
  exist).
- Every post-freeze bar is recorded with its first-seen (ingestion) time and an OHLCV digest. A bar first seen more
  than `max_ingestion_delay_hours` after its close is **late (retrospective)**; more than `max_late_share` (5 %)
  late bars in a window blocks a PASS. A bar whose content changes after it was first seen blocks a PASS.
- Missing bars → `DATA_INCOMPLETE` (does not consume the look). If the data are still incomplete
  `incomplete_grace_days` (14) after the scheduled window end, the look is decided without a PASS; the window is
  never extended.
- Market-event (bar) time, ingestion time, decision time and simulated execution (next bar open) are all recorded.
- **Clock**: every record carries `clock_simulated` when the validator's clock is more than 15 minutes from
  wall-clock time (engineering simulations, replays). Such registrations, decisions or observations are never
  production evidence (`production_check`), and a simulated clock can't write into a genuine registration. The
  auditor and enrolment use a clock that starts at the run's time and advances with wall-clock time.

## 7. Where it is enforced

| Point | Check |
|---|---|
| Paper enrolment (`execution/paper_engine.py`) | registers the frozen manifest at enrolment |
| Paper auditor (`monitoring/paper_auditor.py`) | daily: observe, evaluate due looks, restart on invalidation, suspend on FAIL / INSUFFICIENT / TERMINATED, terminate on any suspension; `eligible_for_owner_review` needs a prospective PASS |
| Registry lifecycle (`registry/db.py`) | `LIVE_CANDIDATE`, `LIVE_APPROVED`, `ACTIVE` need a genuine PASS whose `config_hash` equals the promoted registry version's and whose manifest still equals the one rebuilt from the current configuration |
| ML production activation (`machine_learning/registry.py`) | the same, for `ml:<model_key>` and the exact `artifact_sha256` |
| Database | append-only triggers (PostgreSQL) and ORM guards; foreign keys from decisions and observations to registrations |

## 8. Known limits

- The prospective result uses simulated execution (idealised fills at the next bar open); paper execution quality
  is reported separately and can suspend the strategy.
- A database principal with INSERT rights could write a forged PASS row (as for every append-only ledger here).
  Mitigations: separate database roles (`infrastructure/postgres/roles.sql`), the version and clock checks above,
  and the audit trail. A signed decision chain is not implemented.
- No production path registers ML strategies yet, so the ML gate currently always refuses (fails closed).
- Daily archive data lag about one day; 1h/4h strategies remain NO TRADE until a fresher public feed is approved.
