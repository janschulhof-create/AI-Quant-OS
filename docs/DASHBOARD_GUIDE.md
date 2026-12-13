# Dashboard (FastAPI + Next.js) — operator guide

The professional dashboard (spec §17, owner priorities 1 and 2) replaces the interim stdlib dashboard
(`aiq dashboard`, still available). Backend: `src/aiq/api/` (FastAPI). Frontend: `frontend/` (Next.js 16, React 19,
TypeScript, TradingView lightweight-charts), exported as static files and served by the backend on the same origin.

## Modules
| Module | Route | API | Content (all from the platform database / config; nothing synthesised) |
|---|---|---|---|
| Command Center | `/` | `/api/command-center` | system output (NO TRADE / trading), paper equity curve, P&L, exposure, drawdown, kill switch, AI availability and spend vs caps, strategy states, task queue, alerts |
| AI Agents | `/agents/` | `/api/agents` | roster with granted tools, status, runs/failures, token budgets; LLM calls, tokens, cost, latency per agent and model (today / month / all time); queue; recent tasks; LLM errors |
| Strategy Lab | `/strategies/`, `/strategies/detail/?id=` | `/api/strategies`, `/api/strategies/{id}`, `/api/research/candidates/{fp}/backtest?split=` | registry, research candidates, AI-written strategies, lifecycle transitions; per strategy: hypothesis, experiment ledger, versions, critic verdict and a deterministic backtest re-run (equity, drawdown, trades) on the development or validation split |
| Portfolio | `/portfolio/` | `/api/portfolio` | holdings, allocation vs limits, strategy contribution, strategy correlation |
| Paper Trading | `/paper/` | `/api/trading/paper` | enrolments, orders, fills, venue balances, reconciliation, execution events — labelled SIMULATED |
| Live Trading | `/live/` | `/api/trading/live` | always disabled (`live_venue_available: false`, authorised capital 0); no control can enable it |
| Risk Center | `/risk/` | `/api/risk` | limits (read-only), remaining capacity (daily loss, drawdown, exposure), kill switch with history, rejected orders, warnings |
| Operations | `/operations/` | `/api/operations` | health, data freshness, research connectors, tasks, schedule, failures, experiment-ledger and API-audit hash-chain verification, holdout access count, lifecycle audit |
| Administration (admin) | `/admin/` | `/api/admin/users`, `/api/admin/audit` | users, roles, disable (revokes sessions), audit log |

The backtest view never shows the holdout (the API rejects `split=holdout`), is not ledgered as a new trial and is
not used for selection. For validation it also shows the ledgered result; the re-run reproduced the ledger exactly
on the real database (candidate `gen:7d47998c070dfce5`, 2026-12-13). AI-written code strategies run only inside the
research sandbox, so their backtest is shown from the ledger, not re-run in the API.

## Authentication and roles
- No default account and no sign-up. Create users on the server: `aiq user add <name> --role viewer|operator|admin`
  (password prompted twice, min. 12 characters, never on the command line). `aiq user list`, `aiq user disable <name>`.
- Passwords: scrypt (n=2^14, r=8, p=1, 16-byte salt). Sessions: random 256-bit bearer tokens, only their SHA-256 is
  stored, 12 h lifetime, revoked on logout or when the user is disabled. The browser keeps the token in
  `sessionStorage` (cleared when the tab closes) and sends it as a header, not a cookie (no CSRF surface).
- Brute force: 5 failed logins for a username within 15 minutes lock it for 15 minutes (counted from the audit log, so
  it survives restarts and is shared by all workers). Unknown users take as long as known ones.
- Roles: **viewer** reads every module; **operator** can also engage the kill switch (HALT_NEW_ORDERS,
  CANCEL_AND_HALT, FLATTEN — all keep protective stops); **admin** can also manage users and read the audit log.
- Owner-only operations stay owner-only: releasing the kill switch needs the admin role AND an Ed25519 owner-signed
  `kill_switch.release` token for the paper scope (single use). There is no route that enables live trading or Full
  Autonomy Mode, or changes limits, thresholds or mandates.
- Audit: logins (ok / failed / locked), logout, every denied request, user changes and kill-switch actions go to
  `api_audit`, hash-chained and append-only (ORM guard + PostgreSQL trigger + `REVOKE` in `roles.sql`).

## Security headers
CSP `default-src 'self'` without `unsafe-inline` for scripts: the exported pages' inline bootstrap scripts are allowed
only by their SHA-256 hashes, computed per page by the backend (also on 304 revalidations; HTML is `no-store`).
`frame-ancestors 'none'`, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: no-referrer`; `/api` responses are
`no-store`. OpenAPI docs are off unless `AIQ_API_DOCS=1`. The API refuses to start with live trading enabled.

## Running
- Docker Compose: service `web` on `127.0.0.1:8000` (image built in two stages: Node builds the static export, the
  runtime image has no Node.js). Reach it through an SSH tunnel (`ssh -L 8000:127.0.0.1:8000 server`) or a TLS reverse
  proxy; do not publish port 8000 directly.
- Local: `cd frontend && npm ci && npm run build`, then `uv run aiq api` → <http://127.0.0.1:8000/>.
  Frontend development: `uv run aiq api` plus `npm run dev` (port 3000, `/api` forwarded to 8000).

## Tests and evidence
`tests/unit/test_api_dashboard.py` (12): login/logout, no default accounts, password storage and policy, lockout and
its expiry, session expiry, disable revokes sessions, RBAC matrix with audited denials, kill-switch release needs an
owner signature (admin alone refused, replay refused), audit append-only and tamper evident, all modules on an empty
database, modules reflect seeded rows, provider ids never exposed, security headers, live settings refused.
Browser check on the real local database (headless Chromium, all 9 pages, login, strategy detail and backtest):
no console or CSP errors (2026-12-13).
