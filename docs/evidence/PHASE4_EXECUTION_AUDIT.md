# Phase 4 execution audit: findings, reproduction, corrections

_2026-12-12. Scope: independent static review of PR #6 (paper trading), corrective PR from `main` af358ab._

Every number below comes from an executed command in this container. Test data in unit/integration tests is
SYNTHETIC (software behaviour only). The replays use REAL Binance development-split data (2021–2022) and are
**engineering simulations**, not prospective paper trading results and not trading evidence. No validation threshold
or risk limit value was changed. Live trading stays disabled; no credentials were added.

## How the findings were reproduced
`scripts/audit/reproduce_phase4_prefix.py` runs against the **pre-fix** code (a worktree of `af358ab`) and records
the behaviour in `docs/evidence/paper/prefix_reproduction.json`:

| Finding | Pre-fix behaviour (recorded) |
|---|---|
| P0-1 | Recorded `PENDING_SUBMIT` order, kill switch `HALT_NEW_ORDERS`: `sync()` sent it (status `NEW`, 1 order at the venue) |
| P0-2 | Order accepted 10:04 filled at the 10:00 open (fill timestamp **before** acceptance, price 90.045) |
| P0-3 | Engine run: 3 entry fills, first protective stop created **3,660 s** after each entry fill (unprotected for a full bar, longer with catch-up bars) |
| P1-4 | Two pending buys of 40 % equity each: **both approved** (80 % > 50 % position limit) |
| P1-5 | Position held, FLATTEN engaged, step without a new bar: **0** exit orders |
| P1-7 | ORM update of a frozen enrolment's `params` **accepted** (`e_n` 50 → 20) |
| P1-6 | Only 2 PostgreSQL tests existed and they were skipped in this container (no `AIQ_TEST_DATABASE_URL`) |

## P0-1 Recovery risk-validation bypass
- **Reproduced:** yes (table above). The pre-fix test `test_pending_submit_after_crash_is_sent_or_expired` even
  asserted the bypass (a fresh crashed order was sent by `sync`).
- **Root cause:** order identity (client id) and authorisation were the same thing. `sync()` called `_send()` for
  recorded-but-unsent orders using the risk decision taken before the crash; nothing re-checked the kill switch,
  strategy state, portfolio, reservations, freshness or breakers.
- **Files:** `execution/service.py`, `execution/paper_engine.py`, `execution/models.py`.
- **Correction:** a decision has a deterministic `decision_key`; each transmission attempt is a GENERATION with its
  own client id (`client_order_id(account, decision_key, generation)`) and its own authorisation. `sync()` never
  transmits: an order absent at the venue becomes `NOT_SENT` (`SUBMIT_UNKNOWN` at once, `PENDING_SUBMIT` after
  `pending_recovery_seconds` = 120 s). Only a fresh decision can create the next generation, which runs the full check
  again under the account lock: durable kill switch refresh, strategy authorisation callback (enrolment ACTIVE,
  registry PAPER_TRADING, version and config hash), current portfolio + reservations, market-data freshness, risk
  limits, daily loss and drawdown. `_transmit` re-reads the kill switch right before the venue call and refuses any
  row that is no longer `PENDING_SUBMIT`. Dedup is enforced by `UNIQUE(account, decision_key, generation)`.
- **Tests:** `test_p0_1_crashed_unsent_orders_are_never_retransmitted`,
  `test_p0_1_new_generation_gets_fresh_kill_switch_and_risk_check`,
  `test_p0_1_new_generation_sees_current_portfolio_and_authorisation`,
  `test_p0_1_kill_switch_engaged_between_approval_and_transmission_blocks_sending`,
  `test_p0_1_cancelled_pending_order_cannot_be_sent_later`, `test_p0_1_unique_constraints_are_database_level`,
  `test_connectivity_loss_marks_unknown_engages_kill_switch_and_resolves` (now NOT_SENT, nothing resent),
  `test_pg_restart_recovery_never_retransmits` (PostgreSQL), `test_authorisation_is_rechecked_at_submission`.
