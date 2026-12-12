# PROJECT_SPECIFICATION — AI Quant OS

Condensed, normative restatement of the owner's master specification (received 2026-12-12). Where this file and the
master specification differ, the master specification wins. Section numbers refer to the master specification.

## Purpose
An autonomous multi-agent quantitative research and paper-trading platform. Its long-term goal is sustainable
positive risk-adjusted returns after realistic costs, **demonstrated by reproducible evidence**. Profitability is never
assumed. If no reliable edge exists, the platform outputs NO TRADE and holds cash.

## Initial scope (§5)
- Crypto spot, long-only. Universe BTC and ETH (USDT pairs). Timeframes 1h, 4h, 1d.
- No leverage, margin, shorting, derivatives, martingale, unrestricted averaging down or HFT.
- Real-money trading is disabled by default and requires explicit owner authorization for a specific validated version.

## Architectural separation (§4)
AI research · deterministic computation · independent validation · portfolio · risk · execution · monitoring · UI.
AI agents never get execution privileges or credentials. Every executable order is approved by a deterministic Risk
Engine. The system fails closed.

## Lifecycle (§7)
DISCOVERED → SPECIFIED → IMPLEMENTED → BACKTESTED → VALIDATED → PAPER_TRADING → LIVE_CANDIDATE → LIVE_APPROVED →
ACTIVE → SUSPENDED → RETIRED, plus REJECTED and FAILED. Every transition is logged (time, version, actor, evidence, reason).

## Acceptance (§21)
The MVP runs an end-to-end research workflow on actual historical data, produces an independent validation verdict and
supports paper trading. It must stay functional when every strategy is rejected. See `docs/TEST_REPORT.md` for which
acceptance tests exist today.

## Phases (§22)
0 Discovery & architecture · 1 Core infrastructure · 2 Agent framework · 3 Strategy Factory · 4 Paper trading ·
5 Dashboard & operations · 6 Extended validation · 7 Controlled live readiness (no activation without approval).

## Assumptions made in Phases 0–1 (conservative, reversible)
| # | Assumption | Why | How to change |
|---|---|---|---|
| A1 | Binance spot public archive is the historical OHLCV source | Free, checksummed, long history, reachable from the build environment | `src/aiq/market_data/` adapter interface |
| A2 | Quote currency USDT; BTCUSDT and ETHUSDT | Most liquid spot pairs | `config/research.yaml` |
| A3 | Splits: dev 2018–2022, validation 2023–2024, holdout 2025-01 → | Chronological, roughly 5/2/2 years | New protocol version only |
| A4 | Costs 10 bps fee + 2 bps half-spread + 3 bps slippage per side | Binance base taker tier without discounts, conservative for majors | `config/research.yaml`, stress at 2x/3x |
| A5 | Own deterministic backtester for research; Freqtrade evaluated for paper execution in Phase 4 | See ARCHITECTURE ADR-002 | ADR |
| A6 | SQLite for local tests, PostgreSQL for the registry in dev and deployment | Zero-setup tests plus real Postgres guards | `AIQ_DATABASE_URL` |
| A7 | No LLM calls in Phases 0–1 | No approved API budget yet; the deterministic core must not depend on an LLM | Phase 2, owner approval |
| A8 | Operator jurisdiction and exchange account not yet known | Needed before any paper/live exchange connectivity | Owner input before Phase 4 |
