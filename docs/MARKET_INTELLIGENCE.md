# Market Intelligence (§6.8)

Status: merged with PR #13 (`8a45dc1`). Real end-to-end acceptance (real sources on GitHub runners, real Claude API
interpretation, scheduler, dashboard): `docs/evidence/MARKET_INTELLIGENCE_ACCEPTANCE.md`. The development container
cannot reach the sources; real collection runs on GitHub runners (CI job `intelligence`) or on a deployment host.

## Purpose and boundary

Market Intelligence collects external information (news, macro and regulatory releases, scheduled economic events,
sentiment, exchange status) and deterministic market conditions, and an LLM agent summarises them. Its outputs feed
**research context, regime analysis, risk warnings and reports only**. Nothing it produces can place or size orders,
change configuration, risk limits or agent instructions, reach secrets, or bypass the research/validation pipeline.

| Component | Module | Stored in | Nature |
|---|---|---|---|
| Source catalogue | `config/intelligence/sources.yaml` | config (versioned) | 12 free, credential-free sources |
| Collector | `aiq.intelligence.collector` | `intel_items` | observed external data + provenance |
| Market conditions | `aiq.intelligence.conditions` | `intel_conditions` | deterministic measurements on verified bars |
| Market Intelligence Agent | `aiq.intelligence.analyst` | `intel_analyses` | AI interpretation, labelled |
| API / dashboard | `aiq.api.intel`, `/api/intelligence`, page `/intelligence` | — | read-only, viewer role |

All three tables are append-only (ORM listeners + PostgreSQL triggers, migration `0006`), and the runtime DB role has
`UPDATE/DELETE` revoked on them (`infrastructure/postgres/roles.sql`).

## Provenance (every item)

`source`, `source_kind`, `category`, `url`, `title`, `summary`, `published_at` (as claimed by the publisher), `ingested_at`,
`available_at` (= earliest time this system held the item), `event_at` (scheduled events), `instruments` (keyword mapping; market-wide categories
map to BTC and ETH), `reliability` (source tier), `context` (category, source tier, regimes at ingestion, request
metadata), `fingerprint` (SHA-256 of normalised title + canonical URL), `content_hash`, `duplicate_status`
(`unique` / `near_duplicate` with `duplicate_of`; exact duplicates are counted, not stored), `pit_status`,
`injection_flags`.

## Point-in-time integrity

- The point-in-time key is `available_at`, the ingestion time, never the publisher timestamp (which can be revised or
  back-dated).
- `pit_status = point_in_time` only if the item was ingested within `pit_max_lag_hours` (6 h) of its claimed
  publication, or it is a scheduled event announced in advance. Everything else is `prospective_only`.
- Research may read intelligence only through `items_available_at(t)`, which returns items with `available_at <= t`,
  excludes duplicates and, by default, prospective-only items.
- No backfill of historical news: archives retrieved today were not available to the system at the time and would
  carry revision and hindsight bias. History therefore starts at the first real collection.
- The LLM never supplies facts: its instructions forbid knowledge from memory, every cited item id must be one it was
  given (others are dropped), and its output is stored separately as interpretation.
- Consequence: all intelligence collected now falls inside the holdout period (2025-01-01 →). It is **prospective
  research and live monitoring only**; no current research iteration or backtest consumes it. `intel_conditions`
  describe holdout-period bars and are likewise monitoring-only.

## Security of external content

- Fetching: fixed source URLs from config only, https to public hosts only (SSRF guard: private, loopback,
  link-local, CGNAT and metadata addresses, internal names and URL credentials refused, DNS answers checked),
  redirects refused, body streamed and abandoned past the byte cap, XML parsed with `defusedxml`, only `http(s)`
  links kept, per-source item cap; failures recorded in `connector_health` with cooldown.
- Connection pinned to the verified address when no egress proxy is used (DNS-rebinding protection).
- Claims: every AI key event is checked against the text of the items it cites (numbers must occur there, content
  words must overlap); unsupported events are withheld and shown as such; numbers in the summary without a source
  are listed.
- Agent input: items are selected round-robin across sources (newest first within a source), so one source cannot
  crowd out the others.
- Prompt injection: items go to the agent as `UntrustedContent` blocks; `INJECTION_PATTERNS` matches are stored in
  `injection_flags` and shown on the dashboard. The agent has no tools and its output must validate against the
  `IntelAssessment` schema.
- The tool gateway hard-denies trading, configuration, auth, user and owner actions to every runtime agent.
- Dashboard: external links are rendered only for `http(s)` URLs with `rel="noopener noreferrer nofollow"`; text is
  rendered as text (React escaping), never as HTML.

## Cost

One bounded cheap-tier call per `intel_analyze` run (every 6 h), `max_tokens` 2500, per-agent daily budget 60 000
tokens, all counted against the unchanged 2 USD/day and 30 USD/month caps. Collection and conditions use no LLM.
The agent is skipped when there are no new items or the LLM is disabled.

## Operation

```
uv run aiq intel collect [--source ID]   # fetch all (or one) sources
uv run aiq intel conditions              # deterministic conditions from verified local bars
uv run aiq intel analyze                 # one LLM assessment (budget-gated)
uv run aiq intel status                  # the same view the dashboard shows
```

Scheduled tasks (`config/schedules/default.yaml`): `intel_collect` hourly, `intel_conditions` hourly,
`intel_analyze` every 6 hours.

## Verification and limitations

- Unit tests (`tests/unit/test_market_intelligence.py`, labelled synthetic fixtures): parsers, fingerprint and
  near-duplicate detection, PIT classification and accessor, injection flags, append-only, agent citation filtering,
  API view and RBAC.
- `aiq intel conditions` was run on the real local BTC/ETH archive data (data ends 2026-11-30, so a freshness warning
  is raised).
- Real collection is not possible from the development container (hosts refused by its egress proxy). It is
  verified on GitHub runners (CI job `intelligence`): three runs, 11–12 of 12 sources OK, 250–255 items each; GDELT
  rate-limits repeated calls (HTTP 429). Real Claude API interpretation of a real collection: 5 runs, claude-haiku-5-5,
  0.049 USD in total (`docs/evidence/MARKET_INTELLIGENCE_ACCEPTANCE.md`).
- No strategy consumes intelligence yet; adding one requires prospective forward validation, since no point-in-time
  history exists before collection started.
