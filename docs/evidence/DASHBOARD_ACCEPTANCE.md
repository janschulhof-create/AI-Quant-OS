# Dashboard acceptance (PR #13) — adversarial security review, corrections, verification

Date: 2026-12-13. Scope: FastAPI backend (`src/aiq/api/`), Next.js frontend (`frontend/`), authentication, RBAC,
audit persistence (migration 0005), kill-switch actions, Strategy Lab reproduction, deployment configuration.
Reviewed head before corrections: `216fdf1`. The final tested and merged commits are recorded in §7.

## 1. Findings reproduced and corrected
| # | Severity | Finding (reproduced how) | Correction | Test |
|---|---|---|---|---|
| F1 | High | Lockout race: the failure count was read outside the transaction that recorded the attempt, so parallel wrong logins could exceed 5 (design review; reproduced with parallel attempts) | check + verify + audit in one transaction under a database lock (`api_login`) | `test_concurrent_wrong_logins_never_exceed_the_lockout` (SQLite, 16 parallel), `test_concurrent_logins_respect_lockout_and_keep_one_audit_chain` (PostgreSQL, 30 parallel) |
| F2 | Medium | Account enumeration by timing: unknown users computed two scrypts (hash + verify), known users one | fixed dummy hash; every login costs exactly one scrypt; same message for unknown / disabled / wrong password | `test_unknown_and_known_users_cost_one_scrypt_and_share_the_message` |
| F3 | Medium | Bearer token in `sessionStorage` readable by any script (XSS → token theft) | `HttpOnly; SameSite=Strict; Secure` session cookie; double-submit CSRF header on every cookie-authenticated mutation; identity-only `sessionStorage`; bearer mode only for programmatic clients | `test_browser_session_is_httponly_cookie_and_csrf_is_enforced`; browser: cookies `HttpOnly/Secure/Strict`, engage with CSRF 200, without 403 |
| F4 | Medium | No password change and no session revocation on role change | `/api/auth/password` (current password required), admin reset / role change / enable; all revoke the user's sessions immediately | `test_password_role_changes_revoke_sessions_and_require_current_password`, `test_session_expiry_and_disable_revokes` |
| F5 | Medium | No Host allow-list: a localhost dashboard is reachable by DNS rebinding | `TrustedHostMiddleware` (`AIQ_API_ALLOWED_HOSTS`, default 127.0.0.1,localhost) | `test_host_header_allow_list_and_body_limit`; live server: `Host: evil.com` → 400 |
| F6 | Medium | Backtest reproduction unbounded (CPU per request, any caller rate) | one at a time (429), 6/user/min, 1 h cache, fingerprint validation; response states it is a reproduction, not evidence | `test_backtest_reproduction_is_bounded` |
| F7 | Medium | Concurrent use of one owner token: losers got HTTP 500 (unique-violation leaked as server error; still single use). Also a concurrent FIRST key-set pin raised 500 | nonce insert and first-use pin in savepoints; conflict → clean refusal (403) | `test_owner_token_is_consumed_exactly_once_under_concurrency` (PostgreSQL, 6 parallel; was `[200,403,403,403,403,500]` and `[500,500,200,500,500,500]`, now exactly one 200, rest 403; 4 repeated runs) |
| F8 | Low | Viewers saw the dashboard audit trail (who did what) in Operations | audit events admin-only; others see integrity status | `test_operations_hides_the_audit_trail_from_non_admins` |
| F9 | Low | No request-size limit; `/healthz` exposed internal check details to anonymous callers; unhandled errors not normalised | 64 KiB body limit (413), chunked → 411; `/healthz` returns only ok + live flag; generic 500 body | `test_host_header_allow_list_and_body_limit`, `test_security_headers_and_docs_disabled` |
| F10 | Low | LLM agents' hard-deny list did not name account/owner tools explicitly | `auth.*`, `users.*`, `owner.*` added to `HARD_DENY` | `test_agents_can_never_hold_account_or_owner_tools` |
| F11 | Low | Login form without `method` could submit credentials in the URL if used before hydration | `method="post"` on all forms | browser check |

