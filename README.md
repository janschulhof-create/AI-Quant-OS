# AI Quant OS

Multi-agent quantitative research and paper-trading platform for crypto spot (BTC, ETH; long-only, no leverage).
Status: **Phase 2 complete** (deterministic research core + agent framework). LLM calls are implemented but switched off;
paper trading and dashboard come later.
Real-money trading is disabled and cannot be enabled without explicit owner authorization.

## Quick start
```bash
uv sync
uv run aiq data-build                      # download + verify Binance archives (BTC/ETH, 1h/4h/1d)
uv run pytest                               # 102 tests; set AIQ_TEST_DATABASE_URL for Postgres tests
export AIQ_DATABASE_URL=postgresql+psycopg://aiq:<pw>@localhost:5432/aiq   # or default SQLite
uv run aiq research                         # end-to-end research → reports/research_run_*.json
uv run python scripts/render_backtest_report.py
uv run aiq verify-ledger
uv run aiq orchestrator                     # runs forever: scheduler, task workers and the continuous research loop
uv run aiq status
```
`docker compose up -d postgres` starts a local PostgreSQL (set `AIQ_POSTGRES_PASSWORD` in `.env`).

## Latest result
42 strategy × symbol × timeframe jobs and 480 development configurations: **all REJECTED → system output NO TRADE**.
See [docs/BACKTEST_REPORT.md](docs/BACKTEST_REPORT.md).

The Continuous Autonomous Research Loop keeps going after NO TRADE: it analyses why strategies failed, generates new,
distinct ones from a strategy grammar, validates them with the same gates and schedules the next cycle itself.
Evidence from a real-data run with a forced crash: [docs/evidence/AUTONOMY_EVIDENCE.md](docs/evidence/AUTONOMY_EVIDENCE.md).

## Docs
[Specification](docs/PROJECT_SPECIFICATION.md) · [Architecture](docs/ARCHITECTURE.md) · [Plan](docs/IMPLEMENTATION_PLAN.md) ·
[Methodology](docs/RESEARCH_METHODOLOGY.md) · [Risk](docs/RISK_POLICY.md) · [Security](docs/SECURITY.md) ·
[Data](docs/DATA_SOURCES.md) · [Agents](docs/AGENT_DEFINITIONS.md) · [Connectors](docs/CONNECTORS.md) ·
[Tests](docs/TEST_REPORT.md) · [Runbook](docs/OPERATIONS_RUNBOOK.md) · [Progress](PROGRESS.md) · [Changelog](CHANGELOG.md)
