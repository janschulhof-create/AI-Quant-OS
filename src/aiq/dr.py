"""Backup verification and disaster-recovery drills (PostgreSQL). Deterministic, no LLM.

A backup is only trusted once it has been RESTORED and verified. A drill:
1. takes a fingerprint of the live database BEFORE the dump (schema revision, row counts, hash-chain heads of the
   experiment ledger and the dashboard audit log, append-only triggers, kill-switch modes);
2. dumps it (`pg_dump --format=custom`, 0600) and records the SHA-256 of the file next to the fingerprint;
3. restores the dump into a NEW scratch database `aiq_drill_<UTC>_<random>` (`pg_restore --exit-on-error`);
4. verifies the restored copy against the fingerprint: same schema revision; hash chains intact AND containing the
   pre-dump heads (so the restored history is the live history, not just some valid chain); every append-only table
   at least as large as before the dump; the same append-only triggers;
5. drops the scratch database (only databases this module created, by name prefix) and records the result in the
   append-only `dr_events` table of the LIVE database (read by the System Guardian).

Nothing here touches the live database except reading it and appending `dr_events`. Restores never go into an
existing database. RPO/RTO are measured (dump age, restore duration), not assumed."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import JSON, DateTime, Integer, String, create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Mapped, mapped_column

from .registry.db import Base, utcnow

SCRATCH_PREFIX = "aiq_drill_"
BACKUP, DRILL = "BACKUP", "DRILL"


class DrEventRow(Base):
    """Backups and restore drills (append-only)."""
    __tablename__ = "dr_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    kind: Mapped[str] = mapped_column(String(16))              # BACKUP | DRILL
    status: Mapped[str] = mapped_column(String(16))            # OK | FAILED
    backup_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    backup_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schema_revision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


@event.listens_for(DrEventRow, "before_update")
@event.listens_for(DrEventRow, "before_delete")
def _append_only(*_):
    raise PermissionError("dr_events is append-only")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _pg(url: str):
    u = make_url(url)
    if not u.drivername.startswith("postgresql"):
        raise ValueError("backup verification supports PostgreSQL only")
    return u


def _tool(name: str) -> str:
    p = shutil.which(name)
    if p is None:
        raise RuntimeError(f"{name} not found (install postgresql-client matching the server, or use "
                           "infrastructure/vps/dr_drill.sh, which runs it inside the postgres container)")
    return p


# ------------------------------------------------------------------ fingerprint and verification
def fingerprint(url: str) -> dict:
    """Read-only description of a database, used to verify a restored copy."""
    eng = create_engine(url, future=True)
    try:
        with eng.connect() as c:
            tables = [r[0] for r in c.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() ORDER BY 1"))]
            counts = {t: int(c.execute(text(f'SELECT count(*) FROM "{t}"')).scalar())   # nosec B608 - catalog names
                      for t in tables}
            rev = c.execute(text("SELECT version_num FROM alembic_version")).scalar() \
                if "alembic_version" in tables else None
            triggers = sorted(r[0] for r in c.execute(text(
                "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal AND tgname LIKE '%\\_append\\_only'")))
            fp = {"taken_at": datetime.now(UTC).isoformat(), "schema_revision": rev, "row_counts": counts,
                  "append_only_triggers": triggers}
            if "experiments" in tables:
                h = c.execute(text("SELECT seq, record_hash FROM experiments ORDER BY seq DESC LIMIT 1")).first()
                fp["experiment_ledger_head"] = [int(h[0]), h[1]] if h else None
            if "api_audit" in tables:
                h = c.execute(text("SELECT id, record_hash FROM api_audit ORDER BY id DESC LIMIT 1")).first()
                fp["api_audit_head"] = [int(h[0]), h[1]] if h else None
            if "kill_switch_events" in tables:
                fp["kill_switch"] = {s: [int(i), m] for s, i, m in c.execute(text(
                    "SELECT DISTINCT ON (scope) scope, id, mode FROM kill_switch_events ORDER BY scope, id DESC"))}
        return fp
    finally:
        eng.dispose()


def _chains(url: str) -> dict:
    """Recompute both hash chains on `url` (the restored copy) with the platform's own verifiers."""
    from sqlalchemy.orm import sessionmaker

    from .api.auth import verify_audit_chain
    from .registry.db import Registry
    eng = create_engine(url, future=True)
    try:
        sf = sessionmaker(eng, expire_on_commit=False)
        out = {"experiment_ledger": Registry(sf).verify_ledger()}
        with eng.connect() as c:
            has_audit = c.execute(text("SELECT to_regclass('api_audit')")).scalar() is not None
        out["api_audit"] = verify_audit_chain(sf) if has_audit else (True, 0)
        return out
    finally:
        eng.dispose()


