# AI Research Engine — evidence (development container, 2026-12-12)

This file records what was **actually executed** in the development container, which has **no Anthropic key**.

Real Claude API runs (seven AI research runs on 2026-12-12, 20:01–22:00 UTC, made with the owner's key in a
separate session) are recorded in `docs/evidence/REAL_AI_AUTONOMY_EVIDENCE.md`. No claim in this file depends on
real LLM output.

## 1. Real connector calls (✅ real)
`docs/evidence/ai_engine/source_calls.txt` contains the rows of `source_calls` and `connector_health` written by
`MultiSourceSearch` at 19:45 UTC:

| Connector | Result |
|---|---|
| OpenAlex | 200, 498 ms |
| Crossref | 200 (1 and 4 items) |
| arXiv | 200, 502 ms |
| GitHub | 200, 602 ms |
| Semantic Scholar | HTTP 429 (anonymous rate limit), marked DEGRADED and put on cool-down |

The search for "cryptocurrency volatility timing" returned 4 real works with DOIs, for example
https://doi.org/10.2139/ssrn.4617739 and https://doi.org/10.29201/pe-ipn.v20i41.183.

## 2. Sandbox isolation (✅ real)
`docs/evidence/ai_engine/sandbox_isolation.txt` records the following. The strategy code in this check is
hand-written test fixture code, and the data is SYNTHETIC.

- The worker process runs as user `nobody`, under `python -I -S`, and its network probe reports
  `network blocked (OSError)`.
- Isolation recorded: process, empty environment, rlimits, dropped to nobody, network namespace, static check.
- The clean fixture passes the look-ahead check.
- A fixture that uses `shift(-1)` fails the look-ahead check with 2 violations.

## 3. Runtime without a key (✅ real, dev Postgres with real data)
- `docs/evidence/ai_engine/ai_run_no_key.txt`: `aiq ai-run` recorded AI run 1 as `PAUSED`, because the API was
  unavailable. Spend was 0 USD, and the caps stayed at 2 and 30 USD. Deterministic research was not affected.
  (That run's reason text came from before the state was split into `PAUSED_NO_CREDENTIAL`.)
- `docs/evidence/ai_engine/llm_check_no_key.txt`: `aiq llm-check` reports the credential as `missing` and lists no
  usage.

## 4. Simulated end-to-end pipeline (🧪 SIMULATED LLM, synthetic data)
`tests/integration/test_ai_engine.py` (6 tests) stands in for Claude with scripted, schema-valid responses. It
verifies the following:

- **Full pipeline.** The stages run in order: directions, then a literature call (fixture fetcher through the real
  `MultiSourceSearch` code), then a hypothesis registered through the audited tool gateway, then a design. The
  first code attempt contains a look-ahead bug and the sandbox rejects it. The second attempt is escalated from
  Sonnet to Opus and passes. A dev-only optimisation follows, then shared validation (ledger entries `grid_dev`,
  `oos_validation`, `critic_verdict` with `dsr_contexts.validation_reuse`), then the Critic, then memory with
  provenance. The holdout is accessed 0 times and the ledger verifies.
- **Pause and resume.** With the API unavailable, the AI run is `PAUSED` while deterministic cycles still run.
  When the API returns, the next run is `DONE`, and the events show `PAUSED_DISABLED` followed by `ACTIVE`.
- **Interruption.** A crash during the optimisation step is retried, and the code is not developed or paid for
  again.
- **Grammar extension.** An extension is `PROPOSED`, then the owner adopts it, which is ledgered as
  `grammar_extension_decision`. Generalisation then runs on ETHUSDT.
- **No repeats.** A repeated hypothesis is skipped as a duplicate, and no new design is made for it.
- **Unchanged rules.** Validation thresholds and risk limits are identical to `origin/main`.

## 5. Budget and credential safety (🧪 tests)
- **Atomic reservations.** 20 concurrent calls each had a worst case of 0.16 USD or more. At most 12 were in
  flight under the 2 USD cap; the rest were refused before sending (`test_concurrent_reservations_*`).
- **Pause triggers.** Budget pause with resume the next UTC day, monthly cap, provider outage with probe-based
  resume, and auth error with no retry storm.
- **Credential handling.** `.env` loading without override, `*_FILE` secrets, redaction of messages, arguments and
  tracebacks, a repository secret scan with 0 hits, the kill switch, and pick-up of a key added at runtime.

## 6. Test suite
`uv run pytest` with PostgreSQL gives **155 passed, 2 skipped**. The 2 skipped tests are the opt-in real-API tests,
which run only when a key is present. `ruff check` passes.