## 2. Verified without change
- Password hashing: scrypt n=2^14, r=8, p=1, 32-byte output, `os.urandom(16)` salt per hash; constant-time compare.
- Session tokens: `secrets.token_urlsafe(32)` (256 bit), SHA-256 stored only, 12 h expiry, logout revocation, new
  token per login (no fixation). Role and active flag re-read on every request.
- RBAC enforced in the backend on every `/api` route (route enumeration test: anonymous 401 on all, viewer/operator
  403 on all admin routes, viewers cannot mutate). No route enables live trading / Full Autonomy / changes limits,
  thresholds or mandates (route-name test). Admins cannot change their own role or disable themselves.
- Kill switch: release needs admin AND a valid owner token; expired, wrong scope, forged signature, unknown key,
  revoked key and replay all refused; mode stays engaged (protective stops policy unchanged).
- Audit chain: hash over previous hash + canonical sorted-key JSON of the record; tampering detected (raw SQL update
  test); forks prevented (lock + UNIQUE `prev_hash`; PostgreSQL concurrency test keeps one intact chain);
  updates/deletes blocked by ORM guard and PostgreSQL trigger (tested) and `REVOKE` in `roles.sql`; no passwords or
  tokens in audit records (tested).
- Strategy Lab: holdout split rejected and an explicit guard refuses if any holdout bar reaches the reproduction;
  read-only (no ledger writes, no version changes, no thresholds); AI code never executed by the API (409).
  Re-run of `gen:7d47998c070dfce5` on the real database reproduced the ledgered validation metrics exactly.
- Frontend: React escaping only, no raw-HTML sinks; strict CSP with per-page script hashes (no `unsafe-inline`
  scripts); no CORS headers; `npm ci` from `package-lock.json`; `npm audit` 0 vulnerabilities; no secrets in
  `frontend/out` (pattern scan); `aiq secret-scan` 0 hits.

## 3. Invariants checked against `origin/main`
`git diff origin/main -- config/` is empty: validation thresholds, risk limits, LLM budget (2 USD/day, 30 USD/month),
`full_autonomy_mode: disabled`, `live_venue_available: false`, `max_capital_usd: 0` unchanged. Only additions and
edits in other files (no removed functionality: the files with deleted lines are CI, docs, `schema.py`
(model list) and `tool_gateway.py` (deny list extended)).

## 4. Repository configuration
Branch protection on `main` (set through the owner's authenticated `gh`, because this environment's proxy refuses
settings writes): before `{"checks":["lint","tests","security","docker"],"strict":true,"force":false,"del":false}`,
after `{"checks":["lint","tests","security","docker","frontend"],"strict":true,"force":false,"del":false}`
(verified via the API from this environment).

## 5. Deployment
Dashboard bound to `127.0.0.1:8000` (compose). Remote access: SSH tunnel or private network; optional HTTPS
reverse proxy `infrastructure/reverse-proxy/Caddyfile.example` (TLS, 64 KB body limit, forwarded-IP trust only for
the proxy). Never published unauthenticated.

## 6. Remaining limitations (not claimed as verified)
- Per-client login throttle is in-process (resets on restart; behind a proxy all clients share the proxy address
  unless `AIQ_API_FORWARDED_ALLOW_IPS` is set). The per-username lockout is database-backed.
- The audit chain detects modification but not truncation of its newest records by a database superuser (mitigated
  by the trigger, `REVOKE` and backups).
- No multi-factor authentication. The HTTPS reverse proxy is an example; it has not been deployed (no server
  authorisation).
- The browser check ran in headless Chromium against the local real database; other browsers were not tested.

## 7. Verification record
- Owner decision 2026-12-13 21:15 UTC: do not merge that night; prepare one merge (dashboard acceptance + Market
  Intelligence) for a joint review.
- Tested commit `c01ec3d` (security fixes `f4e69e6` + Market Intelligence): local `uv run pytest` on PostgreSQL 16 with
  real data 431 passed, 2 skipped; ruff, bandit (-ll), secret-scan clean. GitHub Actions on `c01ec3d`: lint, tests,
  security, docker, frontend (all required) success; market-data and intelligence (informational) success.
- The PR head after this commit only adds documentation and the informational CI summary step; its CI result and
  the merged commit are recorded after the owner's merge.
