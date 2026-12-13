# Full Autonomy Mode (§26)

Status: authorisation model and decision guard implemented and tested (`src/aiq/risk/autonomy.py`,
`config/autonomy.yaml` v2, `tests/unit/test_autonomy_mode.py`, 35 tests incl. adversarial ones). Hardened
2026-12-13 after the owner's integration review. **Disabled by default.** Even when authorised it cannot
promote anything to live today, because no live execution path exists (`live_venue_available: false`, Phase 7).

## How it is switched on (owner only)
1. The owner edits `config/autonomy.yaml`: `full_autonomy_mode: enabled` and a real mandate (`max_capital_usd`,
   stages, minimum forward days per stage, maximum live strategies, symbols, risk-limits file). The file is
   schema-validated (pydantic): missing, negative, non-finite or inconsistent values (e.g. stages not strictly
   increasing in (0, 1]) make the status INVALIDATED.
2. On the server: `uv run aiq owner binding` prints the hash of the mandate + risk-limits file.
3. On the OWNER's machine (never the server): `aiq owner keygen` once (private key outside the repository and the
   data directory, mode 0600; the public key goes into `config/owner_keys.yaml`), then
   `aiq owner sign --auth-action autonomy.authorize --scope '{"binding": "<hash>"}' --ttl-hours 1 > token.json`.
4. On the server: `uv run aiq autonomy authorize --days N --token-file token.json`. The Ed25519 signature, key id,
   action, exact scope, validity window and single-use nonce are verified (`security/owner_auth.py`); the
   authorisation is appended to the hash-chained log (`autonomy_authorizations`, unique `prev_hash`, PostgreSQL
   append-only trigger) under a database lock, and expires after at most `max_authorisation_days`.
5. `uv run aiq autonomy status` shows the effective status. `uv run aiq autonomy revoke` (anyone) removes it; a
   revocation takes the same lock, so an in-flight `execute` either completes before it or is refused after it.

## Trust boundary
`Actor.OWNER` and CLI flags are labels, not proof: the old `--i-am-the-owner` flag was removed. Owner-only actions
(`autonomy.authorize`, `live.authorize`, `lifecycle.owner_transition`, `kill_switch.release`,
`kill_switch.cancel_all_protective`, `ml.activate_production`) need a token signed with a key whose public half is in
`config/owner_keys.yaml` (empty list = everything owner-only fails closed). Agents and generated code never see a
private key; the sandbox rejects code that imports the signing modules (tested). See docs/SECURITY.md.

## Trusted evidence only
`check(action, strategy_id, version_id, allocation_usd)` takes no evidence arguments: it reads the registry
(strategy version, a Critic VALIDATED transition for that version, ledger verification), the frozen paper enrolment
(config hash must match, forward start after validation) and the latest `forward_evidence` record written by the
paper Performance Auditor (independent prospective days, eligibility, age <= `max_forward_evidence_age_hours`).
Live allocations are journalled in the append-only `autonomy_allocations` table and counted from there;
`execute()` decides and records atomically under the mandate lock.

## Status is recomputed on every check (fail closed)
| Condition | Status |
|---|---|
| config says disabled (default) | DISABLED |
| enabled in config but no owner authorisation | DISABLED |
| mandate or risk-limits file edited after the authorisation | INVALIDATED |
| authorisation expired | EXPIRED |
| last log event is a revocation | REVOKED |
| kill switch not NORMAL, or its state cannot be read | SUSPENDED |
| config invalid (schema) | INVALIDATED |
| authorisation log fails recomputed hash verification | INVALIDATED |
| otherwise | ACTIVE |

## What each action needs
| Action | Rule |
|---|---|
| `increase_capital`, `change_risk_limits`, `enable_leverage`, `enable_short`, `expand_permissions`, `change_deployment_policy`, `withdraw_funds` | **Never autonomous**, in any status (owner-only, §26) |
| `suspend_strategy`, `retire_strategy`, `rollback`, `reduce_allocation`, `engage_kill_switch`, `paper_reallocate` | Always allowed (they only reduce risk) |
| `promote_to_live` | ACTIVE + live venue available + trusted validation record + trusted forward evidence >= `min_forward_days_per_stage` (fresh) + performance auditor OK + symbol in mandate + allocation <= stage-0 cap + total live allocation <= authorised capital + fewer than `max_live_strategies` live + (challenger) beat the champion in independent forward testing |
| `stage_up` | same evidence rules; the new allocation must fit the next stage's cap and the authorised capital |
| anything else | denied (unknown action, fail closed) |

## Not done yet (Phase 7)
- No live venue / exchange adapter exists, so `promote_to_live` is always denied.
- The lifecycle (`registry/lifecycle.py`) still lets only the OWNER move a strategy into LIVE_APPROVED / ACTIVE.
  Wiring the guard into those transitions belongs with the live execution path, together with the owner's review of
  the risk limits (`RISK_POLICY.md`).
