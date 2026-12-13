# REAL AI AUTONOMY EVIDENCE — genuine Claude API research cycles

_Recorded 2026-12-12, 19:59–22:00 UTC, in the project's cloud environment "AI-Quant-OS" with the owner's key
(`AIQ_ANTHROPIC_API_KEY`, fingerprint `392f44f1`; the key itself appears nowhere in this repository or its logs).
Every number below is copied from the platform database (`docs/evidence/real_llm/db_export.json`, produced by
`scripts/export_ai_evidence.py`) or from the raw logs in `docs/evidence/real_llm/`. Nothing in this file is
simulated. Where a capability was only tested with a scripted provider, it says so._

## 1. Verdict

| Question | Answer |
|---|---|
| Real Claude API calls? | **Yes.** 36 rows in `llm_usage`: 32 billed calls (`ok` or `fatal_error`), 31 of them with Anthropic message and request ids (row 4 predates the fix that keeps ids of invalid replies), models `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`. |
| At least three genuine AI research cycles? | **Yes: seven research cycles completed** (AI runs 2–8), but only **two** went through the full development and validation pipeline (see 1a). Run 2 was started by `aiq ai-run`; runs 3–8 were started by the orchestrator's scheduler with no prompt from anyone. Run 1 crashed on a bug, which was fixed (section 8). |
| Strategies beyond the finite grammar? | **Yes, two:** `ai:7:0` (ATR(14)/ATR(100) ratio percentile-rank gate, new feature) and `ai:8:0` (volatility-ratio squeeze with MA-cluster spread, new feature). Both were coded by Claude, passed the sandbox and the look-ahead check, were optimised on development data, validated and reviewed. Both **REJECTED**. |
| Any strategy approved? | **No.** System output: **NO TRADE**. Research continued after every NO TRADE (section 7). |
| Total API cost | **0.70 USD** computed from token counts and the configured list prices in `config/agents/llm.yaml` (not an Anthropic invoice). Daily cap 2 USD, monthly 30 USD, unchanged. |
| Holdout (2025-01-01 →) accessed? | **No.** `holdout_access_ledger` has 0 rows; the sandbox only receives bars up to the end of the validation split. |
| Validation thresholds / risk limits changed? | **No.** `git diff origin/main -- config` is empty. |

### 1a. Completed cycles vs full pipeline completions (added 2026-12-13, owner review)

A *research cycle* is one AI run that reached `DONE` (directions, literature, hypotheses, designs). A *full pipeline
completion* is a design that went through code generation, sandbox, look-ahead check, optimisation on development
data, validation and the Critic, and ended with a verdict. Counts from `db_export.json`:

| Stage | Count | Runs / ids |
|---|---|---|
| AI runs started | 8 | 1–8 |
| Research cycles completed (`DONE`) | 7 | 2–8 (run 1 FAILED, defect 1) |
| Cycles that produced hypotheses | 5 | 2, 3, 6, 7, 8 (runs 4, 5: 0 hypotheses; source errors / no new direction) |
| Designs | 8 (+3 skipped) | 6 grammar designs, 2 code designs; run 6: 3 skipped by the daily AI strategy budget |
| **Full pipeline completions (code → … → Critic verdict)** | **2** | `ai:7:0` EVALUATED/REJECTED, `ai:8:0` CRITIC_VETO/REJECTED |
| Grammar designs handed to the deterministic queue | 6 | evaluated in later deterministic cycles (21 queued, 3 evaluated, all REJECTED) |
| Deterministic research cycles finalised | 1 | cycle 1: 6 candidates, all REJECTED → NO TRADE |

### 1b. Citation verification (added 2026-12-13)
`scripts/verify_citations.py` re-resolved every source cited by an AI strategy against the public registries and
compared titles (`real_llm/citation_verification.json`): **3 genuine** (Crossref: 10.58567/fel05020002,
10.2139/ssrn.2321140; OpenAlex: W1486602986; titles match), **0 not found, 0 title mismatches**, **6 unverified**
(GitHub repositories: the anonymous GitHub API refused the re-check from this environment; all six were returned
by successful GitHub search calls during the runs, `source_calls` status `ok`). No citation was invented by the
model: every cited URL is one of the sources retrieved in its run (`ai_research_runs.sources`) for a query recorded
in `source_calls`.

### 1c. Redaction (added 2026-12-13)
Anthropic request and message ids were replaced by stable hashes (`req_redacted_<sha8>`, `msg_redacted_<sha8>`) and
container home paths by `<repo>`/`<home>` in all committed evidence; `scripts/export_ai_evidence.py` now redacts on
export and `tests/security/test_evidence_redaction.py` keeps it that way. No credential was ever present (credential
source names and non-reversible 8-hex fingerprints only). The original ids remain in the history of the PR #7 branch;
a squash merge of the integration PR keeps them out of `main`.

## 2. Setup actually used
- Code: branch `claude/project-thread-iwjvrg` on top of `main` at `ddfc96d`. Fixes made during the run are listed in
  section 8; the orchestrator was restarted three times to load them (`orchestrator_restarts.txt`).
- Database: local PostgreSQL 16 (`aiq` database). Market data: real Binance public archives (S3 origin), BTCUSDT and
  ETHUSDT, 1d built first (3393 rows, 0 missing bars), 1h/4h built by the scheduled `data_refresh` task.
- Real-API smoke tests: `AIQ_RUN_REAL_LLM_TESTS=1 uv run pytest -o addopts="" tests/real` → 2 passed (run three
  times, before and after the provider change). `aiq llm-check` → `ACTIVE`, one Haiku call.
- **Accelerated schedule (declared deviation).** To observe several autonomous cycles in one evening, the orchestrator
  ran with `AIQ_CONFIG_DIR` pointing to a copy of `config/` that differs in exactly two operational values
  (`accelerated_schedule.diff`): `ai_research_cycle` every 1200 s instead of 10800 s, and `max_runs_per_day` 12
  instead of 6. Cost caps, validation thresholds, risk limits and agent permissions were the committed files.