- **Limitations:** with a real exchange an order could still arrive after it was declared absent (in-flight
  request). The 120 s window and lookup by client id reduce this; a real adapter would also need the exchange's
  order-status query with a longer horizon before re-deciding.

## P0-2 Non-causal simulated execution
- **Reproduced:** yes (fill 4 minutes before acceptance at the earlier open).
- **Root cause:** `market_fill_grace_seconds: 300` let an order accepted after a bar opened fill at that bar's open.
- **Files:** `execution/paper_venue.py`, `execution/paper_runtime.py`, `config/paper.yaml` (→ v2).
- **Correction:** grace removed. `_match` skips every bar with `ts < acceptance`; an assertion guards
  `fill_ts >= acceptance`. Recorded per order: market event (`market_event_ts` = bar close), data availability
  (`data_available_at`), decision (`decision_ts`), submission (`submitted_at`), venue acceptance (`accepted_at`); fills
  carry the simulated fill time. The guide now separates the idealised backtester (fills at the next open after the
  signal bar) from prospective paper execution (one bar later).
- **Tests:** `test_p0_2_order_accepted_one_second_after_open_waits_for_next_bar`,
  `test_p0_2_all_lifecycle_timestamps_are_recorded_and_ordered`, `test_market_order_fills_at_next_bar_open_only`;
  replays: **0 fills before acceptance** (multi-strategy replay, 186 fills).
- **Effect on the parity replay (BTCUSDT 1d 2021–2022, real data):** in-position agreement with the backtester fell
  from 99.7 % (with grace) to **95.5 %** (strict causality) because paper fills now lag by one bar; reconciliation OK
  in 729/729 steps; market fills match the next-open model with 0.0 bps error.
- **Data availability limitation:** `data_available_at` is the engine's step time (when the bar was observed), an
  upper bound; the archive feed does not expose the provider's publication time.

## P0-3 Protective stop lifecycle
- **Reproduced:** yes. Stops were placed by the engine after `sync`, so every entry was unprotected until the next
  step (3,660 s in the reproduction) and across all catch-up bars processed in between. A failed stop placement was
  silent, a strategy sell cancelled the stop first (gap), and HALT_NEW_ORDERS blocked re-placing stops.
- **Files:** `execution/paper_venue.py`, `execution/paper_engine.py`, `execution/service.py`, `risk/engine.py`.
- **Correction:**
  - Venue-attached stops: a buy carries `attached_stop_price`; on every entry fill the venue adds the filled quantity
    to a child STOP_MARKET (deterministic id from the parent) accepted at the fill time and checked against the same
    bar (pessimistic). Protection exists from the first unit, across partial fills, catch-up bars and process crashes.
    `sync` adopts venue-created children.
  - `ensure_protection` every step (before and after decisions): covers held minus pending sells; top-up stop if
    short; if the stop is not accepted → incident `protection_failed` → market exit of the unprotected quantity; if
    that is not accepted → incident `unprotected_position` + kill switch HALT_NEW_ORDERS (safe recovery policy);
    retried each step.
  - Strategy sells first amend the stop DOWN in place (`amend_quantity`, no gap); a failed amend defers the sell and
    keeps the stop. A rejected/unsent exit is re-protected in the same step.
  - Risk-reducing orders use `RiskEngine.evaluate_reducing`: allowed under stale data, breakers, HALT_NEW_ORDERS and
    FLATTEN; blocked only by CANCEL_AND_HALT; never more than the free holding.