def verify_restore(restored_url: str, manifest: dict) -> dict:
    """Compare a restored database with the fingerprint taken before its dump. Returns {ok, checks, problems}."""
    fp = fingerprint(restored_url)
    problems, checks = [], {}

    def check(name, ok, detail):
        checks[name] = {"ok": bool(ok), "detail": detail}
        if not ok:
            problems.append(f"{name}: {detail}")
    check("schema_revision", fp["schema_revision"] == manifest.get("schema_revision"),
          f"restored {fp['schema_revision']}, source {manifest.get('schema_revision')}")
    missing = sorted(set(manifest.get("row_counts", {})) - set(fp["row_counts"]))
    check("tables_present", not missing, f"missing {missing}" if missing else f"{len(fp['row_counts'])} tables")
    # tables whose rows must all survive: the append-only logs plus the kill-switch journal (safety state)
    append_only = {t.removesuffix("_append_only") for t in manifest.get("append_only_triggers", [])} \
        | {"kill_switch_events"}
    shrunk = {t: [manifest["row_counts"][t], fp["row_counts"].get(t)] for t in sorted(append_only)
              if t in manifest.get("row_counts", {}) and (fp["row_counts"].get(t) or 0) < manifest["row_counts"][t]}
    check("append_only_rows_complete", not shrunk,
          f"fewer rows than before the dump: {shrunk}" if shrunk else f"{len(append_only)} append-only tables")
    lost = sorted(set(manifest.get("append_only_triggers", [])) - set(fp["append_only_triggers"]))
    check("append_only_triggers", not lost, f"missing {lost}" if lost else f"{len(fp['append_only_triggers'])}")
    chains = _chains(restored_url)
    ok, n = chains["experiment_ledger"]
    check("experiment_ledger_intact", ok, f"{n} records" if ok else f"broken at record {n}")
    ok, n = chains["api_audit"]
    check("api_audit_intact", ok, f"{n} records" if ok else f"broken at record {n}")
    eng = create_engine(restored_url, future=True)
    try:
        with eng.connect() as c:
            for key, table, col in (("experiment_ledger_head", "experiments", "seq"),
                                    ("api_audit_head", "api_audit", "id")):
                head = manifest.get(key)
                if not head:
                    continue
                got = c.execute(text(f"SELECT record_hash FROM {table} WHERE {col} = :k"),   # nosec B608 - fixed
                                {"k": head[0]}).scalar()
                check(f"{key}_preserved", got == head[1],
                      f"record {head[0]} hash matches" if got == head[1] else f"record {head[0]} differs or missing")
            for scope, (eid, mode) in (manifest.get("kill_switch") or {}).items():
                got = c.execute(text("SELECT scope, mode FROM kill_switch_events WHERE id = :i"), {"i": eid}).first()
                check(f"kill_switch_preserved:{scope}", got is not None and tuple(got) == (scope, mode),
                      f"event {eid} {mode}" if got is not None and tuple(got) == (scope, mode)
                      else f"event {eid} ({mode}) missing or changed")
    finally:
        eng.dispose()
    return {"ok": not problems, "checks": checks, "problems": problems, "restored_fingerprint": {
        "schema_revision": fp["schema_revision"], "tables": len(fp["row_counts"]),
        "rows": sum(fp["row_counts"].values())}}


