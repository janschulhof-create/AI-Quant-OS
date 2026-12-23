# Full-code review, 2026-12-23

Scope: `src/aiq` on `main` `98f8e31` (no open PRs), reviewed at the owner's request with Claude Opus 5.6. The backend
was read in depth where it touches risk, execution, validation, sandboxing, budgets and owner authorisation. Market
Intelligence, CI and the frontend got a lighter pass; strategies, ML and the CLI were not reviewed line by line. All
data in the reproductions are SYNTHETIC. No strategy has reached PAPER_TRADING, so none of these defects affected a
real result. Thresholds, risk limits, API caps, the holdout and the live-trading locks are unchanged.

| # | Severity | Finding | Evidence on `98f8e31` | Status |
|---|---|---|---|---|
| 1 | High | The primary REST feed dropped `quote_volume`; the first paper step with an active strategy raised `KeyError`, without failover | Reproduced | Fixed: column parsed, and the integrity gate requires it (failover) |
| 2 | High | The auditor used the engine's fixed lookback (2000 bars on 1h, 1200 on 4h). The 90-day look needs 2160 1h bars and the 365-day look 2190 4h bars, so a healthy strategy ended `INSUFFICIENT_EVIDENCE` and was suspended | Reproduced with the production lookbacks | Fixed: the whole forward window plus warm-up is loaded. `config/paper.yaml` is unchanged |
| 3 | High | A module-level cache in sandboxed code survived between requests, so code that knows the next close passed `check_lookahead` | Reproduced (passes with the cache, fails without) | Fixed: every request runs in a forked child and carries only its own bars (see the second round, A) |
| 4 | Medium | The risk engine approved buys on NaN price / equity / cash / reference equity, on a held symbol without a price and on a bar from the future; a zero day-start equity raised | Reproduced | Fixed: rejected (fail closed) |
| 5 | Medium | `strategy_monitor` crashed on the first VALIDATED AI strategy, so no strategy was re-validated | Reproduced | Fixed: AI strategies are counted as skipped; one failure no longer blocks the others and still fails the task visibly |
| 6 | Medium | The orchestrator waited for a whole batch; one long research task stopped paper trading, scheduling and the health heartbeat | Reproduced | Fixed: slots refill continuously, plus one slot reserved for time-critical kinds |
| 7 | Medium | Timed-out Claude calls were recorded as 0 USD although the provider may bill them, so the 2 / 30 USD caps could be exceeded | Reproduced (18 requests, 0 USD recorded); actual billing of a timed-out call was not tested | Fixed: worst case is charged and each retry needs a new reservation |
| 8 | Medium | A strategy the owner reinstates from SUSPENDED keeps an inactive enrolment: it never trades but gets the champion slot back | Reproduced | Fixed in a follow-up PR: see below |
| 9 | Medium | A rejected kill-switch release set the in-memory mode to NORMAL until the next refresh; the durable state stayed engaged | Reproduced | Fixed: memory changes only after the verified release committed |
| 10 | Medium | The monitor's deflated Sharpe ignored the validation-reuse context the original verdict uses | Code reading; regression test | Fixed: the stricter context decides (never weaker than before) |

## Second round: independent review of the fixes
A separate adversarial reviewer (read-only) attacked the first version of the fixes (`52aa934`) and reproduced:

| # | Severity | Finding | Status |
|---|---|---|---|
| A | Critical (also on `98f8e31`) | The static sandbox check could be bypassed: pandas dispatches methods by name, so `df.apply("eval", ...)` read the full price file (look-ahead check passed), wrote files and reached native code. Without a network namespace it could read the parent's environment | Fixed: no dataset on disk or in the worker (each request carries only its prefix); file writes disabled by rlimit; before strategy code runs, an audit hook blocks files, native libraries, processes and sockets, and the pandas eval / IO methods are removed; the look-ahead check runs the shortest history first |
| B | High (new) | The SDK uses another transport package, so connections that were never established were charged at worst case | Fixed; tested with the real SDK client against a closed port |
| C | High (new) | One database error ended the lease renewal, and the refilling loop could then run the same task twice at once | Fixed: renewal retries; a task in flight is never claimed again |
| D | Medium (new) | An error in the main loop waited for all in-flight tasks while nothing else ran | Fixed: errors are logged and retried; the health heartbeat stays stale until an iteration succeeds |
| E | Medium (also on `98f8e31`) | A buy with a NaN stop was approved (no current caller sends one) | Fixed: rejected |
| F | Low | Strategy warnings could fill the stderr pipe; children of a dead worker could be left behind | Fixed: output discarded, group always killed, `init: true` for the orchestrator |

