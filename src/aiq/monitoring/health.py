"""Liveness / readiness checks for containers and monitoring (no secrets in the output)."""
from __future__ import annotations

import os
import tempfile
import time

from sqlalchemy import create_engine, text

DEFAULT_HEARTBEAT = os.path.join(tempfile.gettempdir(), "aiq-orchestrator.heartbeat")


def check_health(database_url: str, orchestrator: bool = False, max_age: float = 180.0,
                 heartbeat_path: str = DEFAULT_HEARTBEAT) -> dict:
    out: dict = {"healthy": True, "checks": {}}
    eng = create_engine(database_url, future=True, pool_pre_ping=True)
    try:
        with eng.connect() as c:
            c.execute(text("SELECT 1"))
        out["checks"]["database"] = "ok"
        if eng.dialect.name == "postgresql":
            from ..dbmigrate import current_revision, head_revision
            cur, head = current_revision(eng), head_revision()
            out["checks"]["schema"] = "ok" if cur == head else f"at {cur}, expected {head}"
            out["healthy"] &= cur == head
    except Exception as exc:  # noqa: BLE001 - reported, the check fails
        out["checks"]["database"] = f"error: {type(exc).__name__}"
        out["healthy"] = False
    finally:
        eng.dispose()
    if orchestrator:
        try:
            age = time.time() - os.path.getmtime(heartbeat_path)
            out["checks"]["orchestrator_heartbeat_age_s"] = round(age, 1)
            out["healthy"] &= age <= max_age
        except OSError:
            out["checks"]["orchestrator_heartbeat_age_s"] = None
            out["healthy"] = False
    return out