- **Tests:** `test_p0_3_attached_stop_grows_with_partial_fills_over_catchup_bars`,
  `test_p0_3_gap_through_stop_on_a_catchup_bar_fills_below_stop`, `test_p0_3_stop_is_checked_against_the_entry_bar_itself`,
  `test_p0_3_position_is_protected_even_if_the_process_dies_before_sync`, `test_p0_3_failed_amend_leaves_stop_in_place`,
  `test_every_held_unit_is_protected_after_each_step`, `test_lost_stop_is_topped_up`,
  `test_rejected_stop_triggers_incident_and_exit`, `test_rejected_stop_and_rejected_exit_engage_halt`,
  `test_protection_does_not_depend_on_fresh_data`, `test_strategy_sell_with_failed_stop_amend_is_deferred_and_stays_protected`,
  `test_rejected_strategy_exit_is_reprotected_in_the_same_step`, `test_flatten_acts_without_a_new_bar` (emergency
  suspension), `test_p1_5_risk_reducing_orders_work_under_halt_and_stale_data_but_not_cancel_and_halt`.
- **Found by the real-data replay and fixed:** the stop was resized with the UNROUNDED strategy sell quantity, so one
  lot step (1e-5 BTC, below the 5 USDT minimum) stayed unprotected and unsellable after partial exits (1,259
  step-observations in the first replay). The sell quantity is now floored to the lot step before the resize, the
  venue rejects amends off the lot grid, and dust below the exchange minimum is held, not repeatedly sent (104
  PRECHECK_REJECTED dust sells before, 0 after). Tests: `test_replay_finding_amend_rejects_quantities_off_the_lot_grid`,
  `test_replay_finding_partial_strategy_sell_leaves_no_unprotected_lot`; second replay: 0 dust, 0 violations.
- **Limitations:** stops are simulated on bar lows (no intrabar path); a gap fills at the open below the stop.
  Under CANCEL_AND_HALT positions are unprotected by definition (owner policy; logged as `positions_unprotected`).
  Residual quantities below the exchange minimum (< 5 USDT) can be neither protected nor sold.

## P1-4 Atomic pending-order reservations
- **Reproduced:** yes (two 40 % buys both approved).
- **Root cause:** the risk check used a caller-supplied `PortfolioState` built from fills only; working orders were
  invisible and the check-then-insert was not serialised.
- **Files:** `execution/service.py`, `execution/locks.py` (new), `portfolio/tracker.py`.
- **Correction:** inside one transaction holding the account lock (`named_locks` row, `SELECT … FOR UPDATE`) the
  service reads the book and every working order: reserved cash (remaining × price × (1 + cost rate)), pending buy
  quantity added to positions (position, aggregate and correlated exposure), reserved sell quantity, and planned risk
  (held quantity to its stops, unprotected quantity at full value, pending buys to their attached stops). Derived
  constraint: aggregate planned risk ≤ `max_daily_loss_pct` × equity (no new limit value).
- **Tests:** `test_p1_4_pending_buys_reserve_cash_and_exposure`,
  `test_p1_4_aggregate_planned_risk_is_capped_at_the_daily_loss_limit`,
  `test_pg_simultaneous_submissions_cannot_double_spend_headroom` (6 workers, separate PostgreSQL connections:
  exactly 1 approved).
- **Mutation check:** with the lock disabled (`lock()` → no-op), `test_pg_simultaneous_submissions_…` and
  `test_pg_simultaneous_market_event_processing_fills_once` fail; `test_pg_same_decision_…` still passes because the
  database unique constraint alone prevents the duplicate.
- **Effect seen in the replay:** the aggregate planned-risk constraint rejected 127 buys across three strategies
  (planned risk 1.01–1.95 % > 1 %). This is conservative and needs owner review (see open questions).

## P1-5 Emergency execution
- **Reproduced:** yes (no exit without a new bar). Also: HALT_NEW_ORDERS blocked protective stops.
- **Root cause:** exits under FLATTEN came only from `_decide`, which returns early when no new bar closed.
- **Files:** `execution/paper_engine.py`, `execution/service.py`, `risk/engine.py`.
- **Correction:** `emergency()` runs at the start of every step: HALT_NEW_ORDERS and FLATTEN cancel every working
  buy; FLATTEN amends stops down and sends a market exit per position (`decision_key` includes the kill-switch epoch);
  CANCEL_AND_HALT cancels everything, `PENDING_SUBMIT` included (→ NOT_SENT). Transmission re-checks the switch, so a
  pending unsent order can't go out after suspension. Increasing vs reducing orders are separate code paths.
