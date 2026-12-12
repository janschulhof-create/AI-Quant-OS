# AUTONOMY_EVIDENCE — Continuous Autonomous Research Loop

_Recorded 2026-12-12 in the development container, on REAL Binance data (BTCUSDT, ETHUSDT; 1h, 4h, 1d; data until
2026-11-30) and the local PostgreSQL database. Every number below comes from the logs and database in this folder;
nothing was edited by hand. Synthetic data appears only in the automated tests._

## 1. Audit: what the request required vs. what existed before this change
| Requirement | Before (Phase 2, PR #1) | Now |
|---|---|---|
| NO TRADE must not end research | ❌ weekly `research_run` re-ran the fixed library; a re-run skipped every strategy | ✅ each cycle schedules the next one; hourly watchdog repairs a broken chain |
| Analyse causes of failure | ❌ none | ✅ `analyze_failures`: gate failure rates (overall, per timeframe), near misses, component scores, explicit planning adjustments |
| Search new hypotheses in external sources | ⚠️ LLM agent only, no fetcher, output not executable | ✅ arXiv scan per cycle driven by dominant failure causes; untrusted storage; LLM proposals compile to the grammar (LLM still off, arXiv blocked here) |
| Generate genuinely different strategies | ❌ none | ✅ grammar of 2,448 structures; never re-tests a structure; diversity ≥ 2 components per cycle; behavioural duplicate filter |
| Implement and test them | ❌ | ✅ compiled specs, look-ahead check, full protocol |
| Optimise parameters | ✅ grid on dev (library only) | ✅ same plateau grid + walk-forward for every candidate |
| Independent statistical validation | ✅ per run | ✅ same Critic gates, DSR now counts every dev trial ever ledgered |
| Plan the next cycle | ❌ | ✅ |
| Monitor / optimise / replace existing strategies | ❌ | ✅ daily `strategy_monitor` re-validation; champion–challenger with one ledgered holdout check |
| Persistent orchestrator, scheduler, agents | ⚠️ task store + scheduler, no agent state | ✅ + `agent_state`, cycles/candidates/champions tables, lease heartbeat |
| Restart recovery | ⚠️ only after lease expiry | ✅ immediate for the restarted worker; Docker `restart: unless-stopped` |
| Research budgets | ⚠️ LLM USD caps only | ✅ + cycles/day, candidates/cycle, total dev-trial budget |

Unchanged: `config/validation.yaml` (gates v1), `config/risk/`, holdout split, LLM caps (2 USD/day, 30 USD/month),
LLM switched off, no exchange credentials, no live or paper trading.

## 2. How the run was made
1. Fresh database, then the Phase 1 workflow (`aiq research --workers 4`): 42 jobs, 480 dev configurations, all REJECTED,
   NO TRADE, ledger verified. Field-by-field identical to the original Phase 1 report (`research_run_20261212T171019Z`).
2. `aiq orchestrator --concurrency 2 --poll 2 --lease 120 --worker-id orchestrator-1` with a copy of `config/` that
   differs only in: `cycle_interval_seconds 90` (default 21600), `max_cycles_per_day 96` (default 4),
   `finalize_poll_seconds 5` (default 30), `data_refresh` schedule disabled. **Nobody enqueued a task by hand**: cycle 1
   was started by the scheduled watchdog, every later cycle by the previous one.
3. 18:53:16 UTC: `kill -9` of the orchestrator while cycle 4 was evaluating two candidates. Restart at 18:53:25.
4. 18:56:30: a second worker started from the new Docker image (`orchestrator-docker`, same database).
   18:58:40: `kill -9` of the container process from the host; Docker restarted it (`RestartCount=1`).
5. 19:11:35: clean stop of both workers (SIGTERM / `docker stop`). Cycle 15 had just been planned and stays RUNNING in
   the database; the next start resumes it.

Logs: [part 1](autonomy_run2_part1.log) (until kill -9) · [part 2](autonomy_run2_part2_after_kill9.log) ·
[Docker worker](autonomy_run2_docker_worker.log) · cycle reports: [run2_cycles/](run2_cycles/).

## 3. Key log lines (verbatim)
After every strategy of cycle 3 was rejected, cycle 4 was scheduled and started without input:
```
2026-12-12 18:51:38,954 INFO aiq.research_loop: cycle 3 finalized: outcomes={'REJECTED': 6} -> NO TRADE; next cycle 4 scheduled at 2026-12-12T18:53:08.942744+00:00 (report cycle_0003.json)
2026-12-12 18:53:09,387 INFO aiq.research_loop: cycle 4 started (chained)
2026-12-12 18:53:09,572 INFO aiq.research_loop: cycle 4 planned 6 candidates; dominant failure causes: [('deflated_sharpe', 1.0), ('oos_sharpe', 0.678), ('trade_concentration', 0.576)]; adjustments: 6
```
`kill -9` during cycle 4 (last lines of part 1), then restart recovery and the same cycle completing:
```
2026-12-12 18:53:15,937 INFO aiq.orchestrator: task 39f985f2 kind=evaluate_candidate started (attempt 1)
--- kill -9 at 18:53:16 ---
2026-12-12 18:53:27,336 WARNING aiq.orchestrator: restart recovery: 2 task(s) left RUNNING by a previous orchestrator-1 process re-queued
2026-12-12 18:53:27,378 INFO aiq.orchestrator: task 39f985f2 kind=evaluate_candidate started (attempt 2)
2026-12-12 18:53:38,740 INFO aiq.research_loop: cycle 4 finalized: outcomes={'REJECTED': 6} -> NO TRADE; next cycle 5 scheduled at 2026-12-12T18:55:08.726944+00:00 (report cycle_0004.json)
```
Docker worker killed and restarted by its restart policy:
```
2026-12-12 18:58:43,337 WARNING aiq.orchestrator: restart recovery: 2 task(s) left RUNNING by a previous orchestrator-docker process re-queued
```
Novelty filter and failure analysis feeding the plan (cycle 14 report, `analysis.adjustments`):
```
candidate gen:56162b6f95aedfa2 rejected as behavioural duplicate of gen:a6e72869612a71e5 (corr 0.968)
{"component": "timeframe:1h", "factor": 0.5, "reason": "cost-stress failures dominate on 1h (75%); prefer slower bars"}
{"component": "exit:trailing_atr", "factor": 1.5, "reason": "profits concentrated in few trades; try exits that bank or cut trades"}
```

## 4. Database snapshot after the run (`scripts/autonomy_snapshot.py`)
### Research cycles
| n | status | started (UTC) | finished (UTC) | outcomes | system output | next cycle at |
|---|---|---|---|---|---|---|
| 1 | FINALIZED | 18:47:55 | 18:48:06 | {"REJECTED": 6} | NO TRADE | 18:49:36 |
| 2 | FINALIZED | 18:49:37 | 18:49:51 | {"DUPLICATE_BEHAVIOUR": 1, "REJECTED": 5} | NO TRADE | 18:51:21 |
| 3 | FINALIZED | 18:51:21 | 18:51:38 | {"REJECTED": 6} | NO TRADE | 18:53:08 |
| 4 | FINALIZED | 18:53:09 | 18:53:38 | {"REJECTED": 6} | NO TRADE | 18:55:08 |
| 5 | FINALIZED | 18:55:09 | 18:55:21 | {"REJECTED": 6} | NO TRADE | 18:56:51 |
| 6 | FINALIZED | 18:56:52 | 18:57:06 | {"REJECTED": 6} | NO TRADE | 18:58:36 |
| 7 | FINALIZED | 18:58:37 | 18:58:50 | {"REJECTED": 5, "DUPLICATE_BEHAVIOUR": 1} | NO TRADE | 19:00:20 |
| 8 | FINALIZED | 19:00:20 | 19:00:26 | {"REJECTED": 6} | NO TRADE | 19:01:56 |
| 9 | FINALIZED | 19:01:57 | 19:02:03 | {"REJECTED": 6} | NO TRADE | 19:03:33 |
| 10 | FINALIZED | 19:03:33 | 19:03:39 | {"REJECTED": 6} | NO TRADE | 19:05:09 |
| 11 | FINALIZED | 19:05:09 | 19:05:15 | {"REJECTED": 6} | NO TRADE | 19:06:45 |
| 12 | FINALIZED | 19:06:45 | 19:06:51 | {"REJECTED": 5, "DUPLICATE_BEHAVIOUR": 1} | NO TRADE | 19:08:21 |
| 13 | FINALIZED | 19:08:21 | 19:08:26 | {"REJECTED": 4, "DUPLICATE_BEHAVIOUR": 2} | NO TRADE | 19:09:56 |
| 14 | FINALIZED | 19:09:57 | 19:10:02 | {"REJECTED": 5, "DUPLICATE_BEHAVIOUR": 1} | NO TRADE | 19:11:32 |

### Candidates
total 84, distinct structures 84, by (status, verdict): {('EVALUATED', 'REJECTED'): 78, ('DUPLICATE_BEHAVIOUR', None): 6}
by entry: {'ma_cross': 8, 'tsmom': 12, 'atr_breakout': 10, 'bollinger_low': 9, 'vol_squeeze_breakout': 12, 'price_above_ma': 9, 'pullback_in_uptrend': 8, 'donchian_high': 7, 'rsi_oversold': 9}
by timeframe: {'1h': 19, '1d': 32, '4h': 33}
by origin/reason: {'explore': 19, 'exploit': 65}

### Nearest misses (share of hard gates passed)
- gen:92f2f90a1594bad7 tsmom/time_stop/trend_and_low_vol/binary BTCUSDT 1d: pass 0.89, OOS SR 1.72, DSR 0.132 (trials in context 546), failed ['deflated_sharpe']
- gen:a3f9b562bb05ce64 tsmom/time_stop/low_vol/binary BTCUSDT 1d: pass 0.89, OOS SR 1.88, DSR 0.221 (trials in context 608), failed ['deflated_sharpe']
- gen:4d4f97c2abe734ea price_above_ma/time_stop/low_vol/binary BTCUSDT 4h: pass 0.89, OOS SR 1.36, DSR 0.069 (trials in context 664), failed ['deflated_sharpe']
- gen:9fcd6ac33a293e0e atr_breakout/time_stop/none/binary BTCUSDT 4h: pass 0.89, OOS SR 1.34, DSR 0.075 (trials in context 786), failed ['deflated_sharpe']
- gen:b5e518bea970eeb0 pullback_in_uptrend/trailing_atr/low_vol/vol_target BTCUSDT 4h: pass 0.89, OOS SR 1.42, DSR 0.094 (trials in context 878), failed ['deflated_sharpe']

### Agent state (persistent)
| agent | status | runs | failures | last outcome |
|---|---|---|---|---|
| cycle_finalize | IDLE | 20 | 0 | SUCCEEDED |
| evaluate_candidate | IDLE | 84 | 0 | SUCCEEDED |
| literature_scan | IDLE | 14 | 0 | SUCCEEDED |
| research_cycle | IDLE | 15 | 0 | SUCCEEDED |
| strategy_monitor | IDLE | 1 | 0 | SUCCEEDED |
| system_health | IDLE | 2 | 0 | SUCCEEDED |

### Tasks by (kind, status)
- cycle_finalize SUCCEEDED: 14
- evaluate_candidate SUCCEEDED: 84
- literature_scan SUCCEEDED: 14
- research_cycle PENDING: 1
- research_cycle SUCCEEDED: 15
- strategy_monitor SUCCEEDED: 1
- system_health SUCCEEDED: 2
- tasks recovered after restart: 4

### Ledger
verified: True, records: 5062, by kind: {'grid_dev': 1204, 'critic_verdict': 120, 'grid_wf2020': 1204, 'grid_wf2021': 1204, 'grid_wf2022': 1204, 'oos_validation': 120, 'novelty_reject': 6}, holdout accesses: 0

## 5. Reading the result
- 14 cycles ran back to back in 22 minutes with no user input; every one ended in NO TRADE and the next one started anyway.
- 84 distinct structures were generated and tested (9 entry families, all 3 timeframes); 6 were dropped as behavioural
  duplicates before costing a full evaluation; 78 were rejected by the Critic.
- The closest candidates reached an OOS Sharpe of 1.3–1.9 on 2023–2024 but failed the deflated Sharpe: after more than
  500 prior trials, a Sharpe of that size over two years is consistent with luck. This is the gate doing its job, not
  a near-success; the gates were not changed.
- The holdout was never accessed (no candidate passed every gate). Ledger: 5,062 records, hash chain verified.
- The research would continue indefinitely; with the default config it runs at most 4 cycles per day and stops
  exploring (but keeps monitoring) after 50,000 dev trials.

## 6. Defect found by the first real run (fixed)
The first run (logs and reports in [run1_ledger_fork/](run1_ledger_fork/)) also ran 5 cycles and survived `kill -9`,
but `aiq verify-ledger` then failed: two candidates evaluated in parallel had appended experiment records with the
same predecessor, forking the hash chain. Fix: appends are serialised (thread lock + PostgreSQL advisory transaction
lock) and `prev_hash` is unique, so a fork is impossible at database level. Regression tests:
`test_concurrent_ledger_appends_never_fork_the_chain` (fails on the old code, passes now) and
`test_postgres_concurrent_ledger_appends_never_fork`. The affected database was renamed (`aiq_run1_forked_ledger`,
local only) and the clean run above was made from scratch.

## 7. Limits of this evidence
- 22 minutes with a 90 s interval, not days with the 6 h default. The mechanism is the same; uptime over weeks needs a
  host the owner controls (`docker compose up -d`), because this container is temporary.
- External sources: arXiv is blocked by this container's network policy (HTTP 403, logged per cycle), and LLM use is
  off (no credential). Hypothesis search therefore came from the deterministic grammar plus failure analysis only.
- Paper-trading monitoring of live performance is Phase 4; the monitor currently re-validates on historical splits.
- The grammar is finite (2,448 structures). When it is exhausted the loop keeps running but closes cycles as
  `GRAMMAR_EXHAUSTED` until LLM/source proposals or a grammar extension arrive.