## 3. AI research runs (from `ai_research_runs`)
| Run | Started (UTC) | Finished | Status | Directions | Sources used | Source errors/skips | Hypotheses | Designs |
|---|---|---|---|---|---|---|---|---|
| 1 | 2026-12-12 20:01:42 | 20:10:23 | FAILED | – | – | – | – | – |
| 2 | 2026-12-12 20:10:23 | 20:11:27 | DONE | 3 | 8 | 14 | 3 | ai:2:0: grammar, ai:2:1: grammar |
| 3 | 2026-12-12 20:20:06 | 20:21:33 | DONE | 3 | 8 | 8 | 2 | ai:3:0: grammar, ai:3:1: grammar |
| 4 | 2026-12-12 20:21:46 | 20:21:56 | DONE | 3 | 1 | 16 | 0 | – |
| 5 | 2026-12-12 20:40:03 | 20:40:31 | DONE | 3 | 8 | 2 | 0 | – |
| 6 | 2026-12-12 21:00:04 | 21:00:33 | DONE | 3 | 8 | 2 | 3 | ai:6:0: daily AI strategy budget reached, ai:6:1: daily AI strategy budget reached |
| 7 | 2026-12-12 21:20:03 | 21:22:06 | DONE | 3 | 8 | 2 | 3 | ai:7:0: already designed, ai:7:1: grammar |
| 8 | 2026-12-12 21:40:00 | 21:41:50 | DONE | 3 | 8 | 1 | 3 | ai:8:0: code, ai:8:1: grammar |

Run 1 crashed while storing its sources (defect 1, section 8) and was closed as FAILED by the next tick. Run 3 and run 4
belong to two consecutive 20-minute schedule periods; run 3 waited behind the first `data_refresh`. In run 7,
`ai:7:0` was designed with `approach=code` in the task's first attempt (row 22); the second attempt found it already
designed. "Source errors/skips" counts provider errors and cool-down skips, not missing results.

Research directions chosen by the Research Orchestrator (Haiku 5.5). Runs 2, 5 and 6 reused a cached answer because
the memory context had not changed since the previous call, so no tokens were paid (`cached` rows 2, 16, 18):

| Run | Direction | Kind | Search queries |
|---|---|---|---|
| 1 | Volatility-targeted sizing on BTCUSDT 1d trend strategy | new_sizing | volatility targeting position sizing; risk parity crypto daily returns |
| 1 | Trend filter combined with low-volatility gate on ETHUSDT 4h | grammar_extension | trend filter volatility regime crypto; time series momentum cryptocurrency |
| 1 | Binary on/off exposure sizing on BTCUSDT 1h bars | new_sizing | binary market timing strategy bitcoin; intraday trend following bitcoin hourly |
| 2 | Volatility-targeted sizing on BTCUSDT 1d trend strategy | new_sizing | volatility targeting position sizing; risk parity crypto daily returns |
| 2 | Trend filter combined with low-volatility gate on ETHUSDT 4h | grammar_extension | trend filter volatility regime crypto; time series momentum cryptocurrency |
| 2 | Binary on/off exposure sizing on BTCUSDT 1h bars | new_sizing | binary market timing strategy bitcoin; intraday trend following bitcoin hourly |
| 3 | Volatility squeeze breakout entry on 4h BTCUSDT and ETHUSDT bars | new_edge_source | volatility squeeze breakout; Bollinger band squeeze crypto |
| 3 | Donchian low exit for trend-following entries | new_exit | Donchian channel exit trend following; channel breakout trailing stop |
| 3 | RSI oversold entry paired with RSI recovery exit | grammar_extension | RSI oversold mean reversion crypto; RSI recovery exit |
| 4 | Trade concentration repair for near-miss trend strategies | failure_repair | trade concentration trend following; diversified entries time series momentum |
| 4 | Pullback-in-uptrend entry with RSI recovery exit | new_edge_source | RSI oversold pullback trend bitcoin; mean reversion within uptrend crypto |
| 4 | Four-hour timeframe test of the tsmom family | new_sizing | time series momentum 4 hour bars crypto; deflated Sharpe ratio multiple testing |
| 5 | Trade concentration repair for near-miss trend strategies | failure_repair | trade concentration trend following; diversified entries time series momentum |
| 5 | Pullback-in-uptrend entry with RSI recovery exit | new_edge_source | RSI oversold pullback trend bitcoin; mean reversion within uptrend crypto |
| 5 | Four-hour timeframe test of the tsmom family | new_sizing | time series momentum 4 hour bars crypto; deflated Sharpe ratio multiple testing |
| 6 | Trade concentration repair for near-miss trend strategies | failure_repair | trade concentration trend following; diversified entries time series momentum |
| 6 | Pullback-in-uptrend entry with RSI recovery exit | new_edge_source | RSI oversold pullback trend bitcoin; mean reversion within uptrend crypto |
| 6 | Four-hour timeframe test of the tsmom family | new_sizing | time series momentum 4 hour bars crypto; deflated Sharpe ratio multiple testing |
| 7 | Volatility-regime-gated trend entry to reduce trade concentration | new_feature | volatility regime filter trend following crypto; trade concentration profit dependence trend strategies |
| 7 | Adaptive position sizing via volatility targeting for long-only spot | new_sizing | volatility targeting position sizing; risk parity crypto unleveraged |
| 7 | Pullback-in-uptrend entry with RSI recovery exit on 4h bars | new_family | pullback trend continuation crypto; RSI mean reversion trend filter |
| 8 | Volatility-squeeze breakout entry with ATR-scaled trailing exit | new_feature | volatility squeeze breakout crypto; Bollinger bandwidth contraction breakout returns; ATR trailing stop trend following bitcoin |
| 8 | Mean-reversion regime gate using RSI oversold with trend-filtered entries | new_family | RSI oversold mean reversion bitcoin long only; pullback in uptrend crypto daily returns; mean reversion trend filter cryptocurrency |
| 8 | Volatility-scaled position sizing to address trade concentration and deflated Sharpe | new_sizing | volatility targeting position sizing crypto; trade concentration backtest overfitting; inverse volatility sizing trend following |

## 4. Every API call (from `llm_usage`)
Status meanings: `ok` billed and used; `fatal_error` billed but the reply violated the output schema (since commit
`c9669e6` the billed tokens and ids are kept; rows 4 and earlier predate that fix and show 0); `cached` answered from
the local cache, not billed; `unavailable` gateway-level summary row, not an API call.