- **Tests:** `test_flatten_acts_without_a_new_bar`, `test_cancel_and_halt_cancels_unsent_orders_and_stops_without_a_new_bar`,
  `test_halt_new_orders_cancels_working_buys`, `test_kill_switch_flatten_and_cancel`,
  `test_p0_1_kill_switch_engaged_between_approval_and_transmission_blocks_sending`,
  `test_pg_durable_kill_switch_is_enforced_across_connections`.
- **Limitations:** FLATTEN exits are market orders filled at the next bar's open (simulated).

## P1-6 PostgreSQL integration
- **Reproduced:** the PostgreSQL tests were skipped (no database in the container).
- **Correction:** PostgreSQL 16 started locally; `UNIQUE(account, client_order_id)` on venue orders,
  `UNIQUE(account, decision_key, generation)` on execution orders, deterministic unique fill ids
  (`{account}-{venue_order_id}-{bar_ts}`), primary keys on the client fill ledger, named row locks for every
  check-then-write section (risk + reservation, venue matching, fill copy, reconciliation snapshot), frozen-enrolment
  trigger.
- **Tests (all on PostgreSQL 16, separate engines per worker):** simultaneous submissions, same decision from 6
  workers → 1 order, unique client ids (DB constraint), simultaneous market-event processing → 1 fill, concurrent
  sync → each fill once, concurrent reconciliation during matching → no false incident, rollback inside the locked
  transaction → no partial state and the lock is released, restart recovery, durable kill switch across connections,
  frozen-enrolment trigger (`tests/integration/test_postgres_execution.py`, 10 tests).
- **Results:** `uv run pytest` with `AIQ_TEST_DATABASE_URL`: **231 passed, 2 skipped** (the 2 opt-in real Claude API
  tests). Without PostgreSQL: 219 passed, 14 skipped.
- **Limitations:** tests use threads with separate connection pools in one process, not separate OS processes;
  SQLite (tests, single-user dev) serialises writers with its database lock instead of row locks.

## P1-7 Forward validation integrity
- **Reproduced:** yes (frozen params changed via the ORM). The auditor reported only the theoretical forward
  backtest next to a P&L figure, without labels, and missing bars were not detected.
- **Files:** `execution/paper_engine.py`, `monitoring/paper_auditor.py`, `validation/forward.py`.
- **Correction:** ORM `before_update` guard plus database trigger (SQLite and PostgreSQL) on the frozen columns; the
  config hash is recomputed every step (mismatch → enrolment SUSPENDED + incident) and at every risk-increasing
  submission. The auditor reports `paper_execution` (from fills and snapshots: return on allocation, Sharpe, max
  drawdown, fees, fill count) separately from `theoretical_forward_backtest`. Forward validation reports missing bars,
  gap ranges and feed delay; a window with missing bars can't PASS (`DATA_INCOMPLETE`). Mixed timeframes: each
  enrolment uses its own bar grid (`forward_start` aligned per timeframe); the venue matches the finest bars first.
- **Tests:** `test_frozen_configuration_cannot_be_modified`, `test_pg_frozen_enrollment_trigger`,
  `test_config_hash_mismatch_suspends_and_blocks_new_risk`, `test_authorisation_is_rechecked_at_submission`,
  `test_research_code_never_reads_paper_or_forward_results`, `test_engine_paper_and_theoretical_metrics_are_reported_separately`,
  `test_forward_validation_reports_gaps_and_delay_and_never_passes_with_missing_bars`,
  `test_mixed_timeframes_align_forward_start_to_their_own_bar_grid`.
- **Limitations:** the research-isolation test is static (imports and table names); research code has no runtime
  path to paper tables today, but nothing stops a future change other than this test and review.

## Real-data engineering replays (SIMULATION, development split)
Both replays use an isolated scratch database; the probe strategies are NOT validated and were set to
PAPER_TRADING only inside that scratch database. Numbers are SIMULATED.

