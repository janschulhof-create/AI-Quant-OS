# Dashboard (FastAPI + Next.js) — operator guide

The professional dashboard (spec §17, owner priorities 1 and 2) replaces the interim stdlib dashboard
(`aiq dashboard`, still available). Backend: `src/aiq/api/` (FastAPI). Frontend: `frontend/` (Next.js 16, React 19,
TypeScript, TradingView lightweight-charts), exported as static files and served by the backend on the same origin.

## Modules
| Module | Route | API | Content (all from the platform database / config; nothing synthesised) |
|---|---|---|---|
| Overview (Přehled) | `/` | `/api/holding`, `/api/command-center`, `/api/operations` | market holding account first, then system state, alerts and AI spend; for the strategies: system output (NO TRADE / trading), paper equity curve, P&L, exposure, drawdown, kill switch, AI availability and spend vs caps, strategy states, task queue, alerts |
| Market Holding (Účet 60/40) | `/holding/` | `/api/holding` | value, chart with periods and a comparison with equities only, composition and drift band, trades, day by day |
| AI Agents | `/agents/` | `/api/agents` | roster with granted tools, status, runs/failures, token budgets; LLM calls, tokens, cost, latency per agent and model (today / month / all time); queue; recent tasks; LLM errors |
| Strategy Lab | `/strategies/`, `/strategies/detail/?id=` | `/api/strategies`, `/api/strategies/{id}`, `/api/research/candidates/{fp}/backtest?split=` | registry, research candidates, AI-written strategies, lifecycle transitions; per strategy: hypothesis, experiment ledger, versions, critic verdict and a deterministic backtest re-run (equity, drawdown, trades) on the development or validation split |
| Portfolio | `/portfolio/` | `/api/portfolio` | holdings, allocation vs limits, strategy contribution, strategy correlation |
| Paper Trading | `/paper/` | `/api/trading/paper` | enrolments, orders, fills, venue balances, reconciliation, execution events — labelled SIMULATED |
| Live Trading | `/live/` | `/api/trading/live` | always disabled (`live_venue_available: false`, authorised capital 0); no control can enable it |
| Risk Center | `/risk/` | `/api/risk` | limits (read-only), remaining capacity (daily loss, drawdown, exposure), kill switch with history, rejected orders, warnings |
| Operations | `/operations/` | `/api/operations` | health, data freshness, research connectors, tasks, schedule, failures, experiment-ledger and API-audit hash-chain verification, holdout access count, lifecycle audit |
| Administration (admin) | `/admin/` | `/api/admin/users`, `/api/admin/audit` | users, roles, disable (revokes sessions), audit log |

The interface is in Czech (`frontend/lib/cs.ts` names the states; the original code is in the tooltip); codes and messages from
the backend stay in English. Times are local to the viewer, the row detail shows the stored UTC values. Light or dark theme
follows the computer until the button is used. A red mark in the top bar means that data on screen could not be refreshed.

The backtest view never shows the holdout (the API rejects `split=holdout`), is not ledgered as a new trial and is
not used for selection. For validation it also shows the ledgered result; the re-run reproduced the ledger exactly
on the real database (candidate `gen:7d47998c070dfce5`, 2026-12-13). AI-written code strategies run only inside the
research sandbox, so their backtest is shown from the ledger, not re-run in the API.

## Authentication and roles
- No default account and no sign-up. Create users on the server: `aiq user add <name> --role viewer|operator|admin`
  (password prompted twice, min. 12 characters, never on the command line). `aiq user list`, `aiq user disable|enable
  <name>`. Admins can also change roles, reset passwords and disable users in the Administration page; every user can
  change their own password (Account page, current password required).
- Passwords: scrypt (n=2^14, r=8, p=1, 32-byte key, unique random 16-byte salt per hash).
- Sessions: 256-bit random tokens (`secrets.token_urlsafe(32)`), only their SHA-256 is stored, 12 h lifetime. The
  browser receives the token ONLY as an `HttpOnly; SameSite=Strict; Secure` cookie (page scripts cannot read it);
  `sessionStorage` keeps just the display identity. Every state-changing request authenticated by the cookie must
  carry the double-submit CSRF header (`X-CSRF-Token` = `aiq_csrf` cookie, constant-time compared); missing or
  wrong → 403 and an audit entry. Programmatic clients may log in with `{"bearer": true}` and use
  `Authorization: Bearer` (not CSRF-able). A new token is issued on every login (no fixation).
- Revocation: logout revokes the session; disabling a user, changing their role or password revokes all their
  sessions immediately; the user's role and active flag are re-read from the database on every request.