| # | Time (UTC) | Agent | Model | Status | API ids (message \| request) | In tok | Out tok | Cost USD |
|---|---|---|---|---|---|---|---|---|
| 1 | 2026-12-12 20:01:42 | research_orchestrator | claude-haiku-5-5 | ok | msg_redacted_27994010 \| req_redacted_42725354 | 1642 | 998 | 0.00332 |
| 2 | 2026-12-12 20:10:23 | research_orchestrator | claude-haiku-5-5 | cached | – | 0 | 0 | 0.00000 |
| 3 | 2026-12-12 20:10:25 | alpha_discovery | claude-sonnet-5-5 | ok | msg_redacted_d391dc72 \| req_redacted_cac25601 | 5179 | 2828 | 0.03864 |
| 4 | 2026-12-12 20:10:47 | quant_research | claude-sonnet-5-5 | fatal_error | – | 0 | 0 | 0.00000 |
| 5 | 2026-12-12 20:11:01 | quant_research | claude-haiku-5-5 | ok | msg_redacted_f6888b63 \| req_redacted_f931db9a | 2906 | 3414 | 0.00999 |
| 6 | 2026-12-12 20:11:17 | quant_research | claude-sonnet-5-5 | ok | msg_redacted_cfc63da5 \| req_redacted_d2acf0d9 | 2869 | 1159 | 0.01733 |
| 7 | 2026-12-12 20:20:06 | research_orchestrator | claude-haiku-5-5 | ok | msg_redacted_8a8ff940 \| req_redacted_18ffd410 | 1653 | 1796 | 0.00532 |
| 8 | 2026-12-12 20:20:16 | alpha_discovery | claude-sonnet-5-5 | ok | msg_redacted_fcfb9190 \| req_redacted_d9d6f4f4 | 4999 | 2456 | 0.03456 |
| 9 | 2026-12-12 20:20:36 | quant_research | claude-sonnet-5-5 | fatal_error | msg_redacted_93ecbdd4 \| req_redacted_b33af88c | 2997 | 1792 | 0.02391 |
| 10 | 2026-12-12 20:20:49 | quant_research | claude-haiku-5-5 | ok | msg_redacted_31e4cdbd \| req_redacted_7f327c9a | 2997 | 4463 | 0.01266 |
| 11 | 2026-12-12 20:21:10 | quant_research | claude-sonnet-5-5 | fatal_error | msg_redacted_7ec6673a \| req_redacted_22cdcf6f | 2930 | 1026 | 0.01612 |
| 12 | 2026-12-12 20:21:20 | quant_research | claude-haiku-5-5 | ok | msg_redacted_ee3ba9a3 \| req_redacted_5f6842ef | 2930 | 3100 | 0.00921 |
| 13 | 2026-12-12 20:21:46 | alpha_discovery | claude-sonnet-5-5 | ok | msg_redacted_b3475254 \| req_redacted_931c7da6 | 7618 | 222 | 0.01746 |
| 14 | 2026-12-12 20:21:46 | research_orchestrator | claude-haiku-5-5 | ok | msg_redacted_992860b6 \| req_redacted_efabaf68 | 2641 | 925 | 0.00363 |
| 15 | 2026-12-12 20:21:53 | alpha_discovery | claude-sonnet-5-5 | ok | msg_redacted_575a1293 \| req_redacted_75985f28 | 5720 | 364 | 0.01508 |
| 16 | 2026-12-12 20:40:03 | research_orchestrator | claude-haiku-5-5 | cached | – | 0 | 0 | 0.00000 |
| 17 | 2026-12-12 20:40:07 | alpha_discovery | claude-sonnet-5-5 | ok | msg_redacted_7fe47423 \| req_redacted_a8a6fb12 | 6935 | 3356 | 0.04743 |
| 18 | 2026-12-12 21:00:04 | research_orchestrator | claude-haiku-5-5 | cached | – | 0 | 0 | 0.00000 |
| 19 | 2026-12-12 21:00:13 | alpha_discovery | claude-sonnet-5-5 | ok | msg_redacted_d0c2f4f7 \| req_redacted_ca4dda54 | 7396 | 2711 | 0.04190 |
| 20 | 2026-12-12 21:20:04 | research_orchestrator | claude-haiku-5-5 | ok | msg_redacted_c21f41a6 \| req_redacted_23ead757 | 2730 | 904 | 0.00362 |
| 21 | 2026-12-12 21:20:13 | alpha_discovery | claude-sonnet-5-5 | ok | msg_redacted_b6eb865d \| req_redacted_1641a578 | 8241 | 3562 | 0.05210 |
| 22 | 2026-12-12 21:20:39 | quant_research | claude-sonnet-5-5 | ok | msg_redacted_f105e9d5 \| req_redacted_24423477 | 3388 | 1957 | 0.02635 |
| 23 | 2026-12-12 21:20:54 | quant_research | claude-sonnet-5-5 | fatal_error | msg_redacted_1028392b \| req_redacted_ca63b41e | 3375 | 1728 | 0.02403 |
| 24 | 2026-12-12 21:21:07 | quant_research | claude-haiku-5-5 | fatal_error | msg_redacted_65a9a578 \| req_redacted_4d48dd43 | 3375 | 4308 | 0.01246 |
| 25 | 2026-12-12 21:21:26 | quant_research | claude-sonnet-5-5 | unavailable | – | 0 | 0 | 0.00000 |
| 26 | 2026-12-12 21:21:56 | quant_research | claude-sonnet-5-5 | ok | msg_redacted_d4ba3923 \| req_redacted_da3ef556 | 3375 | 1383 | 0.02058 |
| 27 | 2026-12-12 21:40:00 | research_orchestrator | claude-haiku-5-5 | ok | msg_redacted_a74817a4 \| req_redacted_8a3c27c1 | 2730 | 1157 | 0.00426 |
| 28 | 2026-12-12 21:40:10 | alpha_discovery | claude-sonnet-5-5 | ok | msg_redacted_c0f68c81 \| req_redacted_6cdc6e14 | 7899 | 3977 | 0.05557 |
| 29 | 2026-12-12 21:40:40 | quant_research | claude-sonnet-5-5 | ok | msg_redacted_84315018 \| req_redacted_f6b961be | 3571 | 2132 | 0.02846 |
| 30 | 2026-12-12 21:40:56 | quant_research | claude-sonnet-5-5 | ok | msg_redacted_d2c7d1b3 \| req_redacted_caabd4f2 | 3414 | 1733 | 0.02416 |
| 31 | 2026-12-12 21:41:09 | strategy_developer | claude-sonnet-5-5 | ok | msg_redacted_1e8bfb08 \| req_redacted_29406166 | 2582 | 2344 | 0.02860 |
| 32 | 2026-12-12 21:41:25 | optimization | claude-haiku-5-5 | ok | msg_redacted_33317657 \| req_redacted_5ff46fed | 2378 | 1027 | 0.00376 |
| 33 | 2026-12-12 21:41:34 | critic | claude-opus-5-5 | ok | msg_redacted_67b98e1a \| req_redacted_3464634d | 3531 | 1626 | 0.04664 |
| 34 | 2026-12-12 21:51:26 | strategy_developer | claude-sonnet-5-5 | ok | msg_redacted_743ac853 \| req_redacted_58d2958d | 2486 | 2096 | 0.02593 |
| 35 | 2026-12-12 21:51:41 | optimization | claude-haiku-5-5 | ok | msg_redacted_b3e2c9ce \| req_redacted_df8df957 | 1874 | 1217 | 0.00398 |
| 36 | 2026-12-12 21:51:49 | critic | claude-opus-5-5 | ok | msg_redacted_4ebabe53 \| req_redacted_0ad11f95 | 3218 | 1507 | 0.04301 |

