"""FastAPI backend of the professional dashboard (spec §17, owner priorities 1-2).

Security model
- Every /api route except /api/auth/login and /healthz needs a bearer session token (`Authorization: Bearer ...`);
  tokens are not cookies, so cross-site requests cannot ride on a browser session (no CSRF surface).
- Role checks (viewer < operator < admin) on every route; denials are written to the hash-chained audit log.
- Owner-only operations (kill-switch release) additionally need an Ed25519 owner-signed token: RBAC never replaces
  owner proof. There is NO route that enables live trading, Full Autonomy Mode, changes limits or thresholds.
- Paper trading data is labelled SIMULATED; the live module always reports "disabled".
- Strict security headers (CSP without inline scripts, no framing, no referrer), `Cache-Control: no-store` on /api.
- OpenAPI docs are off unless AIQ_API_DOCS=1 (local development).
"""

import base64
import hashlib
import os
import re
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..config import REPO_ROOT, Settings
from .auth import AuthError, AuthService, Role
from .data import DashboardData

STATIC_DIR = REPO_ROOT / "frontend" / "out"
_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
        "form-action 'self'")
ENGAGE_MODES = ("HALT_NEW_ORDERS", "CANCEL_AND_HALT", "FLATTEN")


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
    app = FastAPI(title="AI Quant OS", docs_url="/api/docs" if docs else None, redoc_url=None,
                  openapi_url="/api/openapi.json" if docs else None)
    app.state.auth, app.state.data, app.state.sf = auth, data, sf

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("Content-Security-Policy", _CSP)
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.url.path.startswith("/api"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.exception_handler(AuthError)
    async def _auth_error(_req: Request, exc: AuthError):
        return JSONResponse({"detail": str(exc)}, status_code=401, headers={"WWW-Authenticate": "Bearer"})

    def _token(request: Request) -> str:
        h = request.headers.get("authorization", "")
        if not h.lower().startswith("bearer ") or len(h) < 20:
            raise AuthError("missing bearer token")
        return h[7:].strip()

    def current_user(request: Request) -> dict:
        return auth.resolve(_token(request))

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

    # ---- health and auth ---------------------------------------------------------------------------------------
    @app.get("/healthz")
    def healthz():
        from ..monitoring.health import check_health
        h = check_health(settings.database_url, orchestrator=False)
        return JSONResponse({"ok": bool(h["healthy"]), "checks": h["checks"], "live_trading": "disabled"},
                            status_code=200 if h["healthy"] else 503)

    @app.post("/api/auth/login")
    def login(body: LoginBody, request: Request):
        return auth.login(body.username, body.password, client=_client(request))

    @app.post("/api/auth/logout")
    def logout(request: Request, _user: Viewer):
        auth.logout(_token(request))
        return {"ok": True}

    @app.get("/api/auth/me")
    def me(user: Viewer):
        return {**user, "permissions": {"engage_kill_switch": Role[user["role"]] >= Role.operator,
                                        "manage_users": Role[user["role"]] >= Role.admin,
                                        "release_kill_switch": "admin + owner-signed token"}}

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

    @app.get("/api/research/candidates/{fingerprint}/backtest")
    def candidate_backtest(fingerprint: str, _u: Viewer, split: str = "validation"):
        if split not in ("development", "validation"):
            raise HTTPException(400, "only the development or validation split can be displayed")
        try:
            out = data.candidate_backtest(fingerprint, split)
        except LookupError as exc:
            raise HTTPException(409, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(409, f"dataset not available: {exc}") from exc
        if out is None:
            raise HTTPException(404, "unknown candidate")
        return out

    @app.get("/api/portfolio")
    def portfolio(_u: Viewer):
        return data.portfolio()

    @app.get("/api/trading/paper")
    def paper(_u: Viewer):
        return data.paper_trading()

    @app.get("/api/trading/live")
    def live(_u: Viewer):
        return data.live_trading()

    @app.get("/api/risk")
    def risk(_u: Viewer):
        return data.risk()

    @app.get("/api/operations")
    def operations(_u: Viewer):
        return data.operations(auth.audit_log(100), auth.verify_audit())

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

    @app.get("/api/admin/audit")
    def audit(_u: Admin, limit: int = 500):
        ok, n = auth.verify_audit()
        return {"intact": ok, "records": n, "events": auth.audit_log(max(1, min(limit, 5000)))}

    if static_dir is not None and static_dir.is_dir():
        app.mount("/", FrontendFiles(directory=static_dir, html=True), name="frontend")
    return app


def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    import uvicorn
    uvicorn.run(create_app(), host=host, port=port, proxy_headers=False, server_header=False, log_level="info")