- Brute force: 5 failed logins per username within 15 minutes lock it for 15 minutes. The check, the password
  verification and the audit record happen in one transaction under a database lock, so concurrent attempts cannot
  exceed the limit (tested on PostgreSQL with 30 parallel attempts). Additionally 30 attempts per client address
  per 5 minutes (in-process; `429`). Unknown, disabled and wrong-password logins return the same message and cost
  exactly one scrypt computation (no enumeration by message or timing).
- Roles: **viewer** reads every module; **operator** can also engage the kill switch (HALT_NEW_ORDERS,
  CANCEL_AND_HALT, FLATTEN — all keep protective stops); **admin** can also manage users and read the audit trail
  (non-admins see only its integrity status). Admins cannot change their own role or disable themselves.
- Owner-only operations stay owner-only: releasing the kill switch needs the admin role AND an Ed25519 owner-signed
  `kill_switch.release` token for the paper scope (single use; expired, wrong-scope, forged, unknown-key and
  revoked-key tokens are refused; concurrent use succeeds exactly once). There is no route that enables live trading
  or Full Autonomy Mode, or changes limits, thresholds or mandates. LLM agents can never be granted `auth.*`,
  `users.*` or `owner.*` tools (`HARD_DENY` in `agents/tool_gateway.py`).
- Audit: logins (ok / failed / locked), logout, CSRF and role denials, user changes and kill-switch actions go to
  `api_audit`: each record hashes the previous hash plus its canonical content (sorted-key JSON); a database lock
  and a UNIQUE index on `prev_hash` prevent forks; ORM guard + PostgreSQL trigger + `REVOKE` in `roles.sql` prevent
  updates and deletions. Passwords and tokens are never recorded (tested).

## Security headers and limits
CSP `default-src 'self'` without `unsafe-inline` for scripts: the exported pages' inline bootstrap scripts are allowed
only by their SHA-256 hashes, computed per page by the backend (also on 304 revalidations; HTML is `no-store`).
`frame-ancestors 'none'`, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: no-referrer`, COOP/CORP same-origin,
HSTS (when cookies are Secure); `/api` responses are `no-store`. No CORS headers (cross-origin reads blocked). Host
header allow-list (`AIQ_API_ALLOWED_HOSTS`, default `127.0.0.1,localhost`: DNS-rebinding defence). Request bodies
over 64 KiB → 413, chunked bodies → 411; uvicorn: 64 concurrent connections, 5 s keep-alive, no server header.
Unhandled errors return a generic `internal error` (details only in the server log). React escapes all rendered
text; the frontend uses no raw-HTML sinks. OpenAPI docs are off unless `AIQ_API_DOCS=1`. The API refuses to start
with live trading enabled.

## Backtest reproduction limits
`/api/research/candidates/{fp}/backtest` is a deterministic REPRODUCTION of an already ledgered grammar candidate:
read-only, development or validation split only (holdout rejected, and the code refuses if any holdout bar reaches
it), no ledger entry, no new trial, no optimisation, never selection evidence (stated in the response's `evidence`
field). AI-written code is never executed by the API (sandbox only). Bounded: one computation at a time (429
otherwise), 6 per user per minute, 1 h cache (`cached: true`).

## Running
- Docker Compose: service `web` on `127.0.0.1:8000` (image built in two stages: Node builds the static export, the
  runtime image has no Node.js). Default remote access: SSH tunnel (`ssh -L 8000:127.0.0.1:8000 server`) or a private
  network (WireGuard/Tailscale). Optional public access only via HTTPS:
  `infrastructure/reverse-proxy/Caddyfile.example` (automatic TLS, 64 KB body limit), then set
  `AIQ_API_ALLOWED_HOSTS` and `AIQ_API_FORWARDED_ALLOW_IPS` on `web`. Never publish port 8000 directly.
- Plain-http local use outside a browser's localhost exception needs `AIQ_API_COOKIE_SECURE=0` (development only).
- Local: `cd frontend && npm ci && npm run build`, then `uv run aiq api` → <http://127.0.0.1:8000/>.
  Frontend development: `uv run aiq api` plus `npm run dev` (port 3000, `/api` forwarded to 8000).

## Tests and evidence
`tests/unit/test_api_dashboard.py` (24) and `tests/integration/test_api_postgres.py` (2, PostgreSQL concurrency) —
see `docs/evidence/DASHBOARD_ACCEPTANCE.md`. Original 12: login/logout, no default accounts, password storage and policy, lockout and
its expiry, session expiry, disable revokes sessions, RBAC matrix with audited denials, kill-switch release needs an
owner signature (admin alone refused, replay refused), audit append-only and tamper evident, all modules on an empty
database, modules reflect seeded rows, provider ids never exposed, security headers, live settings refused.
Browser check on the real local database (headless Chromium, all 9 pages, login, strategy detail and backtest):
no console or CSP errors (2026-12-13).
