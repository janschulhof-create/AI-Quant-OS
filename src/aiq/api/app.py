"""FastAPI backend of the professional dashboard (spec §17, owner priorities 1-2).

Security model (adversarial review: docs/evidence/DASHBOARD_ACCEPTANCE.md)
- Browser sessions: HttpOnly + SameSite=Strict (+ Secure by default) cookie; the token is never visible to page
  scripts. State-changing requests with the cookie must carry the double-submit CSRF header. Programmatic clients may
  instead use `Authorization: Bearer` (login with `{"bearer": true}`), which is not CSRF-able.
- Role checks (viewer < operator < admin) in the backend on every route; denials are audited. Frontend visibility is
  not an authorisation boundary.
- Owner-only operations (kill-switch release) additionally need an Ed25519 owner-signed token: RBAC never replaces
  owner proof. There is NO route that enables live trading, Full Autonomy Mode, changes limits or thresholds.
- Host header allow-list (DNS rebinding), body size limit, no CORS, strict CSP with per-page script hashes,
  `no-store` on /api, generic error responses. OpenAPI docs only with AIQ_API_DOCS=1.
"""

import base64
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ..config import REPO_ROOT, Settings
from .auth import SESSION_TTL, AuthError, AuthService, RateLimited, Role
from .data import DashboardData

STATIC_DIR = REPO_ROOT / "frontend" / "out"
_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
        "form-action 'self'")
ENGAGE_MODES = ("HALT_NEW_ORDERS", "CANCEL_AND_HALT", "FLATTEN")
SESSION_COOKIE = "aiq_session"
CSRF_COOKIE = "aiq_csrf"
CSRF_HEADER = "x-csrf-token"
MAX_BODY_BYTES = 64 * 1024
BACKTEST_PER_USER_PER_MIN = 6
BACKTEST_CACHE_SECONDS = 3600


_INLINE_SCRIPT = re.compile(rb"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)


def html_csp(html: bytes) -> str:
    """CSP for one exported HTML page: the framework's inline bootstrap scripts are allowed by their SHA-256 hash only
    (no 'unsafe-inline' for scripts), so injected markup cannot run script."""
    hashes = sorted({"'sha256-" + base64.b64encode(hashlib.sha256(m).digest()).decode() + "'"
                     for m in _INLINE_SCRIPT.findall(html)})
    return _CSP.replace("script-src 'self'", "script-src 'self' " + " ".join(hashes) if hashes else "script-src 'self'")


class FrontendFiles(StaticFiles):
    """Serves the static Next.js export. HTML pages (also 304 revalidations) get a per-page hash-based CSP, cached per
    file, and are never stored by the browser so a stale page cannot meet a newer policy."""

    _cache: dict[str, tuple[float, str]] = {}

    def file_response(self, full_path, stat_result, scope, status_code=200):
        resp = super().file_response(full_path, stat_result, scope, status_code)
        fp = str(full_path)
        if fp.endswith(".html"):
            hit = self._cache.get(fp)
            if hit is None or hit[0] != stat_result.st_mtime:
                hit = (stat_result.st_mtime, html_csp(Path(fp).read_bytes()))
                self._cache[fp] = hit
            resp.headers["Content-Security-Policy"] = hit[1]
            resp.headers["Cache-Control"] = "no-store"
        return resp


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)
    bearer: bool = False            # programmatic client: return the token instead of setting a cookie


class PasswordBody(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=1, max_length=1024)


class RoleBody(BaseModel):
    role: str


class ResetBody(BaseModel):
    new_password: str = Field(min_length=1, max_length=1024)


class EngageBody(BaseModel):
    mode: str
    reason: str = Field(min_length=3, max_length=500)


class ReleaseBody(BaseModel):
    reason: str = Field(min_length=3, max_length=500)
    owner_token: str = Field(min_length=10, max_length=20000)


class NewUserBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    role: str
    password: str = Field(min_length=1, max_length=1024)


