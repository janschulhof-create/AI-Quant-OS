# Study v2-006: registration and evaluation

Protocol: `docs/STUDY_PROTOCOL_V2.md` section 14. Configuration: `config/study_v2_006.yaml`. This is a replication on published factors; a
PASS would not be out-of-sample evidence, and the platform can neither trade nor short stocks.

## Merge record of PR #40
- Tested head `8f62cd2`, all required checks green, squash-merged as `02fcef1` on 2026-12-29 15:50 UTC (identical tree).
- The owner approved the merge and the laptop update in words (2026-12-29 15:49 UTC).
- Thresholds, risk limits, API caps, holdout and trading permissions are unchanged.

## Owner decision: definition of a trade (recorded before the registration)
- **Question put to the owner:** count each July-to-July year of one factor in one region as a trade. The owner was told that the 60 % bar for
  the five best trades stays, that the check becomes easier to pass, that the study could not pass under the old definition, and that the
  evaluation happens once and cannot be undone.
- **Requested consent (Czech original):** "Schvaluji počítání obchodů po letech a jedno nevratné vyhodnocení studie v2-006."
- **Answer:** "schvaluji", 2026-12-29 16:07:49 UTC, in the project chat, as the direct reply to the message that quoted this sentence. It covers
  the definition of a trade and one evaluation of v2-006.

## Deployment
- The owner's laptop was updated from `e0f64ad` to `02fcef1` after a backup that matches its checksum and that `pg_restore --list` can read (no
  restore drill was done). Schema stays at 0014, all services are healthy, the ledger chain verifies (11,742 records), the kill switch stays
  at HALT_NEW_ORDERS.
- The study data were built there from the pinned files; the dataset id matches the one computed on the second machine.
