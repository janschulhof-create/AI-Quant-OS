# Connector Status

_Verified with real calls from the development container on 2026-12-12 at 19:45 UTC. Raw records are in
`docs/evidence/ai_engine/source_calls.txt`._

| Connector | Purpose | Auth / cost | Status (real call) | Notes |
|---|---|---|---|---|
| OpenAlex | academic works + abstracts | none; optional free key (`OPENALEX_API_KEY`, free tier only) | ✅ 200, 498 ms | Responses report `meta.cost_usd` (0.001); the free key allows 1 USD/day. No paid plan. |
| Crossref | DOIs, metadata, some abstracts | none | ✅ 200 (2 calls, 1 + 4 items) | Abstract only when the publisher deposited one. |
| arXiv | preprints | none | ✅ 200, 502 ms | ≥ 3 s between calls enforced; XML parsed with defusedxml. |
| Semantic Scholar | papers + abstracts | none; optional free key | ⚠️ HTTP 429 (anonymous rate limit) | Goes on cool-down automatically (DEGRADED) while the others are used. A free key would fix it. |
| GitHub (repo search) | open-source strategy code / ideas | unauthenticated | ✅ 200, 602 ms | Only names and descriptions are used. Repository code is never executed. |
| Claude API | runtime agents | owner key, 2/30 USD caps | ⏳ reachable (401 without a key); real calls pending in a runtime that holds the key | `aiq llm-check` verifies it. |
| SSRN, federalreserve.gov | papers / official data | — | ❌ blocked by the container's network policy | Not used. SSRN papers are still found through Crossref DOIs (10.2139/ssrn.*). |
| Binance public archive | market data | none | ✅ (PR #1/#2) via the S3 origin | Monthly archives; data ends 2026-11-30. |

## Fallback and health
- `MultiSourceSearch` tries providers in rotated order. A provider that fails gets an exponential cool-down
  (30 min × consecutive failures, capped at 8×) and is marked DEGRADED, or DOWN after 3 failures in a row. The
  remaining providers are used meanwhile, so a blocked arXiv, for example, never stops research.
- Every call, including those skipped for cool-down, is recorded in `source_calls` with: provider, query, status,
  HTTP code, item count, latency and error.
- The `connector_health` task (every 6 h) calls each provider once and updates `connector_health`. The dashboard
  shows the result.
- Config: `config/connectors/{openalex,crossref,arxiv,semantic_scholar,github}.yaml` (`status: active`).

## Honesty rules
- No response is fabricated. Tests use explicitly labelled fixture fetchers. Network calls are disabled in tests
  unless they are marked `network`.
- All external text is untrusted data and goes to the LLM only inside `<untrusted_data>` blocks with provenance.
