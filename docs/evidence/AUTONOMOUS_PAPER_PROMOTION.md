# Autonomous paper promotion — acceptance evidence

Owner instruction 2026-12-14 07:57 UTC, item 9.2 ("Autonomous paper strategy promotion"); specification §7, §19,
§26 ("automated strategy promotion through deterministic validation gates"). Branch `claude/autonomous-paper-promotion`.

## What exists

Before this change the research loop already promoted strategies autonomously: at the end of every cycle
(`cycle_finalize`) each `APPROVED_FOR_PAPER` candidate competes for its symbol's paper slot (Champion–Challenger,
`_champion_challenger`), passes a one-time, ledgered holdout confirmation (supplementary evidence only), and moves
`VALIDATED → PAPER_TRADING` as the Critic. The paper engine then enrols it with a frozen configuration and a
preregistered prospective protocol (PR #18). What was missing was an explicit, auditable promotion decision that
re-checks, at promotion time, the facts the earlier verdict relied on.

## Deterministic promotion gate (`src/aiq/registry/promotion.py`, `config/promotion.yaml` v1)

Every check must pass; an unreadable fact is a failed check (fail closed). Each decision, eligible or blocked, is
written to the tamper-evident experiment ledger (`kind = paper_promotion_decision`) and the promotion transition
carries it as evidence. Read-only view: `aiq promotion [strategy_id]`.

| Check | Rule |
|---|---|
| `registry_state_validated` | registry state is VALIDATED; REJECTED / FAILED / SUSPENDED / RETIRED are never promoted |
| `critic_approved` | candidate verdict APPROVED_FOR_PAPER, no failed hard gate |
| `verdict_recorded` | the strategy's latest ledger verdict (Critic or scheduled re-validation) is APPROVED_FOR_PAPER with `failed_hard == []`, for exactly the candidate's config hash |
| `verdict_fresh` | verdict at most 30 days old and not future-dated (ledger time base, real UTC) |
| `thresholds_unchanged` | the verdict records the digest of the current `config/validation.yaml`; otherwise the strategy waits for the monitor's re-validation |
| `no_critic_veto` | no AI Critic veto (candidate status or `ai_critic_review` ledger record) |
| `frozen_config_is_latest_version` | candidate config hash = latest registered version (a modified strategy needs new validation) |
| `frozen_params_present` | parameters frozen for enrolment |
| `paper_capacity` | at most 6 strategies in PAPER_TRADING (a replaced champion does not count) |
| `kill_switch_normal` | paper kill switch NORMAL |
| `live_trading_impossible` | `live_venue_available: false` and `mandate.max_capital_usd: 0` |

The gate runs before the holdout confirmation (a blocked candidate never consumes it) and again right before the
transition (a kill switch engaged during the holdout backtest blocks). `validation.yaml`, risk limits, API caps,
the holdout policy, Full Autonomy (disabled), live trading (impossible) and live capital (0) are unchanged. The
policy file forbids unknown keys and bounds its values.

## Tests (SYNTHETIC data, software tests — not research or performance evidence)

`tests/integration/test_paper_promotion.py`, 18 tests: valid promotion with ledgered decision; rejected,
NEEDS_REVIEW, failed-hard and vetoed candidates never promoted; latest re-validation failing; verdict for another
config; modified strategy; stale and future-dated verdicts; changed or unknown thresholds; AI Critic veto in the
ledger; malformed safety config and invalid policy block one candidate without aborting the cycle; kill switch
engaged before and during the holdout check; capacity with replacement; live-safety violation; ledger integrity;
CLI. `tests/integration/test_research_loop.py` (11) updated to set up candidates with ledgered verdicts.

## Independent review

Adversarial quant-critic review of the first version: 1 high, 4 medium, 5 low findings. Fixed: H1 (NEEDS_REVIEW
re-validation was accepted), M1 (verdict not tied to the config hash), M2 (future-dated verdict counted as fresh;
test time bomb), M3 (verdicts without a threshold digest passed), M4 (AI veto only read from candidate status),
L1 (malformed config crashed the cycle), L2 (no re-check before the transition), L4 (unbounded policy file).
Each has a regression test.

## Real-data status

No real-data candidate has reached APPROVED_FOR_PAPER so far (all research runs: NO TRADE), so the gate has not yet
promoted a real strategy. It applies from the next research cycle on the deployment.

## Known limitations

- A candidate blocked by capacity or the kill switch is not retried automatically in later cycles; it stays
  VALIDATED under the strategy monitor's re-validation (L3).
- Capacity counts PAPER_TRADING strategies only; resuming SUSPENDED strategies is an owner action (L5).
- Verdicts recorded before this change carry no threshold digest, so existing VALIDATED strategies wait for the
  monitor's next re-validation before they can be promoted.
- Paper promotion is not live eligibility: live states still need a genuine prospective PASS and a signed owner
  authorisation.
