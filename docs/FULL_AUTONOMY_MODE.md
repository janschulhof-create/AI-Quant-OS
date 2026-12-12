# Full Autonomy Mode (§26)

Status: authorisation model and decision guard implemented and tested (`src/aiq/risk/autonomy.py`,
`config/autonomy.yaml`, `tests/unit/test_autonomy_mode.py`). **Disabled by default.** Even when authorised it cannot
promote anything to live today, because no live execution path exists (`live_venue_available: false`, Phase 7).

## How it is switched on (owner only)
1. The owner edits `config/autonomy.yaml`: `full_autonomy_mode: enabled` and a real mandate (`max_capital_usd`,
   stages, minimum forward days per stage, maximum live strategies, symbols, risk-limits file).
2. The owner records the authorisation: `uv run aiq autonomy authorize --i-am-the-owner [--days N]`. It is written
   to an append-only, hash-chained log (`autonomy_authorizations`), bound to the hash of the mandate AND of the
   risk-limits file, and expires after at most `max_authorisation_days`.
3. `uv run aiq autonomy status` shows the effective status. `uv run aiq autonomy revoke` (anyone) removes it.

## Status is recomputed on every check (fail closed)
| Condition | Status |
|---|---|
| config says disabled (default) | DISABLED |
| enabled in config but no owner authorisation | DISABLED |
| mandate or risk-limits file edited after the authorisation | INVALIDATED |
| authorisation expired | EXPIRED |
| last log event is a revocation | REVOKED |
| kill switch not NORMAL | SUSPENDED |
| otherwise | ACTIVE |

## What each action needs
| Action | Rule |
|---|---|
| `increase_capital`, `change_risk_limits`, `enable_leverage`, `enable_short`, `expand_permissions`, `change_deployment_policy`, `withdraw_funds` | **Never autonomous**, in any status (owner-only, §26) |
| `suspend_strategy`, `retire_strategy`, `rollback`, `reduce_allocation`, `engage_kill_switch`, `paper_reallocate` | Always allowed (they only reduce risk) |
| `promote_to_live` | ACTIVE + live venue available + deterministic validation passed + forward evidence >= `min_forward_days_per_stage` + performance auditor OK + symbol in mandate + allocation <= stage-0 cap + total live allocation <= authorised capital + fewer than `max_live_strategies` live + (challenger) beat the champion in independent forward testing |
| `stage_up` | same evidence rules; the new allocation must fit the next stage's cap and the authorised capital |
| anything else | denied (unknown action, fail closed) |

## Not done yet (Phase 7)
- No live venue / exchange adapter exists, so `promote_to_live` is always denied.
- The lifecycle (`registry/lifecycle.py`) still lets only the OWNER move a strategy into LIVE_APPROVED / ACTIVE.
  Wiring the guard into those transitions belongs with the live execution path, together with the owner's review of
  the risk limits (`RISK_POLICY.md`).