def create_app(settings: Settings | None = None, sf=None, *, static_dir: Path | None = STATIC_DIR,
               clock=None) -> FastAPI:
    from ..registry.db import make_session_factory
    from ..schema import load_all_models
    load_all_models()
    settings = settings or Settings()
    if settings.live_trading_enabled:
        raise PermissionError("the dashboard API refuses to run with live trading enabled")
    sf = sf or make_session_factory(settings.database_url, pool_pre_ping=True)
    kw = {"clock": clock} if clock else {}
    auth = AuthService(sf, **kw)
    data = DashboardData(settings, sf, **kw)
    docs = os.environ.get("AIQ_API_DOCS") == "1"
    secure_cookie = os.environ.get("AIQ_API_COOKIE_SECURE", "1") != "0"
    allowed_hosts = [h.strip() for h in os.environ.get("AIQ_API_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
                     if h.strip()]
    app = FastAPI(title="AI Quant OS", docs_url="/api/docs" if docs else None, redoc_url=None,
                  openapi_url="/api/openapi.json" if docs else None)
    app.state.auth, app.state.data, app.state.sf = auth, data, sf

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            cl = request.headers.get("content-length")
            if "chunked" in request.headers.get("transfer-encoding", "").lower():
                return JSONResponse({"detail": "Content-Length required"}, status_code=411)
            if cl is not None and (not cl.isdigit() or int(cl) > MAX_BODY_BYTES):
                return JSONResponse({"detail": "request body too large"}, status_code=413)
        try:
            resp = await call_next(request)
        except Exception:  # noqa: BLE001 - never leak internals; details stay in the server log
            import logging
            logging.getLogger("aiq.api").exception("unhandled error on %s", request.url.path)
            resp = JSONResponse({"detail": "internal error"}, status_code=500)
        resp.headers.setdefault("Content-Security-Policy", _CSP)
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        if secure_cookie:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.url.path.startswith("/api"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)   # outermost: DNS-rebinding defence

    @app.exception_handler(AuthError)
    async def _auth_error(_req: Request, exc: AuthError):
        return JSONResponse({"detail": str(exc)}, status_code=401)

    @app.exception_handler(RateLimited)
    async def _rate_limited(_req: Request, exc: RateLimited):
        return JSONResponse({"detail": str(exc)}, status_code=429, headers={"Retry-After": "60"})

    def _credentials(request: Request) -> tuple[str, bool]:
        """(token, via_cookie). A bearer header wins; otherwise the HttpOnly session cookie."""
        h = request.headers.get("authorization", "")
        if h.lower().startswith("bearer "):
            return h[7:].strip(), False
        c = request.cookies.get(SESSION_COOKIE, "")
        if c:
            return c, True
        raise AuthError("not signed in")

    def current_user(request: Request) -> dict:
        token, via_cookie = _credentials(request)
        user = auth.resolve(token)
        if via_cookie and request.method not in ("GET", "HEAD", "OPTIONS"):
            sent, cookie = request.headers.get(CSRF_HEADER, ""), request.cookies.get(CSRF_COOKIE, "")
            if not sent or not cookie or not hmac.compare_digest(sent, cookie):
                auth.audit(user["username"], "csrf", "denied", {"path": request.url.path})
                raise HTTPException(403, "missing or invalid CSRF token")
        return user

    def require(role: Role):
        def dep(request: Request, user: Annotated[dict, Depends(current_user)]) -> dict:
            if Role[user["role"]] < role:
                auth.audit(user["username"], "access", "denied", {"path": request.url.path, "needs": role.name})
                raise HTTPException(403, f"requires role {role.name}")
            return user
        return dep

    Viewer = Annotated[dict, Depends(require(Role.viewer))]
    Operator = Annotated[dict, Depends(require(Role.operator))]
    Admin = Annotated[dict, Depends(require(Role.admin))]

    def _client(request: Request) -> str:
        return request.client.host if request.client else ""

    def _set_cookies(resp: Response, token: str, max_age: int) -> None:
        resp.set_cookie(SESSION_COOKIE, token, max_age=max_age, httponly=True, secure=secure_cookie,
                        samesite="strict", path="/")
        resp.set_cookie(CSRF_COOKIE, secrets.token_urlsafe(32), max_age=max_age, httponly=False,
                        secure=secure_cookie, samesite="strict", path="/")

    # ---- health and auth ---------------------------------------------------------------------------------------
    @app.get("/healthz")
    def healthz():
        from ..monitoring.health import check_health
        h = check_health(settings.database_url, orchestrator=False)
        return JSONResponse({"ok": bool(h["healthy"]), "live_trading": "disabled"},
                            status_code=200 if h["healthy"] else 503)

    @app.post("/api/auth/login")
    def login(body: LoginBody, request: Request, response: Response):
        out = auth.login(body.username, body.password, client=_client(request))
        if body.bearer:
            return out
        _set_cookies(response, out.pop("token"), int(SESSION_TTL.total_seconds()))
        return out

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response, _user: Viewer):
        auth.logout(_credentials(request)[0])
        response.delete_cookie(SESSION_COOKIE, path="/")
        response.delete_cookie(CSRF_COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/auth/me")
    def me(user: Viewer):
        return {**user, "permissions": {"engage_kill_switch": Role[user["role"]] >= Role.operator,
                                        "manage_users": Role[user["role"]] >= Role.admin,
                                        "release_kill_switch": "admin + owner-signed token"}}

    @app.post("/api/auth/password")
    def change_password(body: PasswordBody, request: Request, response: Response, user: Viewer):
        try:
            auth._check_password(body.new_password)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        try:
            auth.login(user["username"], body.current_password, client=_client(request))  # re-authentication
        except AuthError as exc:
            raise HTTPException(403, "current password is wrong") from exc
        try:
            auth.set_password(user["username"], body.new_password, user["username"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        response.delete_cookie(SESSION_COOKIE, path="/")
        response.delete_cookie(CSRF_COOKIE, path="/")
        return {"ok": True, "detail": "password changed; all sessions were signed out"}

    # ---- dashboard modules (read-only) -------------------------------------------------------------------------
    @app.get("/api/command-center")
    def command_center(_u: Viewer):
        return data.command_center()

    @app.get("/api/agents")
    def agents(_u: Viewer):
        return data.agents()

    @app.get("/api/strategies")
    def strategies(_u: Viewer):
        return data.strategies()

    @app.get("/api/strategies/{strategy_id}")
    def strategy(strategy_id: str, _u: Viewer):
        out = data.strategy_detail(strategy_id)
        if out is None:
            raise HTTPException(404, "unknown strategy")
        return out

    bt_lock = threading.BoundedSemaphore(1)          # at most one reproduction computing at a time
    bt_cache: dict[tuple[str, str], tuple[float, dict]] = {}
    bt_hits: dict[str, list[float]] = {}

    @app.get("/api/research/candidates/{fingerprint}/backtest")
    def candidate_backtest(fingerprint: str, user: Viewer, split: str = "validation"):
        """Deterministic REPRODUCTION of an already ledgered grammar candidate (development or validation split):
        read-only, never the holdout, never a new trial or ledger entry, never selection evidence. Bounded: one
        computation at a time, per-user rate limit, 1 h result cache."""
        if split not in ("development", "validation"):
            raise HTTPException(400, "only the development or validation split can be displayed")
        if not re.fullmatch(r"[0-9A-Za-z:_.-]{1,64}", fingerprint):
            raise HTTPException(404, "unknown candidate")
        now = time.monotonic()
        hit = bt_cache.get((fingerprint, split))
        if hit and now - hit[0] < BACKTEST_CACHE_SECONDS:
            return {**hit[1], "cached": True}
        q = [t for t in bt_hits.get(user["username"], []) if now - t < 60]
        if len(q) >= BACKTEST_PER_USER_PER_MIN:
            raise HTTPException(429, "backtest reproduction rate limit reached; try again in a minute")
        bt_hits[user["username"]] = q + [now]
        if not bt_lock.acquire(blocking=False):
            raise HTTPException(429, "another backtest reproduction is running; try again shortly")
        try:
            out = data.candidate_backtest(fingerprint, split)
        except LookupError as exc:
            raise HTTPException(409, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(409, "dataset not available on this server") from exc
        finally:
            bt_lock.release()
        if out is None:
            raise HTTPException(404, "unknown candidate")
        if len(bt_cache) > 200:
            bt_cache.clear()
        bt_cache[(fingerprint, split)] = (now, out)
        return {**out, "cached": False}

    @app.get("/api/portfolio")
    def portfolio(_u: Viewer):
        return data.portfolio()

    @app.get("/api/trading/paper")
    def paper(_u: Viewer):
        return data.paper_trading()

    @app.get("/api/holding")
    def holding(_u: Viewer):
        from ..portfolio.holding import HoldingAccount
        return HoldingAccount(sf, settings.config_dir).status()

    @app.get("/api/trading/live")
    def live(_u: Viewer):
        return data.live_trading()

    @app.get("/api/risk")
    def risk(_u: Viewer):
        return data.risk()

    @app.get("/api/operations")
    def operations(user: Viewer):
        # the dashboard audit trail itself (who did what) is admin-only; others see its integrity status
        events = auth.audit_log(100) if Role[user["role"]] >= Role.admin else []
        return data.operations(events, auth.verify_audit())

    @app.get("/api/intelligence")
    def intelligence(_u: Viewer, category: str | None = None, limit: int = 200):
        from .intel import intelligence_view
        if category is not None and not re.fullmatch(r"[a-z_]{1,32}", category):
            raise HTTPException(400, "invalid category")
        return intelligence_view(sf, settings.config_dir, limit=max(1, min(limit, 500)), category=category)

    # ---- actions -------------------------------------------------------------------------------------------------
    def _kill():
        from ..risk.persistence import PersistentKillSwitch
        from ..security.owner_auth import OwnerVerifier
        return PersistentKillSwitch(sf, scope=f"paper:{data.account}", verifier=OwnerVerifier(settings.config_dir, sf))

    @app.post("/api/risk/kill-switch/engage")
    def engage(body: EngageBody, user: Operator):
        from ..risk.engine import Mode
        if body.mode not in ENGAGE_MODES:
            raise HTTPException(400, f"mode must be one of {list(ENGAGE_MODES)}")
        ks = _kill()
        ks.engage(Mode(body.mode), f"api:{user['username']}"[:64], body.reason)
        mode = ks.refresh().value
        auth.audit(user["username"], "kill_switch.engage", "ok", {"requested": body.mode, "mode": mode,
                                                                   "reason": body.reason})
        return {"mode": mode}

    @app.post("/api/risk/kill-switch/release")
    def release(body: ReleaseBody, user: Admin):
        ks = _kill()
        try:
            ks.release("owner", f"{body.reason} (submitted by {user['username']})", body.owner_token)
        except PermissionError as exc:
            auth.audit(user["username"], "kill_switch.release", "denied", {"reason": str(exc)[:300]})
            raise HTTPException(403, f"refused: {exc}") from exc
        auth.audit(user["username"], "kill_switch.release", "ok", {"reason": body.reason})
        return {"mode": ks.refresh().value}

    # ---- administration ------------------------------------------------------------------------------------------
    @app.get("/api/admin/users")
    def users(_u: Admin):
        return {"users": auth.users()}

    @app.post("/api/admin/users")
    def add_user(body: NewUserBody, user: Admin):
        try:
            auth.add_user(body.username, body.role, body.password, created_by=user["username"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/admin/users/{username}/disable")
    def disable_user(username: str, user: Admin):
        if username == user["username"]:
            raise HTTPException(400, "an admin cannot disable their own account")
        try:
            auth.set_active(username, False, user["username"])
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/admin/users/{username}/enable")
    def enable_user(username: str, user: Admin):
        try:
            auth.set_active(username, True, user["username"])
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/admin/users/{username}/role")
    def set_role(username: str, body: RoleBody, user: Admin):
        if username == user["username"]:
            raise HTTPException(400, "an admin cannot change their own role")
        try:
            auth.set_role(username, body.role, user["username"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/admin/users/{username}/password")
    def reset_password(username: str, body: ResetBody, user: Admin):
        try:
            auth.set_password(username, body.new_password, user["username"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "detail": "password reset; the user's sessions were revoked"}

    @app.get("/api/admin/audit")
    def audit(_u: Admin, limit: int = 500):
        ok, n = auth.verify_audit()
        return {"intact": ok, "records": n, "events": auth.audit_log(max(1, min(limit, 5000)))}

    if static_dir is not None and static_dir.is_dir():
        app.mount("/", FrontendFiles(directory=static_dir, html=True), name="frontend")
    return app


def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    import uvicorn
    trusted = os.environ.get("AIQ_API_FORWARDED_ALLOW_IPS", "")    # set only to the reverse proxy's address
    uvicorn.run(create_app(), host=host, port=port, proxy_headers=bool(trusted), forwarded_allow_ips=trusted or None,
                server_header=False, date_header=False, log_level="info", timeout_keep_alive=5,
                limit_concurrency=64, h11_max_incomplete_event_size=16 * 1024)
