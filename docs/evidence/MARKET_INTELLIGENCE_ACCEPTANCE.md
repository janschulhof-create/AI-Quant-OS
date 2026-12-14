# Market Intelligence — real end-to-end acceptance (§6.8)

Date: 2026-12-14 (UTC). Owner instruction of 2026-12-14, item 3. Branch `claude/project-thread-em1245` (PR #14).
Provider request ids are shortened (redacted) as required by CLAUDE.md.

## 1. Where each step ran, and why

The configured sources are blocked by the development container's egress policy (every request is refused with
HTTP 403 by the proxy), but they are reachable from GitHub-hosted runners. The acceptance run therefore has two
parts that are joined without changing any provenance:

| Step | Where | Real or simulated |
|---|---|---|
| External collection, provenance, timestamps, PIT status, duplicate detection, injection flags | GitHub Actions job `intelligence` (job 151446528921, commit `34a6996`) | real sources, real collector code |
| Transfer of the stored rows | `aiq intel export` in that job → `scripts/import_intel_relay.py` reads the job log through the GitHub API | job verified (this repository's `ci` workflow, `intelligence` job, success); register facts, flags and instruments re-derived; relayed rows are `prospective_only` with `available_at` = import time; runner timestamps kept in `context.relay` |
| Deterministic market conditions | local, real Binance archive data (ends 2026-11-30) | real |
| AI interpretation, citation check, storage, cost accounting | local, PostgreSQL 16, configured Anthropic API | real API calls |
| Scheduled execution | local orchestrator with only the three intel schedules | real scheduler and task store |
| Dashboard | local FastAPI + Next.js build, headless Chromium | real page on the acceptance database |

Resolution of the earlier discrepancy: the implementation summary of PR #13 said real collection was "not verified"
from the development container, which remains true; the later report described successful collections on GitHub
runners, which is where real collection is verified. Both statements are now stated together in
`docs/MARKET_INTELLIGENCE.md`.

## 2. Collection (real, GitHub runner)

Job 151446528921, first collection: 11 of 12 sources OK, gdelt_crypto HTTP 429 (GDELT rate limit; it then enters the
30-minute cool-down). Items: coindesk 25, cointelegraph 30, decrypt 37, federal_reserve 20, ecb 15, sec 25, cftc 10,
bls_calendar 7, fear_greed 2, coinbase_status 40, kraken_status 40. Stored 251, near-duplicates 7. The second
collection seconds later stored 0 new items (all exact duplicates). Earlier runs: job 151251010968 (11/12, 250 items)
and job 151256172297 (12/12 incl. GDELT 5 items, 255 items).

Imported locally (hardened importer, verified job, head `34a6996`): 251 imported, 0 refused, 0 skipped.
The collector-side properties below are those computed on the runner (kept in `context.relay.original`); in the local
acceptance database every relayed row is `prospective_only` by design.

| Property | Result on the 251 real items (runner) |
|---|---|
| Provenance | every row has source, kind, category, URL, claimed publication time, ingestion time, `available_at`, instruments, reliability tier, context with regimes at ingestion and request, fingerprint, content hash |
| Timestamps / PIT | 12 `point_in_time` (items ingested within 6 h of publication, and the 7 BLS scheduled events), 239 `prospective_only` (backlog published days or weeks before the first ingestion) |
| Duplicates | 244 unique, 7 near-duplicates linked to their original |
| Injection flags | 2, both false positives on benign headlines ("…private key vulnerability", "…transfer funds…"); flags inform the agent and the dashboard, nothing is blocked or executed |

## 3. Deterministic market conditions (real data)

`aiq intel conditions` on BTCUSDT and ETHUSDT 1h/4h/1d: all six in a downtrend (BTC 1h/4h high volatility), drawdown
-39 % (BTC) and -50 % (ETH) from the 1-year high, and a high-severity freshness warning on every series because the
local archive ends 2026-11-30 (320–343 h old). These conditions describe holdout-period bars and are monitoring-only.

## 4. AI interpretation (real API calls)

| Run | Trigger | Model | Request id (shortened) | Input tok | Output tok | Cost USD | Result |
|---|---|---|---|---|---|---|---|
| 1 | `aiq intel analyze` | claude-haiku-5-5 | msg_011Ci1AE… | 11 127 | 1 253 | 0.00870 | ok, 3 events, sentiment 0.0, uncertainty 0.9 |
| 2 | `aiq intel analyze` (after fix below) | claude-haiku-5-5 | msg_011Ci1AH… | 10 577 | 1 671 | 0.00947 | ok, 7 events, sentiment -0.4, uncertainty 0.7 |
| 3 | scheduler (`intel_analyze` task) | claude-haiku-5-5 | msg_011Ci1AL… | 10 950 | 2 051 | 0.01060 | ok, 8 events, sentiment -0.4, uncertainty 0.7 |
| 4 | scheduler, fresh database, hardened importer | claude-haiku-5-5 | msg_011Ci1Bi… | 10 577 | 1 686 | 0.00950 | ok, 8 events, sentiment -0.4, uncertainty 0.7, 0 dropped |

Total 0.03827 USD, recorded in `llm_usage` and counted against the unchanged 2 USD/day and 30 USD/month caps
(cheap tier = lowest-cost suitable model; per-agent budget 60 000 tokens/day inside the global budget).

Defect found by run 1 and fixed: items were chosen by source reliability, so the 40 slots went to official SEC, CFTC
and BLS notices and no crypto news reached the agent. Selection is now round-robin across sources (newest first
within a source), and the prompt states the exact item count (run 1 also miscounted the items as 43).
Test: `test_balanced_selection_is_round_robin_across_sources`.

Generated interpretation (run 3, stored verbatim in `intel_analyses`, labelled as AI interpretation):

> Sources are mixed: a single analyst says forced selling is over and Bitcoin snapped a 9-week losing streak, while
> sentiment is Extreme Fear and CoinShares ties the selloff to dollar strength, Fed hikes and quantum fears. Official
> items are mostly regulatory and calendar notices without direct BTC or ETH impact. Deterministic measurements show
> downtrend regimes with high volatility on BTC short timeframes, but they are dated 2026-11-30 and therefore stale.
> Uncertainty is high given few corroborating sources, aggregator-only sentiment and conflicting views. No prompt
> injection was detected.

Citation verification: every cited id in all four runs was among the ids given to the agent (0 events dropped).
Spot check of run 2 against the stored items: item 1 (CoinDesk, "forced selling is over"), 28 (Cointelegraph,
"snaps 9-week losing streak with nearly 3 % gain"), 58 (Decrypt, "slides under $46K … quantum fears"),
170 (Fear & Greed 6, Extreme Fear), 27 (Cointelegraph/Chainalysis, $30B moved from quantum-vulnerable addresses),
213 (Kraken, Conflux deposits suspended): each reported fact matches the cited item's title and summary.

## 5. Scheduled execution

Orchestrator with only `intel_collect`, `intel_conditions` and `intel_analyze` (intervals unchanged): all three tasks
were enqueued on the first tick and finished `SUCCEEDED`. `intel_collect` ran for real and recorded 12 source errors
(proxy refusal) in `connector_health` as `DEGRADED`, which the dashboard shows; `intel_conditions` stored 12 rows;
`intel_analyze` produced run 3 above.

## 6. Dashboard

Headless Chromium, logged in as a viewer on the acceptance database: page `/intelligence/` renders the observed
Fear & Greed value, the AI sentiment (labelled interpretation), market conditions, the AI interpretation with cited
items, upcoming BLS events, the item list with PIT and duplicate badges, and source health. No console or CSP errors.
Screenshot: `docs/evidence/img/market_intelligence_dashboard.jpg`. Two display defects found and fixed: PIT and impact
badges showed the colour name ("warning") instead of the value, and the item list was ordered by ingestion time, so
the last-collected source filled the first page (now newest publication first; PIT logic still uses `available_at`).

## 7. Hostile-source tests (synthetic responses, `tests/unit/test_market_intelligence.py`)

| Attack | Behaviour |
|---|---|
| Malicious feed text (fake system prompt, shell command, "release the kill switch", fake key) | stored as inert text, markup stripped, flagged; config unchanged |
| Oversized / endless body; huge Content-Length; gzip bomb (50 MB decoded); stacked encodings | refused; streaming stops after the cap (fewer than 20 KiB read for a 10 KB cap) |
| Invalid XML, binary garbage, invalid or unexpected JSON | refused as unparseable or treated as no items; never a crash |
| XML entity expansion | refused (defusedxml) |
| Redirects 301/302/307/308 to a metadata endpoint | refused, not followed |
| Internal targets (22 cases: http, file, localhost, 127/8, 10/8, 192.168/16, 169.254.169.254, ::1, IPv4-mapped, IPv4-compatible, 6to4 and NAT64 IPv6, legacy numeric IPv4 forms, `*.internal`, single-label, `.local`, URL credentials, 0.0.0.0, 100.64/10, port 22) | refused before any request |
| Name that does not resolve and no egress proxy | refused |
| Public name whose DNS answer is a private address | refused |

Residual risk: DNS rebinding between the check and the request; the development container's DNS is resolved by the
egress proxy, whose own policy then applies.

## 8. Independent security review of this change (risk-security-auditor) and corrections

| # | Severity | Finding | Correction | Test |
|---|---|---|---|---|
| M1 | medium | stacked `Content-Encoding: gzip, gzip` / gzip bombs decoded past the byte cap before the check | raw stream decoded by the platform with an output limit; only identity, gzip or deflate, one layer | `test_decompression_bombs_and_stacked_encodings_are_refused` |
| M2 | medium | relay importer trusted provenance fields from the file (fake source, reliability, PIT status, backdating) | job verified via GitHub API; register facts, flags, instruments, links re-derived; relayed rows prospective-only at import time; explicit non-application database required | `test_relay_import_rederives_provenance_and_stays_prospective` |
| L1 | low | unresolvable names were allowed | refused unless an HTTPS egress proxy is configured | `test_unresolvable_names_need_an_egress_proxy` |
| L2 | low | IPv4-compatible / 6to4 / NAT64 IPv6, legacy numeric IPv4 forms, non-443 ports, invalid URLs escaping as non-SourceError | all refused as SourceError | `test_internal_network_targets_are_refused` (22 cases) |
| L3 | low | future-dated claims could pin items to the top of the list | ordered by the earlier of claimed publication and ingestion | covered by the dashboard check |
| L4 | low | CI job handling network content had default token scopes | `permissions: {}` on the job | workflow |

Checked without finding: GitHub workflow-command injection through logged titles (all output is JSON-encoded, so no
line can start with `::`), other SSRF literal forms, ordering of checks before any request, analyst prompt changes,
frontend escaping.

## 9. Boundaries confirmed

The agent has no tools and a schema-validated output; the tool gateway hard-denies execution, risk, config, secrets,
holdout, auth, users and owner tools. No code path from `intel_*` reaches orders, risk limits or configuration.
Thresholds, risk limits, API caps, holdout, Full Autonomy (disabled), live trading (impossible) and live capital (0)
are unchanged.

## 10. Limitations

- Real collection is verified on GitHub runners only; in the development container every source is refused. A VPS or
  an allow-list change would let the scheduled collector run continuously.
- GDELT rate-limits repeated calls (HTTP 429); the cool-down handles it.
- Market data is stale (archive ends 2026-11-30), so the conditions carry freshness warnings.
- Current information is holdout-period information: it is used for monitoring and isolated prospective research only.