**Multi-strategy, mixed timeframes** (`scripts/paper_multi_replay.py`, output
`docs/evidence/paper/multi_strategy_replay.json`): BTCUSDT 1d MA50, ETHUSDT 1d MA50, BTCUSDT 4h MA100, 2022-01-01 →
2022-12-31, engine stepped every 4 h at bar close + 60 s, with a scripted process restart (2022-07-02) and a scripted
FLATTEN (engaged 2022-02-07 16:00 while the 4h strategy held a position, released 2022-02-09 in the scratch database).

| Invariant (checked after every one of 2,183 steps) | Result |
|---|---|
| Reconciliation with the venue OK | 2,183 / 2,183 |
| Held units (not being sold) without a protective stop | 0 |
| Dust below the exchange minimum left unprotected | 0 (1,259 before the lot-step fix) |
| Fills earlier than their order's acceptance | 0 of 185 |
| Duplicate client order ids / fill ids | 0 / 0 |
| Incidents | 0 |

Orders: 185 FILLED, 127 RISK_REJECTED (aggregate planned risk), 91 CANCELED. Fills by purpose: rebalance 173,
protective stop 11, flatten 1. Simulated account: −3.09 % return, −4.01 % max drawdown (risk-capped sizing).

| Strategy | Paper execution (SIMULATED, from fills) | Theoretical backtest, 100 % exposure |
|---|---|---|
| BTCUSDT 1d MA50 | 23 fills, −8.0 % on allocation, max DD 8.6 % of allocation | −50.5 %, max DD −51.0 %, 11 trades |
| ETHUSDT 1d MA50 | 11 fills, −4.2 % on allocation, max DD 5.7 % | −30.8 %, max DD −36.8 %, 8 trades |
| BTCUSDT 4h MA100 | 151 fills, −4.0 % on allocation, max DD 7.1 % | −33.7 %, max DD −39.6 %, 44 trades |

The two columns are not expected to match: paper positions are capped by the risk engine (0.25 % planned risk per
trade, 3×ATR stops, inverse-volatility allocation, aggregate planned risk) and fill one bar later. 2022 was a falling
market; these probes are not strategies anyone validated.

**Parity replay** (`scripts/paper_parity_replay.py`, BTCUSDT 1d MA50, 2021–2022): 729 steps, reconciliation OK
729/729, market fills vs the next-open model 0.0 bps error, in-position agreement with the backtester 95.5 % (99.7 %
before strict causality).

## Test suite
- `uv run pytest` (SQLite): **219 passed, 14 skipped** (12 PostgreSQL, 2 real-API opt-in).
- `AIQ_TEST_DATABASE_URL=postgresql+psycopg://… uv run pytest` (PostgreSQL 16): **231 passed, 2 skipped**.
- New tests in this PR: 17 `tests/unit/test_execution_hardening.py`, 18 `tests/integration/test_paper_hardening.py`,
  10 `tests/integration/test_postgres_execution.py`; existing paper tests migrated to the new API.
- `ruff check src tests scripts`: only the pre-existing E501 in `agents/credentials.py`.

## Independent review
REVIEW_SECTION

## Schema note
No migrations exist yet (known issue). The hardening changed paper tables; a database created before this PR must
drop and recreate `exec_orders`, `exec_fills`, `exec_cursor`, `paper_venue_*` and `paper_enrollments` (no positions
exist: no strategy has reached PAPER_TRADING).

## Open questions for the owner (work continued on the stated defaults)
1. Aggregate planned-risk cap = daily loss limit (1 %): derived, conservative; in the replay it blocked 127 buys.
   Keep, or set an explicit limit in a new `limits.v2.yaml`?
2. Risk-reducing orders bypass stale-data and breaker checks (only CANCEL_AND_HALT blocks them). Confirm.
3. Under CANCEL_AND_HALT protective stops are cancelled too (existing policy). Keep, or keep stops working?
