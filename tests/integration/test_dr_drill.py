"""Backups and restore drills on PostgreSQL (needs AIQ_TEST_DATABASE_URL, pg_dump and pg_restore). Records are
SYNTHETIC test fixtures (software test only)."""
from __future__ import annotations

import json
import shutil
import uuid

import pytest
from sqlalchemy import create_engine, text

from aiq import dr

pytestmark = pytest.mark.postgres


@pytest.fixture
def live_db(pg_url):
    if not shutil.which("pg_dump") or not shutil.which("pg_restore"):
        pytest.skip("pg_dump/pg_restore not installed")
    name = f"aiq_live_{uuid.uuid4().hex[:10]}"
    admin = create_engine(pg_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    url = pg_url.rsplit("/", 1)[0] + "/" + name
    from aiq.registry.db import Registry, make_session_factory
    from aiq.schema import load_all_models
    load_all_models()
    sf = make_session_factory(url)
    reg = Registry(sf)
    for i in range(3):
        reg.record_experiment("s1", "c" * 64, "d" * 64, "dev", "backtest", {"sharpe": i / 10})
    from aiq.api.auth import AuthService
    auth = AuthService(sf)
    auth.add_user("ada", "admin", "correct-horse-battery")
    with sf.kw["bind"].begin() as c:
        c.exec_driver_sql("INSERT INTO kill_switch_events (scope, mode, actor, reason, ts) "
                          "VALUES ('paper:x', 'HALT_NEW_ORDERS', 'risk_guardian', 'drill test', now())")
    sf.kw["bind"].dispose()
    yield url
    with admin.connect() as c:
        for (db,) in c.execute(text("SELECT datname FROM pg_database WHERE datname LIKE :p OR datname = :n"),
                               {"p": dr.SCRATCH_PREFIX + "%", "n": name}).all():
            c.execute(text(f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='{db}' "
                           "AND pid <> pg_backend_pid()"))
            c.execute(text(f'DROP DATABASE IF EXISTS "{db}"'))
    admin.dispose()


def _scratch_dbs(url):
    eng = create_engine(url)
    with eng.connect() as c:
        out = [r[0] for r in c.execute(text("SELECT datname FROM pg_database WHERE datname LIKE :p"),
                                       {"p": dr.SCRATCH_PREFIX + "%"})]
    eng.dispose()
    return out


def _events(url):
    eng = create_engine(url)
    with eng.connect() as c:
        out = [(k, s) for k, s in c.execute(text("SELECT kind, status FROM dr_events ORDER BY id"))]
    eng.dispose()
    return out


def test_drill_backs_up_restores_verifies_drops_and_records(live_db, tmp_path):
    rep = dr.drill(live_db, tmp_path / "bk")
    assert rep["ok"], rep
    v = rep["verification"]["checks"]
    for name in ("schema_revision", "tables_present", "append_only_rows_complete", "append_only_triggers",
                 "experiment_ledger_intact", "api_audit_intact", "experiment_ledger_head_preserved",
                 "api_audit_head_preserved"):
        assert v[name]["ok"], (name, v[name])
    assert rep["scratch_dropped"] and _scratch_dbs(live_db) == []
    assert _events(live_db) == [("BACKUP", "OK"), ("DRILL", "OK")]
    dump = tmp_path / "bk" / rep["backup_file"]
    man = json.loads((tmp_path / "bk" / (rep["backup_file"] + ".manifest.json")).read_text())
    assert man["sha256"] == dr.sha256_file(dump) and (dump.stat().st_mode & 0o777) == 0o600
    assert man["fingerprint"]["experiment_ledger_head"][0] == 3


def test_corrupted_or_replaced_dump_fails_the_drill(live_db, tmp_path):
    b = dr.verified_backup(live_db, tmp_path / "bk")
    data = bytearray(b["path"].read_bytes())
    data[len(data) // 2] ^= 0xFF
    b["path"].write_bytes(bytes(data))
    rep = dr.drill(live_db, tmp_path / "bk", dump=b["path"])
    assert rep["ok"] is False and "does not match its manifest" in rep["error"]
    assert _events(live_db)[-1] == ("DRILL", "FAILED") and _scratch_dbs(live_db) == []


def test_verification_detects_a_rewritten_history_and_lost_rows(live_db, tmp_path):
    b = dr.verified_backup(live_db, tmp_path / "bk")
    name, _ = dr.restore_into_scratch(live_db, b["path"])
    scratch = dr._scratch_url(live_db, name)
    try:
        assert dr.verify_restore(scratch, b["fingerprint"])["ok"]
        eng = create_engine(scratch, isolation_level="AUTOCOMMIT")
        with eng.connect() as c:   # simulate a tampered/incomplete copy (superuser bypasses the trigger)
            c.execute(text("ALTER TABLE experiments DISABLE TRIGGER USER"))
            c.execute(text("DELETE FROM experiments WHERE seq = 3"))
            c.execute(text("ALTER TABLE kill_switch_events DISABLE TRIGGER USER"))
            c.execute(text("DELETE FROM kill_switch_events"))
        eng.dispose()
        v = dr.verify_restore(scratch, b["fingerprint"])
        assert not v["ok"]
        assert not v["checks"]["experiment_ledger_head_preserved"]["ok"]
        assert not v["checks"]["append_only_rows_complete"]["ok"]
        assert not v["checks"]["kill_switch_preserved:paper:x"]["ok"]      # a lost HALT is never a valid restore
    finally:
        dr._drop_scratch(live_db, name)


def test_only_scratch_databases_can_be_dropped_or_verified(live_db, capsys, monkeypatch):
    with pytest.raises(ValueError):
        dr._drop_scratch(live_db, "aiq")
    from aiq import cli
    monkeypatch.setenv("AIQ_DATABASE_URL", live_db)
    with pytest.raises(SystemExit):
        cli.main(["db", "verify-restore", "--database", "aiq"])


def test_postgres_dr_events_are_append_only(live_db, tmp_path):
    dr.record(live_db, dr.BACKUP, "OK", detail={})
    eng = create_engine(live_db)
    with eng.begin() as c, pytest.raises(Exception, match="append-only"):
        c.execute(text("UPDATE dr_events SET status = 'FAILED'"))
    eng.dispose()


def test_a_dump_that_is_not_a_recorded_backup_is_refused(live_db, tmp_path):
    """A replaced dump with a regenerated manifest does not pass: its SHA-256 must belong to a recorded BACKUP."""
    b = dr.verified_backup(live_db, tmp_path / "bk")
    other = tmp_path / "bk" / "aiq_20200101T000000Z.dump"
    other.write_bytes(b["path"].read_bytes() + b"x")
    man = json.loads(b["manifest"].read_text())
    man["sha256"] = dr.sha256_file(other)
    (tmp_path / "bk" / (other.name + ".manifest.json")).write_text(json.dumps(man))
    rep = dr.drill(live_db, tmp_path / "bk", dump=other)
    assert rep["ok"] is False and "not a recorded backup" in rep["error"] and _scratch_dbs(live_db) == []


def test_script_stage_failures_are_recorded(live_db, monkeypatch, capsys):
    from aiq import cli
    monkeypatch.setenv("AIQ_DATABASE_URL", live_db)
    assert cli.main(["db", "record-failure", "--stage", "restore", "--file", "aiq_x.dump"]) == 0
    assert _events(live_db)[-1] == ("DRILL", "FAILED")
