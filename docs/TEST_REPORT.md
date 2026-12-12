# TEST_REPORT

## Latest run
- Date: 2026-12-12, environment: Linux container, Python 3.13.18, PostgreSQL 16.15 (local), pytest 9.2.0
- Command: `AIQ_TEST_DATABASE_URL=postgresql+psycopg://aiq:***@localhost:5432/aiq_test uv run pytest`
- Result: **62 passed, 0 failed, 0 skipped** (about 13 s). `ruff check src tests scripts`: all checks passed.
- Real-data integration test ran against the built BTCUSDT 1d dataset. PostgreSQL tests ran against a live server.

## Coverage of §21 acceptance criteria
| Criterion | Status | Test |
|---|---|---|
| Reproducible backtest execution | ✅ | `test_backtests_are_reproducible[*]`, `test_end_to_end_research_is_reproducible_and_audited` |
| Correct strategy registration | ✅ | `test_registration_and_logged_transitions`, `test_duplicate_and_failed_hypotheses_are_blocked` |
| Persistent autonomous workflow state | ⚠️ partial | Registry and lifecycle persist (SQLite + Postgres). Durable task queue is Phase 2. |
| Correct transaction cost accounting | ✅ | `test_transaction_cost_accounting_is_exact` |
| Look-ahead bias detection | ✅ | `test_leaky_strategies_are_detected[*]`, `test_library_strategies_are_causal[*]` |
| Deterministic risk rejection | ✅ | `test_deterministic_rejections[*]`, `test_missing_data_fails_closed` |
| Prevention of duplicate orders | ✅ risk layer | `test_duplicate_client_order_id_rejected` (exchange-side idempotency: Phase 4) |
| Partial fill handling | ❌ | Phase 4 (execution service) |
| Restart recovery | ❌ | Phase 2 (task store) |
| Stale market data handling | ✅ | `test_deterministic_rejections[stale]` |
| Exchange connectivity failure | ⚠️ | Data download has bounded retries. Execution-side test is Phase 4. |
| LLM provider failure handling | ❌ | Phase 2 |
| API spending limit enforcement | ❌ | Phase 2 |
| Emergency trading suspension | ✅ | `test_kill_switch_modes` |
| Prevention of unauthorized live activation | ✅ | `test_unauthorized_live_activation_is_blocked`, `test_live_mode_fails_closed` |
| Resistance to malicious external instructions | ❌ | Phase 2 (no LLM yet) |
| Tamper-evident experiment records | ✅ | `test_experiment_ledger_is_tamper_evident`, `test_postgres_append_only_triggers` |
| Holdout protection | ✅ | `test_holdout_requires_ledgered_access` |

## Files
`tests/unit/` 57, `tests/integration/` 2, `tests/security/` 3 (counts include parametrised cases). Tests that use synthetic
data label it as such (`tests/conftest.py::synthetic_ohlcv`). Synthetic data is never used for research results.
