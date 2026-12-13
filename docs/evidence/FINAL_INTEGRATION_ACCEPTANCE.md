# Final integration acceptance and merge readiness — PR #12

Date: 2026-12-13.
- Branch `claude/project-thread-em1245` → `main`.
- Base: `main` at `af358ab`, unchanged since the integration started (verified with `git fetch` on 2026-12-13).
- PR #12 **supersedes PRs #7, #8, #9, #10 and #11**. All five are merged into it in the owner's order (#7, #8, #10, #9, #11), with corrections on top.

Status legend:
- **real**: verified against real external systems or real data;
- **CI**: verified on GitHub-hosted runners;
- **test**: automated tests with mocks or synthetic data;
- **open**: not yet verified.

## 1. Tested commit and results

| Check | Commit | Where | Result |
|---|---|---|---|
| Full suite, PostgreSQL 16, real Binance data | `c6c9131` | development container | **396 passed, 2 skipped** (the 2 opt-in paid Claude API tests), 333 s |
| CI `lint` (ruff, bandit -ll) | `c6c9131` | GitHub Actions run 49105526385 | success |
| CI `security` (secret scan, pip-audit on the locked export) | `c6c9131` | run 49105526385 | success |
| CI `docker` (image build, Compose start with postgres + migrate + orchestrator + dashboard, `--wait` on health checks, `aiq db current`, `aiq health --orchestrator`, `/healthz`, live refusal) | `c6c9131` | run 49105526385 | **success** (first Docker build of this project; it was blocked in the dev container) |
| CI `tests` (lock install, `aiq data-build`, migrations on an empty PostgreSQL, full suite, live-impossible tests) | `0dcd57c` | run 49104684279 | 379 passed, 1 failed (an assertion that `owner_keys.yaml` is empty; fixed in `c6c9131` after the owner registered `owner-1`), 2 skipped |
| CI `tests` | `c6c9131` | run 49105526385 | **396 passed, 2 skipped** (PostgreSQL 16 service, real data, migrations on an empty database) |
| CI `market-data` (informational) | `c6c9131` | run 49105526385 | success: Binance public REST 6/6 series fresh and valid, Coinbase reference within 0.06 % (**real**) |

The final merge candidate is the commit at the head of PR #12 when the owner approves. Any later commit needs green
required checks again.

## 2. Integration verification: nothing from PRs #7–#11 lost

- Every file present in the head of PRs #7–#11 exists in PR #12. The only exception is `reports/ml/ml_study_20261212T222441Z.json`, a generated report removed on purpose: it held local paths, and the study is reproducible with `aiq ml study`.
- Tests whose names no longer exist were replaced on purpose:

| Original test (PR) | Replacement | Reason |
|---|---|---|
| `test_pending_submit_after_crash_is_sent_or_expired` (#8) | NOT_SENT recovery tests in `test_execution_hardening.py` | crash policy changed in the PR #8 review: never retransmit, void the client id |
| `test_cancel_and_halt_cancels_unsent_orders_and_stops_without_a_new_bar` (#8) | `..._keeps_stops_...` in `test_paper_hardening.py` | owner decision 2026-12-13: CANCEL_AND_HALT keeps protective stops |
| ML registry test (#9) | 31 tests in `test_ml_baselines.py` | registry rewritten (owner-signed production activation, tamper detection) |
| 6 autonomy tests (#11) | 35 tests in `test_autonomy_mode.py` | owner auth moved from labels to Ed25519 tokens; mandate binding |

- Review findings for each PR, and how they were corrected, are in `docs/evidence/INTEGRATED_SYSTEM_ACCEPTANCE.md` (correctness, security, statistical and operational). All are resolved there, with tests. This acceptance round adds:
  - owner key-set pinning, rotation and recovery (section 5);
  - the market-data integrity gate (section 6);
  - a CI-found bug: tests inherited `AIQ_LLM_ENABLED` from the environment (fixed in `tests/conftest.py`);
  - a Compose bug: the dashboard crashed on a read-only filesystem (fixed in `research/loop.py`, mounts made read-only).

## 3. Claude API recovery and genuine autonomous research (real)

The scratch database `aiq_real` ran the unchanged code with one scheduling overlay: the AI cycle every 20 min instead of 3 h, for a short observation window. Budget caps, validation thresholds and the holdout were unchanged.

| Requirement | Result | Evidence |
|---|---|---|
| Automatic billing recovery | **real** | Billing failure 08:42 UTC → `PAUSED_BILLING`. After the top-up, the 11:18 UTC free probe → ACTIVE. The next real call succeeded with no manual restart. Tests: `test_billing_pause_recovers_automatically_after_top_up`. |
| Real connector calls | **real** | Source calls across the run: OpenAlex 13 ok; GitHub 10 ok; arXiv 2 ok, 1 error; Crossref 2 ok, 1 error; Semantic Scholar 3 errors (no free key) with cool-downs recorded. |
| New hypotheses | **real** | Run 1 IDLE (reasoned: no failure evidence). Run 2: 3 hypotheses (trailing-ATR exit, vol-targeted sizing, Donchian). Run 3: 3 hypotheses. Run 4: 1 hypothesis, development skipped because the daily AI strategy budget was reached (research budget enforced). |
| Strategy development beyond the grammar | **real** | Run 3 developed 2 **code** strategies outside the grammar: a liquidity-adjusted vol-target sizing feature (Amihud ratio) and a tail-adaptive ATR stop. |
| Sandbox execution and backtesting | **real** | Isolation recorded per attempt: process, empty env, rlimits, dropped to `nobody`, network namespace, probe "network blocked". Evaluated on BTC/ETH 1h/4h/1d. |
| Independent criticism and statistical validation | **real** | The Critic (Opus) **vetoed** `ai:3:1` (implementation did not match the hypothesis). `ai:3:0` and its generalisations were evaluated through the unchanged gates: **REJECTED**, so the output is NO TRADE. |
| Automatic experimental component adoption | **real** | `ext:c0c264252a5330b2` ADOPTED into `experimental_research` with all 10 checks true. No lifecycle, paper, risk or deployment effect. |
| Automatic scheduling of subsequent cycles | **real** | Scheduler-created `ai_research_cycle` tasks at 11:17, 11:20, 11:40 and 12:00 UTC (4 runs, all SUCCEEDED), with no manual start. Default config: every 3 h. |
| Correct API cost accounting | **real** | 23 successful calls, **0.7104 USD**. Recomputing tokens × configured list prices matches every model to 6 decimals (Opus 0.342336, Sonnet 0.347646, Haiku 0.020411). The Anthropic console invoice was not accessible to compare. |
| Atomic budget enforcement | **test** | Reservation-based caps under concurrency (`test_llm_gateway.py`, PostgreSQL concurrency tests). Real spend stayed far below the 2 USD/day cap. A real cap exhaustion was not provoked, so as not to spend the budget. |

Evidence: `docs/evidence/final_acceptance/real_ai_run_20261213.txt` (database export, no request ids) and
`schedule_overlay.diff`. The orchestrator was stopped with SIGTERM at 12:04 UTC.
Limits were unchanged (2 USD/day, 30 USD/month). No automatic credit purchase is configured by the platform. Holdout access ledger: 0 rows.

## 4. GitHub Actions CI

- `.github/workflows/ci.yml` uses `permissions: contents: read`, `persist-credentials: false`, GitHub-owned actions only, and pinned tool versions. It needs no secrets; the Anthropic key is not used.
- Required checks proposed for `main`: `lint`, `tests`, `security`, `docker`. `market-data` is informational.
- `.github/workflows/real-api.yml` runs paid API tests: manual only (`workflow_dispatch` with `confirm: PAID`), environment `paid-api` (the owner can add a required reviewer), secret `AIQ_ANTHROPIC_API_KEY`, and the platform budget caps apply.
- **Branch protection could not be enabled from here.** The GitHub proxy of this environment refuses settings writes (HTTP 403). The owner enables it at Settings → Branches → Add rule `main` → "Require status checks to pass" → `lint`, `tests`, `security`, `docker`, and disallows force pushes.
- The repository is **public**. All evidence in it must stay free of secrets (section 7).

## 5. Owner authorisation security audit (Ed25519)

| Item | Finding | Status |
|---|---|---|
| Secure key generation | `Ed25519PrivateKey.generate()` (OS CSPRNG), file 0600, `O_EXCL` (never overwrites), refuses repo and data paths | test |
| Private-key isolation | Platform holds public keys only. No runtime module, agent or sandbox references signing (`test_runtime_code_never_references_a_private_key_path`). Sandbox: empty env, no network, user `nobody`. | test |
| Passphrase protection | **was missing** → added `keygen --encrypt`, `protect`, interactive passphrase only | test (added) |
| Public-key registration | `owner-1` (fingerprint `ab165d75991d9554`) registered after the owner confirmed it on a decision card. The key was generated on the owner's laptop and never left it. | done |
| Expiry / lifetime cap | expiry checked, max 7 days, clock skew 5 min | test |
| Scope restriction | exact canonical scope match; action bound in the payload | test |
| Replay / single use | nonce primary key in append-only table; consumed in the caller's transaction | test |
| Concurrent use | 8 threads, one token → exactly one success (`test_concurrent_use_of_one_token_succeeds_exactly_once`) | test |
| Revocation | `revoked: true` is immediate, without a signature (privilege reduction). Un-revoking needs a signed rotation. | test (added) |
| Unauthorised key replacement | **was a gap** (whoever edits `owner_keys.yaml` controls owner actions) → key-set pinning (migration `0004`): a changed key set disables all owner actions until a `keys.rotate` token signed by a pinned key is presented | test (added) |
| Rotation and recovery | signed rotation; server-side recovery only after 72 h (owner actions disabled meanwhile, delay cannot be shortened) | test (added) |
| Mandate / risk-policy binding | autonomy tokens bind `binding_hash` (mandate + risk-policy hashes); any change invalidates permissions | test (`test_autonomy_mode.py`) |

Residual risks are in `docs/OWNER_KEY_SECURITY_GUIDE.md` §8 (Czech): a compromised owner computer together with the passphrase, or full root on the server. Config is now mounted read-only into the containers.

## 6. Production data connectivity

See `docs/MARKET_DATA_PROVIDERS.md`.
- Primary: Binance public REST, with no credentials (**real, verified from CI**, 6/6 series fresh).
- Fallback: checksum-verified daily archives (**real**). 1d is fresh; 1h/4h are stale, which gives NO TRADE.
- Reference cross-check: Coinbase public candles (**real**, maximum deviation 0.06 %).
- An integrity gate covers missing bars, stale data, duplicates, unexpected timestamps, outages, inconsistent prices and incomplete datasets. Failing data means NO TRADE (`test_market_data_integrity.py`, 16 tests).
- Open: the same check on the owner's VPS.

## 7. Sensitive-information review

- `aiq secret-scan` on the tree: 0 hits (287 files). CI secret scan: green.
- A history search (`git log -p --all`) for Anthropic key patterns (`sk-ant-…`) found **0** matches.
- The history contains **provider request identifiers** (`req_…`, `msg_…`, about 125 occurrences) in evidence committed with PR #7 before redaction.
  - These are Anthropic request/message ids. They are not credentials and grant no access.
  - They are redacted in the current tree (`scripts/export_ai_evidence.py`, `test_evidence_redaction.py`).
- Scratch paths (`/tmp/...`, `<home>/...`) remain in two evidence files. They expose no user-identifying path.
- **Squash merging does not remove anything from the history of PR #12 or of PRs #7–#11.** Their commits stay reachable on GitHub as long as those branches and PR refs exist. Removing them would need a history rewrite plus GitHub support. That is not recommended, because no secret was found.

## 8. Merge readiness

| Item | Status |
|---|---|
| Tested commit | `c6c9131` (code). Full suite local and CI: 396 passed, 2 skipped; all CI jobs green |
| Docker build | success on GitHub runner |
| PostgreSQL + migrations | 0001→0004 on an empty database (CI); legacy-stamp, concurrency and no-drift tests |
| API recovery | real (section 3) |
| Security audit | section 5; two gaps found and fixed (key replacement, unencrypted key) |
| **Live trading** | **disabled**: no live venue (`live_venue_available: false`), `AIQ_LIVE_TRADING_ENABLED=false`, live environment refused, Full Autonomy Mode `disabled`, mandate 0 USD (`test_live_execution_is_impossible`, `test_live_mode_fails_closed`) |
| Supersedes #7–#11 | yes; after the merge, #7–#11 can be closed without merging (owner action) |

**Recommendation:** once the owner has enabled the required checks and they are green on the head commit, **squash merge PR #12**. Do not merge before that. Do not merge or close any PR without the owner's authorisation.

**Remaining limitations:**
- not deployed to the owner's server;
- REST data not yet verified on the VPS;
- Telegram, FastAPI/Next.js dashboard, RBAC, Market Intelligence Agent not implemented;
- no strategy has passed validation (system output: NO TRADE);
- the real budget-cap exhaustion path is verified by tests only.

## 9. CI result on the final code commit

- GitHub Actions run 49105526385 on `c6c9131c` passed all jobs:
  - `lint`, `security`, `docker`, `market-data`: success;
  - `tests`: success, **396 passed, 2 skipped** in 284.72 s.
- The local run on the same commit had the same counts.
- The commit after `c6c9131` changes documentation and evidence only (this file, matrix, TEST_REPORT, PROGRESS, runbook, provider doc). Its CI run must also be green before the merge.