### Cost per agent and model
| Agent | Model | Calls (incl. cached/failed) | Input tokens | Output tokens | Cost USD |
|---|---|---|---|---|---|
| alpha_discovery | claude-sonnet-5-5 | 8 | 53987 | 19476 | 0.3027 |
| critic | claude-opus-5-5 | 2 | 6749 | 3133 | 0.0897 |
| optimization | claude-haiku-5-5 | 2 | 4252 | 2244 | 0.0077 |
| quant_research | claude-haiku-5-5 | 4 | 12208 | 15285 | 0.0443 |
| quant_research | claude-sonnet-5-5 | 10 | 25919 | 12910 | 0.1809 |
| research_orchestrator | claude-haiku-5-5 | 8 | 11396 | 5780 | 0.0201 |
| strategy_developer | claude-sonnet-5-5 | 2 | 5068 | 4440 | 0.0545 |
| **Total** | | **36** | **119579** | **63268** | **0.7001** |

Model selection by task worked as configured: orchestration and optimisation on Haiku 5.5, discovery, design and code on
Sonnet 5.5, criticism on Opus 5.5. **Fallback** happened for real four times: after Sonnet design replies broke the
schema (rows 4, 9, 11, 23) the gateway moved to the tier's fallback model, Haiku (rows 5, 10, 12 succeeded; row 24 also broke the schema and the task's retry succeeded on Sonnet, row 26).
**Escalation** of code generation to Opus (on a failed sandbox attempt) did not occur, because both code attempts
passed on the first try; it is covered only by the scripted test `test_escalation_tier`.