The generated strategies of the recorded real runs were all REJECTED, and no AI strategy can go above VALIDATED.
No use of A by a recorded strategy is known; the stored code was not re-audited here.

## Reinstating a suspended strategy (#8)
Fixed after PR #29 was merged (tested head `3304f4b`, squash `76e6e58`, owner approval on the decision card of
2026-12-23, all required checks green).

- `SUSPENDED -> PAPER_TRADING` now needs an owner-signed token (`lifecycle.owner_transition`); before, the `OWNER` label
  or the critic was enough. `aiq reinstate <strategy>` claims the free slot, or refuses when the slot is taken, has an
  open contest or the paper-strategy limit is reached.
- The paper engine first closes what is left of the old position. It then records a new forward period
  (`paper_reinstatements`, append-only, migration 0014) and opens a new prospective registration from zero with a new,
  smaller alpha. The frozen configuration, the original enrolment and the old verdict do not change.
- Auditor limits, forward validation, degradation and autonomy evidence use only the new period, so old losses do not
  suspend the strategy again.
- Found while testing this: a strategy suspended with an unfilled buy and no position kept that order open for good
  (it could still fill once another strategy traded the symbol). The engine now cancels it in the next step.
- An enrolment the engine switched off itself (configuration mismatch) is not revived.

Merge record: PR #30, tested head `5d3cc84`, squash `8231ca7`, owner approval on the decision card of 2026-12-23
(10:38 UTC), all required checks green.

An independent adversarial review of this change found 3 medium and 5 low defects, no critical or high ones. All are
fixed with tests, except where noted:

| Severity | Finding | Fix |
|---|---|---|
| Medium | An old prospective PASS stayed usable until the next paper step | The reinstating transaction closes the old registration; autonomy and owner review also wait for the new period |
| Medium | A remainder below the exchange's minimum order value blocked the reinstatement for good | It is carried over together with its stop |
| Medium | Two overlapping paper steps could switch the strategy off again | State is re-checked under the row lock |
| Low | A crash between claiming the slot and the transition left a suspended champion | The daily steward releases such slots after an hour |
| Low | The signed registry version was not checked | It must be the version of the frozen paper configuration |
| Low | The new period's P&L depended on the last snapshot | The baseline comes from the fills |
| Low | A configuration change during a suspension used up an extra alpha | No new registration while the enrolment is inactive (no separate test) |
| Low | The PostgreSQL test passed only once per database | It uses its own database |

A second review closed all eight and found 1 medium and 4 low defects in the fixes. Fixed with tests: the steward took
the slot from a champion the owner or risk guardian had only paused (medium); an audit between the reinstatement and
the next paper step suspended the strategy again; a carried-over remainder counted as profit. Fixed without a separate
test: the slot release now re-checks the state under the lock. Accepted: the registry itself checks only that a signed
version belongs to the strategy (`aiq reinstate` requires the enrolled one), and an owner reinstatement recorded before
signatures were required also starts over.

Known gap, not changed here: a strategy moved back from LIVE_CANDIDATE to PAPER_TRADING also keeps an inactive
enrolment. Nothing can reach LIVE_CANDIDATE without a prospective PASS, and none exists.

## Limits
- AI strategies stay at most VALIDATED and are not re-validated periodically (`ai_skipped` reports how many).
- Docker's default profile does not let the sandbox create a network namespace (seen on the owner's laptop). Follow-up:
  a mandatory kernel filter, `docs/evidence/SANDBOX_KERNEL_FILTER.md`.
- Real-data tests were skipped locally (no datasets in the container); CI builds them.

## Dependency exception
CVE-2026-92786 (LightGBM up to 4.7.0, no fixed version) is ignored in the CI vulnerability scan with owner approval
(decision card, 2026-12-23). The flaw needs a crafted model file and SHAP prediction, which this code never requests.
Every other advisory still fails the check. Remove the exception when a fixed release exists.

## Tests
`tests/integration/test_review_regressions.py`. Of the first 24 tests, 20 fail on `98f8e31` (the rest are controls);
the later ones cover the second round.
`tests/integration/test_reinstatement.py` covers #8 (SQLite and PostgreSQL).
