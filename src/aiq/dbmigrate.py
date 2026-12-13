"""Versioned PostgreSQL schema (Alembic). Additive migrations only; records are never dropped or recreated.

* Fresh database: `upgrade` creates the schema through the migration chain (0001_baseline ... head).
* Legacy database (created by `create_all` before migrations existed, i.e. without `alembic_version`): every
  baseline table and column is verified against `migrations/baseline_schema.json`; only then is it stamped at
  `0001_baseline` and upgraded. A database that does not match fails closed with the list of differences instead
  of being "repaired" (operator: restore or migrate manually, docs/BACKUP_AND_RECOVERY.md).
* Upgrades take a PostgreSQL advisory lock, so two services starting at once cannot migrate concurrently.
* SQLite (tests, single-user dev) keeps `create_all`; deployment uses PostgreSQL.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

log = logging.getLogger("aiq.db")
HERE = Path(__file__).parent / "migrations"
BASELINE = "0001_baseline"
MIGRATION_LOCK_ID = 727_100


class SchemaMismatch(RuntimeError):
    pass


def alembic_config(url: str | None = None) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(HERE))
    if url:
        cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def head_revision() -> str:
    return ScriptDirectory.from_config(alembic_config()).get_current_head()


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as c:
        return MigrationContext.configure(c).get_current_revision()


def baseline_differences(conn) -> list[str]:
    expected: dict[str, list[str]] = json.loads((HERE / "baseline_schema.json").read_text())
    insp = inspect(conn)
    present = set(insp.get_table_names())
    diffs = []
    for table, cols in expected.items():
        if table not in present:
            diffs.append(f"missing table {table}")
            continue
        have = {c["name"] for c in insp.get_columns(table)}
        diffs += [f"missing column {table}.{c}" for c in cols if c not in have]
    return diffs


def upgrade(engine: Engine, target: str = "head") -> dict:
    """Bring a PostgreSQL database to `target`. Returns {from, to, stamped_legacy}."""
    if engine.dialect.name != "postgresql":
        raise SchemaMismatch("versioned migrations run on PostgreSQL; SQLite uses create_all (tests/dev only)")
    cfg = alembic_config()
    out = {"stamped_legacy": False}
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MIGRATION_LOCK_ID})
        mc = MigrationContext.configure(conn)
        rev = mc.get_current_revision()
        out["from"] = rev
        tables = set(inspect(conn).get_table_names()) - {"alembic_version"}
        if rev is None and tables:
            diffs = baseline_differences(conn)
            if diffs:
                raise SchemaMismatch(f"legacy database does not match the baseline schema: {diffs[:10]}")
            cfg.attributes["connection"] = conn
            command.stamp(cfg, BASELINE)
            out["stamped_legacy"] = True
            log.warning("legacy database verified and stamped at %s (no table recreated)", BASELINE)
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, target)
        out["to"] = MigrationContext.configure(conn).get_current_revision()
    if out["from"] != out["to"]:
        log.warning("database schema migrated %s -> %s", out["from"], out["to"])
    return out


def ensure_current(engine: Engine, auto_upgrade: bool = True) -> dict:
    """Called when a PostgreSQL session factory is created: upgrade (additive) or fail closed."""
    head = head_revision()
    cur = current_revision(engine)
    if cur == head:
        return {"from": cur, "to": cur, "stamped_legacy": False}
    if not auto_upgrade:
        raise SchemaMismatch(f"database schema at {cur}, code expects {head}: run `aiq db upgrade` after a backup")
    return upgrade(engine)


def backup(url: str, out_dir: Path) -> Path:
    """Consistent `pg_dump` (custom format) into out_dir/aiq_<UTC>.dump with mode 0600. The password is passed via
    the environment, never on the command line; the URL is never logged. Restore: docs/BACKUP_AND_RECOVERY.md."""
    from sqlalchemy.engine import make_url
    u = make_url(url)
    if not u.drivername.startswith("postgresql"):
        raise SchemaMismatch("backup supports PostgreSQL only (SQLite: copy the file while the services are stopped)")
    pg_dump = shutil.which("pg_dump")
    if pg_dump is None:
        raise RuntimeError("pg_dump not found (install postgresql-client or run inside the postgres container)")
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(out_dir, 0o700)
    target = out_dir / f"aiq_{datetime.now(UTC):%Y%m%dT%H%M%SZ}.dump"
    tmp = target.with_suffix(".partial")
    env = {**os.environ, "PGPASSWORD": u.password or ""}
    args = [pg_dump, "--format=custom", "--no-owner", "--file", str(tmp), "--host", u.host or "localhost",
            "--port", str(u.port or 5432), "--username", u.username or "", u.database or ""]
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    os.close(fd)
    try:
        subprocess.run(args, env=env, check=True, capture_output=True, timeout=3600)
    except subprocess.CalledProcessError as exc:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"pg_dump failed: {exc.stderr.decode(errors='replace')[-500:]}") from None
    os.replace(tmp, target)
    log.info("database backup written to %s", target)
    return target