**Concurrency.** Rows 13 and 14 were made in the same second by two different tasks (a deterministic cycle's
`alpha_discovery` and the AI run's orchestrator) under `--concurrency 2`; both reserved budget before calling. This
shows concurrent reservations in real use; the race-freedom proof (20 concurrent calls against a small cap) remains
the test `test_concurrent_reservations_never_exceed_the_daily_cap`.

## 5. External connector calls (from `source_calls`)
| Provider | ok | error | skipped (cool-down) | other |
|---|---|---|---|---|
| arxiv | 4 | 1 | 16 | 0 |
| crossref | 4 | 1 | 15 | 0 |
| github | 32 | 0 | 0 | 0 |
| openalex | 13 | 1 | 12 | 0 |
| semantic_scholar | 0 | 3 | 23 | 0 |

Until about 20:15 UTC the environment's network policy blocked OpenAlex, Crossref, arXiv and Semantic Scholar
(HTTP 403 from the proxy, recorded as `error`); runs 2–4 therefore used GitHub only. After the owner allowed the
hosts, the `connector_health` task at 20:20 UTC succeeded for OpenAlex, Crossref and arXiv. Semantic Scholar answers
HTTP 429 without a key and stays on cool-down. Every retrieved source is stored as untrusted material with its URL:

- run 2, github: [naplesblue/riskbound](https://github.com/naplesblue/riskbound)
- run 2, github: [nirajneupane17/Futures-Trend-Following-Risk-Management-CTA-Style-](https://github.com/nirajneupane17/Futures-Trend-Following-Risk-Management-CTA-Style-)
- run 2, github: [Viprasol-Tech/risk-management-review](https://github.com/Viprasol-Tech/risk-management-review)
- run 2, github: [KelsonLam/volatility-targeting](https://github.com/KelsonLam/volatility-targeting)
- run 2, github: [PThrower/crypto-start-arb](https://github.com/PThrower/crypto-start-arb)
- run 2, github: [jesseochieng/Cross-sectional-and-Time-Series-Momentum-Return-Comparison-Pre-and-Post-BTC-E](https://github.com/jesseochieng/Cross-sectional-and-Time-Series-Momentum-Return-Comparison-Pre-and-Post-BTC-ETF)
- run 2, github: [o0o0oALVINo0o0o/trend-momentum](https://github.com/o0o0oALVINo0o0o/trend-momentum)
- run 2, github: [PThrower/UnconBacktest_TS-Momentum-in-Cryptocurrencies](https://github.com/PThrower/UnconBacktest_TS-Momentum-in-Cryptocurrencies)
- run 3, github: [LindaCvet/Volatility-Squeeze-Breakout](https://github.com/LindaCvet/Volatility-Squeeze-Breakout)
- run 3, github: [5tph4sj59m-source/volatility-squeeze-scanner-](https://github.com/5tph4sj59m-source/volatility-squeeze-scanner-)
- run 3, github: [Kryptera-K/LRCX-BB-KC-Squeeze-Momentum-Startegy](https://github.com/Kryptera-K/LRCX-BB-KC-Squeeze-Momentum-Startegy)
- run 3, github: [dev-minimalism/us-bollinger-squeeze](https://github.com/dev-minimalism/us-bollinger-squeeze)
- run 3, github: [jicheolha/crypto-trading-bot](https://github.com/jicheolha/crypto-trading-bot)
- run 3, github: [jicheolha/keltrader](https://github.com/jicheolha/keltrader)
- run 3, github: [dev-minimalism/upbit-bollinger-squeeze](https://github.com/dev-minimalism/upbit-bollinger-squeeze)
- run 3, github: [SluzzleDude/ema_crossover_trend_following_systrader](https://github.com/SluzzleDude/ema_crossover_trend_following_systrader)
- run 3, github: [Ousnik-Pradhan/btc-donchian-breakout-strategy](https://github.com/Ousnik-Pradhan/btc-donchian-breakout-strategy)
- run 3, github: [JustACoder279/Donchian-Breakout-ATR-Risk-TradingView](https://github.com/JustACoder279/Donchian-Breakout-ATR-Risk-TradingView)
- run 3, github: [aslfahim/btc-race-24h-boskong](https://github.com/aslfahim/btc-race-24h-boskong)
- run 3, github: [mumun110795/btc-race-24h-20261201-1800](https://github.com/mumun110795/btc-race-24h-20261201-1800)
- run 4, github: [utkarshj123/Frozen-Potato-Chip-Industry-Impact-of-COVID-19-Current-Trends-Market-Challenge](https://github.com/utkarshj123/Frozen-Potato-Chip-Industry-Impact-of-COVID-19-Current-Trends-Market-Challenges-Business-Overvie)
- run 5, openalex: [Risks and Resilience in Global Trade: Key Trends in 2023-2024](https://doi.org/10.1787/1c66c439-en)
- run 5, openalex: [China's Rare Earth Compound Export Trends: Trade Concentration and Partner Dependence, 201](https://doi.org/10.62432/appe.cc.2025.6.41)
- run 5, openalex: [Trade Theory and Trade Facts](https://doi.org/10.21034/sr.284)
- run 5, openalex: [ANALYSIS OF THE DEGREE OF CONCENTRATION ON ROMANIA'S FOREIGN TRADE](https://doi.org/10.24818/cafee/2022/11/11)
- run 5, crossref: [Does Cross-Asset Time-Series Momentum Truly Outperform Single-Asset Time-Series Momentum? ](https://doi.org/10.2139/ssrn.5170379)
- run 5, crossref: [Boundaries of Time Series Momentum](https://doi.org/10.2139/ssrn.3788139)
- run 5, crossref: [Decomposing Cross-Asset Time Series Momentum](https://doi.org/10.2139/ssrn.3714611)
- run 5, crossref: [Time Series Momentum and Volatility States](https://doi.org/10.2139/ssrn.2515685)
- run 5, openalex: [Testing for Bubbles in the Bitcoin Market](https://openalex.org/W2899461917)
- run 5, openalex: [Cryptocurrency Market State Modeling via Spatial Clustering and Hidden Markov Formulations](https://doi.org/10.5281/zenodo.20339378)
- run 5, openalex: [Forecasting gold price using technical analysis indicators](https://doi.org/10.51594/ijae.v6i12.1753)
- run 5, openalex: [Enhancing Performance for Fama-French Model Based on New Factors: Evidence from Multiple I](https://doi.org/10.54254/2754-1169/2024.18569)
- run 5, openalex: [Bitcoin trading performance evaluation: A comparative study of momentum and mean reversion](https://openalex.org/W7112325746)
- run 5, openalex: [Optimizing Crypto-Trading Performance: A Comparative Analysis of Innovative Reward Functio](https://doi.org/10.3390/math14050794)
- run 5, openalex: [Enhancing Reinforcement Learning-Based Crypto Asset Trading: Focusing on the Korean Venue ](https://doi.org/10.3390/systems14010111)
- run 5, openalex: [Machine Learning-Driven Options Analytics: A Production Framework for BTC and ETH Derivati](https://doi.org/10.59256/indjcst.20260501020)
- run 6, crossref: [How Successful Trend Followers Trade](https://doi.org/10.1002/9781118611715.ch4)
- run 6, crossref: [Designing Robust Trend-following System: Behind the Scenes of Trend-following](https://doi.org/10.2139/ssrn.4677166)
- run 6, crossref: [Two Basic Trend‐Following Strategies](https://doi.org/10.1002/9781394320516.ch4)
- run 6, crossref: [Does Trend Following Work on Stocks?](https://doi.org/10.1002/9781394320516.ch12)
- run 6, openalex: [Bitcoin intraday time series momentum](https://doi.org/10.1111/fire.12290)
- run 6, openalex: [Information Geometry and Time-Series Momentum:A Riemannian Framework for Signal Quality](https://doi.org/10.2139/ssrn.7585439)
- run 6, openalex: [Time-Series Momentum in a Small European Stock Market: Evidence from a New Historical Fina](https://doi.org/10.47743/saeb-2023-0021)
- run 6, openalex: [Improving time series and cross-sectional momentum trading strategies using stochastic pro](https://doi.org/10.31274/td-20240329-417)
- run 6, openalex: [Testing for Bubbles in the Bitcoin Market](https://openalex.org/W2899461917)
- run 6, openalex: [Cryptocurrency Market State Modeling via Spatial Clustering and Hidden Markov Formulations](https://doi.org/10.5281/zenodo.20339378)
- run 6, openalex: [Forecasting gold price using technical analysis indicators](https://doi.org/10.51594/ijae.v6i12.1753)
- run 6, openalex: [Enhancing Performance for Fama-French Model Based on New Factors: Evidence from Multiple I](https://doi.org/10.54254/2754-1169/2024.18569)
- run 6, openalex: [Bitcoin trading performance evaluation: A comparative study of momentum and mean reversion](https://openalex.org/W7112325746)
- run 6, openalex: [Optimizing Crypto-Trading Performance: A Comparative Analysis of Innovative Reward Functio](https://doi.org/10.3390/math14050794)
- run 6, openalex: [Enhancing Reinforcement Learning-Based Crypto Asset Trading: Focusing on the Korean Venue ](https://doi.org/10.3390/systems14010111)
- run 6, openalex: [Machine Learning-Driven Options Analytics: A Production Framework for BTC and ETH Derivati](https://doi.org/10.59256/indjcst.20260501020)
- run 7, arxiv: [Systematic Trend-Following with Adaptive Portfolio Construction: Enhancing Risk-Adjusted A](http://arxiv.org/abs/2602.11708v1)
- run 7, openalex: [A Systematic Evaluation of Turtle Trend Following: Robustness, Regime Filters, Volatility ](https://doi.org/10.2139/ssrn.7573918)
- run 7, openalex: [Sharpe Ratio-Based Dynamic Crypto Asset Allocation with Trend Filtering Using SMA](https://openalex.org/W7223719823)
- run 7, openalex: [Crypto Wash Trading](https://doi.org/10.1287/mnsc.2021.02709)
- run 7, openalex: [Regime-Dependent Volatility Sensitivity](https://doi.org/10.58567/fel05020002)
- run 7, openalex: [Performance Configurations over Time: Implications for Growth– and Profit–Oriented Strateg](https://doi.org/10.4337/9780857933614.00018)
- run 7, openalex: [Concentration and Markups in International Trade](https://doi.org/10.3386/w34114)
- run 7, openalex: [Research on China-EU equipment manufacturing Trade dependence in intra-industry specializa](https://doi.org/10.1371/journal.pone.0278119)
- run 7, openalex: [An analysis of technical trading strategies](https://openalex.org/W1528945434)
- run 7, github: [naplesblue/riskbound](https://github.com/naplesblue/riskbound)
- run 7, github: [nirajneupane17/Futures-Trend-Following-Risk-Management-CTA-Style-](https://github.com/nirajneupane17/Futures-Trend-Following-Risk-Management-CTA-Style-)
- run 7, github: [Viprasol-Tech/risk-management-review](https://github.com/Viprasol-Tech/risk-management-review)
- run 7, github: [KelsonLam/volatility-targeting](https://github.com/KelsonLam/volatility-targeting)
- run 7, openalex: [Tokenized Gold in Crypto Markets: Tracking Accuracy and Portfolio Performance](https://doi.org/10.3390/fintech5010019)
- run 7, openalex: [From Descriptive Atlas to Tradeable Signal: An Out-of-Sample Test of the Multi-Asset Condi](https://doi.org/10.5281/zenodo.20807268)
- run 7, openalex: [The Current State of Blockchain Technology; A Qualitative Review of Challenges and Advanta](https://openalex.org/W3008690636)
- run 7, openalex: [Development and Evaluation of Trading Strategies in Financial Markets](https://openalex.org/W7165498828)
- run 8, github: [younghwan91/quantbox](https://github.com/younghwan91/quantbox)
- run 8, github: [mihirvilasshah/explode-radar](https://github.com/mihirvilasshah/explode-radar)
- run 8, openalex: [Crypto Wash Trading](https://doi.org/10.1287/mnsc.2021.02709)
- run 8, openalex: [Building the Bar Before the Model: A Pre-Registered Evaluation of a Retail Crypto Strategy](https://doi.org/10.5281/zenodo.24807842)
- run 8, openalex: [Quantitative Trading in Crypto From Market Microstructure and Signals to Backtesting, Sizi](https://doi.org/10.5281/zenodo.20786873)
- run 8, openalex: [Enhancing Reinforcement Learning-Based Crypto Asset Trading: Focusing on the Korean Venue ](https://doi.org/10.3390/systems14010111)
- run 8, openalex: [Empirical Optimization of Bollinger Bands for Profitability](https://doi.org/10.2139/ssrn.2321140)
- run 8, openalex: [Essays on technical analysis in stock markets : a thesis presented in partial fulfilment o](https://openalex.org/W1486602986)
- run 8, openalex: [A Hybrid FinTech-Driven Framework for Volatility Forecasting: The Role of Digital Attentio](https://doi.org/10.3390/jrfm19050375)
- run 8, openalex: [Reliability of Technical Stock Price Pattern Predictability](https://doi.org/10.3905/joi.2025.1.364)
- run 8, openalex: [Quantitative Evaluation of Volatility-Adaptive Trend-Following Models in Cryptocurrency Ma](https://doi.org/10.2139/ssrn.5821842)
- run 8, openalex: [Entwicklung und Optimierung einer Trailing-Stop-Loss Funktion zur dynamischen Absicherung ](https://openalex.org/W7161364821)
- run 8, openalex: [A Multimodal GCN-CNN-BiLSTM Pipeline with HMM Regime Gating for Hourly Bitcoin Direction P](https://openalex.org/W7197116135)
- run 8, openalex: [Assessing the Effectiveness of Combined Technical Indicators for Predicting Bitcoin Market](https://doi.org/10.5281/zenodo.20663482)
- run 8, crossref: [Asymmetric Mean Reversion of Bitcoin Price Returns](https://doi.org/10.2139/ssrn.3231161)
- run 8, crossref: [Bitcoin valuation through power law analysis: Evidence for long-term mean reversion and sh](https://doi.org/10.17261/pressacademia.2026.2034)
- run 8, crossref: [Seasonality, Trend-following, and Mean reversion in Bitcoin](https://doi.org/10.2139/ssrn.4081000)
- run 8, crossref: [Revisiting Trend-following and Mean-Reversion Strategies in Bitcoin&nbsp;](https://doi.org/10.2139/ssrn.4955617)

## 6. Hypotheses generated (Alpha Discovery, Sonnet 5.5)
| Run | Hypothesis | Family | Path | Cited source | Registry result |
|---|---|---|---|---|---|
| 2 | Volatility-targeted long-only BTC daily trend exposure with 200-day SMA gate | trend_following | grammar | https://github.com/naplesblue/riskbound | DISCOVERED → gen:54f33a8bbaeb8e45 |
| 2 | ETH 4h Donchian breakout gated by trend and low-volatility regime | breakout | grammar | https://github.com/PThrower/UnconBacktest_TS-Momentum-in-Cryptocurrencies | DISCOVERED → gen:1b9519442e7fa2c4 |
| 2 | BTC 1h binary time-series momentum baseline versus buy-and-hold | momentum | grammar | https://github.com/o0o0oALVINo0o0o/trend-momentum | DISCOVERED → gen:7da24b397cb79647 |
| 3 | 4h volatility squeeze breakout, long-only, on BTCUSDT and ETHUSDT | breakout | grammar | https://github.com/jicheolha/crypto-trading-bot | DISCOVERED → gen:7ad42336cb3f7e40, gen:2cca13f0c3367c7e |
| 3 | Moving-average crossover entries with a Donchian-low channel exit on BTC and ETH | trend_following | grammar | https://github.com/SluzzleDude/ema_crossover_trend_following_systrader | DISCOVERED → gen:63bddf5707e31cbf, gen:7951729a8699b73c |
| 5 | 4h time-series momentum gated to low-volatility states with volatility-targeted sizing | – | – | – | rejected by scope check: symbols outside universe: ['BTC/USDT', 'ETH/USDT'] |
| 5 | Pullback in an uptrend with RSI-recovery exit, restricted to low-vol regimes | – | – | – | rejected by scope check: symbols outside universe: ['BTC/USDT', 'ETH/USDT'] |
| 5 | Daily low-vol-gated time-series momentum with volatility targeting to reduce trade concentration | – | – | – | rejected by scope check: symbols outside universe: ['BTC/USDT', 'ETH/USDT'] |
| 6 | 4h time-series momentum with low-vol filter and volatility-target sizing on BTC/ETH | momentum | grammar | https://doi.org/10.2139/ssrn.4677166 | DISCOVERED → gen:a846e0e2cf718d32, gen:ef64cb7fd4feee21 |
| 6 | Pullback-in-uptrend entry with RSI recovery exit (trade-frequency variant) | trend_following | grammar | https://doi.org/10.2139/ssrn.4677166 | DISCOVERED → gen:91f4cb04387755b5, gen:0fdfe9017185638b, gen:7e4334925f04c70a, gen:1d399dfe334cbabb |
| 6 | Daily TSMOM repair: volatility-targeted sizing with a trend filter to spread returns across trades | momentum | grammar | https://doi.org/10.2139/ssrn.4677166 | DISCOVERED → gen:6868b1a8cc02ce5c |
| 7 | Volatility-expansion-gated daily trend entry on BTC and ETH (ATR-ratio percentile feature) | regime_filter | **new mechanism (code)** | https://doi.org/10.58567/fel05020002 | DISCOVERED → – |
| 7 | Volatility-targeted (unleveraged, capped at 100%) time-series momentum on daily BTC/ETH | momentum | grammar | https://arxiv.org/abs/2602.11708v1 | DISCOVERED → gen:755c52ff4c053593, gen:73456c60be901baf |
| 7 | Pullback-in-uptrend entry with RSI recovery exit on 4h bars | mean_reversion | grammar | https://openalex.org/W7223719823 | DISCOVERED → – |
| 8 | Volatility-ratio squeeze breakout with Donchian trigger and ATR chandelier exit | breakout | **new mechanism (code)** | https://github.com/younghwan91/quantbox (Volatility Ratio Squeeze and MA Cluster breakout system); https://github.com/mi | DISCOVERED → – |
| 8 | Trend-filtered Bollinger lower-band dip buying with RSI recovery exit | mean_reversion | grammar | https://doi.org/10.2139/ssrn.2321140 (Empirical Optimization of Bollinger Bands for Profitability); https://openalex.org | DISCOVERED → gen:3d0a7ec1c87db26e, gen:816f1e2c402b0583, gen:77f8e405d83768a7, gen:2d458caa595862d7 |
| 8 | Volatility-targeted sizing on a Donchian breakout with ATR trailing exit | trend_following | grammar | https://doi.org/10.5281/zenodo.20786873 (Quantitative Trading in Crypto: sizing and backtesting; general background only | DISCOVERED → gen:027bd0884f14c512, gen:8d981519530a1839, gen:8ab9aec90bd114e3, gen:e885c0b82ba7c495 |

Hypotheses with a grammar form are queued as candidates for the deterministic research loop (same validation).
Hypotheses that need a new mechanism go to the code path (section 7). Duplicate hypotheses are refused by the registry
fingerprint, and runs 4–8 cite memory keys in `why_not_a_repeat`.

## 7. Strategies beyond the grammar: code, sandbox, optimisation, validation, critic

| | `ai:7:0` | `ai:8:0` |
|---|---|---|
| Hypothesis | Volatility-expansion-gated daily trend entry (ATR-ratio percentile) | Volatility-ratio squeeze breakout with Donchian trigger and ATR chandelier exit |
| Source cited | https://doi.org/10.58567/fel05020002 | github.com/younghwan91/quantbox, github.com/mihirvilasshah/explode-radar |
| New features (design by Sonnet 5.5) | ret60, sma100, atr_ratio = ATR14/ATR100, atr_ratio_rank (365-day percentile), low20_prev, trail_stop | vol_ratio, ma_cluster_spread, squeeze_flag, squeeze_recent, donchian_high_prev, atr14_chandelier |
| Market | BTCUSDT 1d | BTCUSDT 4h |
| Code (Sonnet 5.5) | `ai_code/ai_7_0_f1460b8349861ba6.py`, 1 attempt | `ai_code/ai_8_0_e7820bf21f66bb3b.py`, 1 attempt |
| Sandbox isolation (recorded) | separate process, empty environment, rlimits, user nobody, network namespace (`network blocked (OSError)`), static AST contract | same |
| Look-ahead check | passed | passed |
| Optimisation | 12 combinations on development data only, all ledgered (`grid_dev`); Haiku's proposal kept the original grid | 16 combinations, same procedure |
| Selected params | rank_min 50, rank_max 90, trail_mult 2.5 | breakout_len 20, squeeze_pct 0.3, atr_mult 4.0, time_stop 60 |
| OOS Sharpe (validation 2023–2024) | 1.17 (buy and hold 2.01) | 1.34 (buy and hold 2.07) |
| OOS net return / max DD | +100.9 % / −27.9 % | +46.2 % / −12.9 % |
| Deflated Sharpe (binding context) | 0.012 (115 dev trials); validation-reuse context 0.395 | 0.022 (91 dev trials); validation-reuse context 0.489 |
| Hard gates passed | 7 of 9; failed `deflated_sharpe`, `trade_concentration` (14 OOS trades) | 7 of 9; failed `deflated_sharpe`, `trade_concentration` (21 OOS trades) |
| Critic (Opus 5.5) | no veto; data-snooping risk high; three follow-up ideas stored in memory | **veto**: below buy-and-hold, no placebo, selected params differ from the pre-registered ones |
| Verdict | **REJECTED** | **REJECTED** (critic veto recorded) |
| Grammar extension | `ext:f1460b8349861ba6` **PROPOSED** (≥ 50 % of hard gates); waits for the owner (`aiq grammar adopt|reject`) | not proposed (vetoed) |

Deterministic research loop, same database:

| Origin | Status | Verdict | Count |
|---|---|---|---|
| ai | EVALUATED | REJECTED | 2 |
| generator | EVALUATED | REJECTED | 3 |
| llm | EVALUATED | REJECTED | 3 |
| llm | QUEUED | – | 21 |

Cycle 1 of the deterministic loop evaluated 6 candidates (3 from the AI run 2 hypotheses, 3 from the generator):
all REJECTED, outcome **NO TRADE**, next cycle scheduled for 2026-12-13 02:22 UTC. 21 AI-proposed grammar candidates
are queued for the following cycles. AI runs 3–8 kept running after this NO TRADE.

Ledger (append-only, hash-chained; `aiq verify-ledger` → `ledger_ok: true`):

| Kind | Split | Ledger entries |
|---|---|---|
| ai_critic_review | validation | 2 |
| critic_verdict | validation | 8 |
| grid_dev | development | 115 |
| grid_wf2020 | development | 87 |
| grid_wf2021 | development | 87 |
| grid_wf2022 | development | 87 |
| oos_validation | validation | 8 |

Research memory after the runs:

| Kind | Status | Count |
|---|---|---|
| direction | OPEN | 15 |
| failure | OPEN | 8 |
| hypothesis | OPEN | 13 |
| hypothesis | REFUTED | 8 |
| observation | OPEN | 9 |
| opportunity | OPEN | 30 |
| source | OPEN | 74 |
| weakness | OPEN | 4 |

## 8. Defects found by the real runs and fixed (each with a regression test)
| # | Found | Defect | Fix |
|---|---|---|---|
| 1 | AI run 1, 20:02 | GitHub items carry `datetime`; writing run sources to JSON crashed the cycle (task DEAD after 2 attempts) | `_clean` stringifies dates exactly like `canonical()` (`6984151`) |
| 2 | full test run | The real key in the environment changed two tests' outcomes | tests clear credential variables unless marked `real_llm` (`6984151`) |
| 3 | row 4 | A schema-invalid reply raised inside the SDK before usage was read: a billed call recorded as 0 tokens | provider calls `messages.create` and validates itself (`c9669e6`) |
| 4 | invalid-key test | The free Models API probe mapped 401 to a provider error, not an auth error | `AuthError` for 401/403 (`a2b11e0`) |
| 5 | AI run 5 | Sonnet wrote `BTC/USDT`; all three hypotheses failed the universe check | spelling normalised before the unchanged check (`497424e`) |
| 6 | AI run 6 | Grammar designs counted against the daily *code* budget and blocked both designs | only `approach=code` counts (`184e18d`) |
| 7 | runs 2–6 | The Alpha Discovery prompt still said only grammar specs can be tested, so every hypothesis was grammar-only | prompts describe the sandboxed code path (`184e18d`); the next two runs produced code strategies |
| 8 | 21:21 | Schema-invalid replies from both models were logged as an outage and paused AI research for 15 min | `LLMOutputRejected`, not counted as an outage (`50a9354`); two descriptive length limits widened (`e7dce46`) |

## 9. Failure handling observed for real
- **Invalid key** (separate SQLite database, `auth_failure_*.json`): HTTP 401 → call recorded `auth_error`, the next
  check reports `PAUSED_AUTH` with a 3600 s cool-down. No cost.
- **Pause and automatic resume**: defect 8 above produced a real `PAUSED_PROVIDER` at 21:21:26; the deferred
  `ai_develop` task waited, the state returned to `ACTIVE` at 21:40:00 without intervention, and the task then ran
  (`llm_runtime_events` rows 2–3).
- **Crash recovery**: AI run 1's task died; the next scheduler tick closed it as `FAILED` ("interrupted; no task left
  in flight") and started run 2.
- **Restarts**: the orchestrator was stopped with SIGTERM three times; leases and idempotency keys meant no task ran
  twice and no paid call was repeated (the cached orchestrator answers are visible as `cached`).

## 10. Requirement status for this acceptance test
Legend: ✅ real-world verified here · 🧪 verified only with scripted/simulated components · 🟡 partial · ❌ not verified

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 1 | Analyse rejected strategies, find unexplored opportunities | ✅ | runs 4–8 directions cite rejected candidates and gates (e.g. "Trade concentration repair for near-miss trend strategies", gen:54f33a8bbaeb8e45) |
| 2 | Discover publications / models through connectors | ✅ | section 5 (OpenAlex, Crossref, arXiv, GitHub real calls; DOIs and URLs stored) |
| 3 | Hypotheses beyond the finite grammar | ✅ | `ai:7:0`, `ai:8:0` |
| 4 | New features / indicators / mechanisms | ✅ | section 7 feature lists |
| 5 | Experimental code in the isolated sandbox | ✅ | `ai_code/*.py`, isolation record |
| 6 | Backtests on actual historical data | ✅ | Binance archives; dev 2018–2022, validation 2023–2024 |
| 7 | Parameter optimisation inside authorised data | ✅ | `grid_dev` ledger entries, development split only |
| 8 | Independent AI criticism + deterministic validation | ✅ | Opus critic reviews, gates, DSR |
| 9 | Record every result incl. failures | ✅ | ledger, `ai_strategies`, memory (8 REFUTED hypotheses) |
| 10 | Next cycle starts without a prompt | ✅ | runs 3–8 started by the scheduler |
| – | Actual API calls and model ids | ✅ | section 4 |
| – | Actual connector calls | ✅ | section 5 |
| – | Verifiable sources and citations | ✅ | section 5 URL list, section 6 |
| – | Dynamic model selection and escalation | ✅ selection and fallback / 🧪 escalation to Opus | section 4 |
| – | Per-agent tokens and costs | ✅ | section 4 |
| – | Atomic budget reservations under concurrency | 🟡 real concurrent reservations seen; race-freedom 🧪 | section 4 |
| – | API failure handling and recovery | ✅ | section 9 |
| – | Persistent research memory | ✅ | 161 memory items in PostgreSQL |
| – | Prevention of repeated hypotheses | ✅ registry de-duplication + `why_not_a_repeat`; no duplicate was submitted in these runs, so the refusal path itself is 🧪 (`test_repeated_hypothesis_is_not_developed_again`) | |
| – | Strategy grammar extensibility | ✅ proposal created (`ext:f1460b8349861ba6`); adoption needs the owner | section 7 |
| – | Operation without an active Claude Code session | 🟡 | the orchestrator ran as a detached OS process that no Claude Code turn drives; Docker deployment was verified earlier without LLM (`AUTONOMY_EVIDENCE.md`); a real-LLM run on a host outside this container is not yet done |
| – | Protection against leakage and adaptive overfitting | ✅ | look-ahead check, sandbox data cut at validation end, DSR with trial counts, critic |
| – | Untouched final holdout | ✅ | 0 accesses |
| – | Isolation of AI-generated code | ✅ | section 7 |
| – | Unchanged validation and risk rules | ✅ | empty config diff |
| – | NO TRADE does not stop research | ✅ | section 7 |
| – | Budget exhaustion and resume | 🧪 | caps never reached (spend 0.70 USD); covered by gateway tests |

## 11. Unresolved limitations
- The grammar route of the six other designs ends in the candidate queue: 21 AI-proposed grammar candidates were queued and 3 evaluated (all REJECTED) by the time of the export; the queued ones are not counted as completed pipelines.
- Six GitHub sources could not be re-verified on 2026-12-13 (anonymous GitHub API refused from this environment); they were returned by successful GitHub searches during the runs (`source_calls`).
- Only two code strategies were evaluated so far; both were rejected. No profitable strategy has been found.
- Escalation to Opus for code repair and the budget-exhausted pause did not occur in real use (covered by tests).
- Semantic Scholar needs a free API key (429 without one). Web search, news and macro sources are not connected.
- Costs are computed from configured list prices; reconcile with the Anthropic console invoice.
- The accelerated schedule was a runtime overlay; the committed schedule (every 3 h, 6 runs/day) is unchanged.
- The grammar extension `ext:f1460b8349861ba6` awaits the owner's decision.