# ------------------------------------------------------------------ recording
def record(url: str, kind: str, status: str, *, sha: str | None = None, size: int | None = None,
           revision: str | None = None, detail: dict | None = None) -> int:
    # plain engine: recording a drill must never migrate (or otherwise change) the live schema
    from sqlalchemy.orm import sessionmaker
    eng = create_engine(url, future=True)
    sf = sessionmaker(eng, expire_on_commit=False)
    try:
        with eng.connect() as c:
            if c.execute(text("SELECT to_regclass('dr_events')")).scalar() is None:
                raise RuntimeError("dr_events missing: run `aiq db upgrade` (migration 0013)")
        with sf.begin() as s:
            row = DrEventRow(ts=datetime.now(UTC), kind=kind, status=status, backup_sha256=sha, backup_bytes=size,
                             schema_revision=revision, detail=json.loads(json.dumps(detail or {}, default=str)))
            s.add(row)
            s.flush()
            return row.id
    finally:
        eng.dispose()


def _recorded_backup(url: str, sha: str) -> bool:
    eng = create_engine(url, future=True)
    try:
        with eng.connect() as c:
            return c.execute(text("SELECT 1 FROM dr_events WHERE kind = 'BACKUP' AND status = 'OK' "
                                  "AND backup_sha256 = :s LIMIT 1"), {"s": sha}).first() is not None
    finally:
        eng.dispose()


# ------------------------------------------------------------------ backup with manifest
def verified_backup(url: str, out_dir: Path) -> dict:
    """Fingerprint, then `pg_dump`; writes `<dump>.manifest.json` (fingerprint + SHA-256) and records a BACKUP
    event. The dump itself is only TRUSTED after a drill restored it (`drill`)."""
    from .dbmigrate import backup
    fp = fingerprint(url)
    path = backup(url, out_dir)
    sha, size = sha256_file(path), path.stat().st_size
    man = {"backup_file": path.name, "sha256": sha, "bytes": size, "fingerprint": fp}
    mpath = path.with_name(path.name + ".manifest.json")
    fd = os.open(mpath, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(man, fh, indent=2)
    record(url, BACKUP, "OK", sha=sha, size=size, revision=fp["schema_revision"], detail={"file": path.name})
    return {"path": path, "manifest": mpath, **man}


# ------------------------------------------------------------------ drill
def _scratch_url(url: str, name: str) -> str:
    return _pg(url).set(database=name).render_as_string(hide_password=False)


def _admin(url: str):
    return create_engine(_pg(url).set(database="postgres").render_as_string(hide_password=False),
                         isolation_level="AUTOCOMMIT", future=True)


def _drop_scratch(url: str, name: str) -> None:
    if not name.startswith(SCRATCH_PREFIX):       # never drop anything this module did not create
        raise ValueError(f"refusing to drop {name!r}")
    eng = _admin(url)
    try:
        with eng.connect() as c:
            c.execute(text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :d "
                           "AND pid <> pg_backend_pid()"), {"d": name})
            c.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    finally:
        eng.dispose()


def restore_into_scratch(url: str, dump: Path) -> tuple[str, float]:
    """Restore `dump` into a brand-new scratch database. Returns (database name, seconds)."""
    u = _pg(url)
    pg_restore = _tool("pg_restore")            # before creating anything
    name = f"{SCRATCH_PREFIX}{datetime.now(UTC):%Y%m%d%H%M%S}_{secrets.token_hex(3)}"
    eng = _admin(url)
    try:
        with eng.connect() as c:
            c.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        eng.dispose()
    env = {**os.environ, "PGPASSWORD": u.password or ""}
    args = [pg_restore, "--no-owner", "--exit-on-error", "--host", u.host or "localhost",
            "--port", str(u.port or 5432), "--username", u.username or "", "--dbname", name, str(dump)]
    t0 = time.monotonic()
    try:
        subprocess.run(args, env=env, check=True, capture_output=True, timeout=3600)   # nosec B603 - fixed args
    except subprocess.CalledProcessError as exc:
        _drop_scratch(url, name)
        raise RuntimeError(f"pg_restore failed: {exc.stderr.decode(errors='replace')[-400:]}") from None
    except BaseException:                       # timeout, interrupt: never leave a copy of live data behind
        _drop_scratch(url, name)
        raise
    return name, time.monotonic() - t0


