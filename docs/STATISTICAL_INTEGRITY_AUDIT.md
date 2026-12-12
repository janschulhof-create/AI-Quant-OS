# Statistical Integrity Audit

_2026-12-12, PR #3. Numbers are from the real development database: the PR #2 loop runs plus the Phase 1 rerun,
on Binance data up to 2026-11-30._

## 1. What the DSR accounted for before this PR
`judge_and_record` deflated each OOS Sharpe ratio. The deflation used the number and the variance of **all
development-grid trials ever ledgered**, a cross-run context in which every trial counts. Development trials as of
this audit: **1,212** configurations (`grid_dev`), with a variance of annualised Sharpe ratios of 0.505.

## 2. Findings
| # | Finding | Severity | Action |
|---|---|---|---|
| F1 | **Validation reuse.** 121 strategy configurations have had their OOS result on the 2023-2024 validation split inspected (`oos_validation`). Every later selection on that split is conditioned on those looks, so validation is **no longer untouched evidence**. | high | The DSR now also uses a *validation-selection context*: N = distinct configurations evaluated on validation, plus 1; variance = variance of their OOS Sharpes. The **stricter** of the two DSRs is binding (`dsr_contexts` in every verdict). |
| F2 | **Adaptive planning.** The deterministic planner weights grammar components by past gate pass rates, which include OOS gates. The AI memory shows the agents OOS Sharpes of near misses. Planning is therefore adaptive to validation outcomes. | high | It is covered by F1's context, because every adaptive selection is one more look that gets counted. The holdout stays sealed and is the only clean confirmation. Prospective forward validation is specified in §4. |
| F3 | **Correlated experiments.** Many candidates are near-duplicates, so the effective number of independent trials is below the raw count. | medium | Behavioural de-duplication (weekly exposure correlation > 0.95 is rejected; 7 rejections so far). The DSR uses the **raw** count, which is an upper bound on the effective N and therefore conservative. An effective-N estimate (participation ratio of the return correlation matrix) is 📋 planned, for information only, and would never be used to loosen the DSR. |
| F4 | **Walk-forward sub-grids.** `grid_wf2020/21/22` (3 × 1,212 rows) re-select among the same configurations on nested sub-windows of the development data. | low | Not counted as extra trials: they are the same hypotheses evaluated on subsets, and counting them would double-count configurations. Documented. |
| F5 | **AI optimisation probes.** The optimisation agent sees development results before choosing a grid. | medium | Every probe is ledgered as `grid_dev` with `stage: ai_optimization_probe`, so it enlarges the DSR context. The optimisation agent never sees validation or holdout results. |
| F6 | **Holdout.** 2025-01-01 onwards. | ok | **0 holdout accesses** (`holdout_access` table). The AI sandbox only ever receives data up to the end of validation. Access requires the Critic or the owner, plus a ledger entry, enforced in `ResearchSplits.history_until`. |
| F7 | **Thresholds.** | ok | `config/validation.yaml` and `config/risk/` are unchanged. A test compares them with `origin/main`. The DSR change only makes acceptance harder. |

## 3. Effect on the best near misses (real data)
| Timeframe | OOS Sharpe | DSR, dev-trial context (N=1,212) | DSR, validation-reuse context (N=122) | Binding |
|---|---|---|---|---|
| 4h | 2.24 | 0.437 | 0.625 | dev-trial |
| 1d | 1.92 | 0.261 | 0.444 | dev-trial |
| 1d | 1.88 | 0.239 | 0.417 | dev-trial |
| 4h | 1.86 | 0.243 | 0.411 | dev-trial |

The dev-trial context is currently the binding one, because there are about 10× more development trials than
validation looks. As the AI engine adds validation looks with few development trials each, the validation context
becomes binding for those strategies. Under both contexts every near miss stays far below the DSR gate (0.95), so
the system output remains **NO TRADE**.

## 4. Data versioning, access tracking and forward validation
- **Versioning ✅**: datasets have content-hash ids (`dataset_id`) recorded with every experiment. Raw archives are
  immutable and checksum-verified.
- **Access tracking ✅**: every experiment row carries its split (development 4,855, validation 242, holdout 0 at
  audit time), and holdout access has its own ledgered table.
- **Prospective forward validation 📋** (specified, not implemented):
  - A strategy's frozen `config_hash` is registered at time *t*.
  - It is evaluated only on bars with timestamp > *t* and > 2026-11-30, once daily archives are ingested.
  - These bars have never been seen by any research process. They are the only evidence that is clean despite
    F1 and F2.
  - Adding a separate "forward" split to `config/research.yaml` changes the research protocol, so it needs owner
    review as a new protocol version. The holdout is not changed silently.
- **Paper trading** (Phase 4) is itself prospective and stays mandatory before any live consideration.

## 5. Not changed
Validation thresholds, risk limits, the holdout definition and live-trading status (disabled).