def drill(url: str, out_dir: Path, *, dump: Path | None = None, keep_scratch: bool = False) -> dict:
    """Backup (or use `dump` + its manifest), restore into a scratch database, verify, drop, record."""
    t_start = time.monotonic()
    rep: dict = {"started_at": datetime.now(UTC).isoformat()}
    try:
        if dump is None:
            b = verified_backup(url, out_dir)
            dump, man = Path(b["path"]), b
        else:
            man = json.loads(Path(str(dump) + ".manifest.json").read_text())
            if not _recorded_backup(url, man["sha256"]):
                raise RuntimeError("dump is not a recorded backup of this database (no BACKUP event with its SHA-256)")
        sha = sha256_file(dump)
        rep.update(backup_file=dump.name, sha256=sha, bytes=dump.stat().st_size)
        if sha != man["sha256"]:
            raise RuntimeError("backup file does not match its manifest (corrupt or replaced)")
        fp = man["fingerprint"]
        rep["rpo_seconds_at_drill"] = round((datetime.now(UTC) - datetime.fromisoformat(fp["taken_at"]))
                                            .total_seconds())
        name, secs = restore_into_scratch(url, dump)
        rep.update(scratch_database=name, restore_seconds=round(secs, 2))
        try:
            v = verify_restore(_scratch_url(url, name), fp)
        finally:
            if not keep_scratch:
                _drop_scratch(url, name)
                rep["scratch_dropped"] = True
        rep.update(verification=v, ok=v["ok"])
    except Exception as exc:  # noqa: BLE001 - a failed drill is a result, recorded below
        rep.update(ok=False, error=f"{type(exc).__name__}: {str(exc)[:300]}")
    rep["total_seconds"] = round(time.monotonic() - t_start, 2)
    status = "OK" if rep.get("ok") else "FAILED"
    try:
        rep["event_id"] = record(url, DRILL, status, sha=rep.get("sha256"), size=rep.get("bytes"),
                                 revision=(rep.get("verification") or {}).get("restored_fingerprint", {})
                                 .get("schema_revision"), detail={k: v for k, v in rep.items() if k != "verification"}
                                 | {"problems": (rep.get("verification") or {}).get("problems", [])})
    except Exception as exc:  # noqa: BLE001 - the live database itself may be the problem
        rep["record_error"] = type(exc).__name__
    return rep


# ------------------------------------------------------------------ retention
def prune(out_dir: Path, keep_daily: int = 7, keep_weekly: int = 4, now: datetime | None = None) -> list[str]:
    """Delete old `aiq_<UTC>.dump` files (and their manifests) beyond the newest backup of each of the last
    `keep_daily` days and `keep_weekly` ISO weeks. Never deletes the newest backup or any other file."""
    import re
    pat = re.compile(r"^aiq_(\d{8}T\d{6}Z)\.dump$")
    files = []
    for p in out_dir.glob("aiq_*.dump"):
        m = pat.match(p.name)
        if m:
            files.append((datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC), p))
    files.sort(reverse=True)
    keep, days, weeks = set(), [], []
    for ts, p in files:
        d, w = ts.date(), ts.isocalendar()[:2]
        if d not in days and len(days) < keep_daily:
            days.append(d)
            keep.add(p)
        if w not in weeks and len(weeks) < keep_weekly:
            weeks.append(w)
            keep.add(p)
    if files:
        keep.add(files[0][1])
    removed = []
    for _, p in files:
        if p not in keep:
            p.unlink()
            Path(str(p) + ".manifest.json").unlink(missing_ok=True)
            removed.append(p.name)
    return removed
