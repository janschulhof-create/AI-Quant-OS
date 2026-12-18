"""PostgreSQL: versioned migrations (Alembic), legacy-database stamping without data loss, schema drift, pool
liveness of the locked execution path (integration review R10), concurrent autonomy mandate. SYNTHETIC records.
Run with AIQ_TEST_DATABASE_URL (skipped otherwise)."""
from __future__ import annotations

import re
import shutil
import threading
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, text

from aiq import dbmigrate
from tests.conftest import REPO

pytestmark = pytest.mark.postgres


@pytest.fixture
def fresh_db(pg_url):
    """A brand-new, empty PostgreSQL database (dropped afterwards)."""
    name = f"aiq_mig_{uuid.uuid4().hex[:10]}"
    admin = create_engine(pg_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    url = pg_url.rsplit("/", 1)[0] + "/" + name
    yield url
    with admin.connect() as c:
        c.execute(text(f"""SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='{name}'
                           AND pid <> pg_backend_pid()"""))
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    admin.dispose()


def test_migration_scripts_are_additive_only():
    for f in (REPO / "src" / "aiq" / "migrations" / "versions").glob("*.py"):
        src = f.read_text()
        body = src.split("def downgrade")[0]
        assert not re.search(r"op\.(drop_table|drop_column|drop_index|alter_column|rename_table)", body), f.name
        assert "TRUNCATE" not in body.upper() and "DELETE FROM" not in body.upper(), f.name
        rev = re.search(r'^revision = "([^"]+)"', src, re.M).group(1)
        assert len(rev) <= 32, f"{f.name}: alembic_version.version_num is VARCHAR(32)"


def test_fresh_database_reaches_head_without_schema_drift(fresh_db):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from aiq.registry.db import make_session_factory
    from aiq.schema import load_all_models
    sf = make_session_factory(fresh_db)
    eng = sf.kw["bind"]
    assert dbmigrate.current_revision(eng) == dbmigrate.head_revision()
    with eng.connect() as c:
        diff = compare_metadata(MigrationContext.configure(c, opts={"compare_type": True}), load_all_models())
    assert diff == [], diff                                            # every ORM model is covered by a migration
    eng.dispose()


def _legacy(url):
    """A database as `create_all` built it BEFORE migrations existed: the baseline schema, no alembic_version."""
    eng = create_engine(url)
    dbmigrate.upgrade(eng, dbmigrate.BASELINE)
    with eng.begin() as c:
        c.execute(text("DROP TABLE alembic_version"))
    return eng


def test_legacy_database_is_verified_stamped_and_upgraded_without_losing_records(fresh_db):
    eng = _legacy(fresh_db)
    now = datetime(2026, 12, 1, tzinfo=UTC)
    with eng.begin() as c:   # existing paper trading records
        c.execute(text("""INSERT INTO exec_orders (client_order_id, account, environment, decision_key, generation,
            strategy_id, strategy_version, config_hash, purpose, reducing, symbol, side, type, requested_qty, quantity,
            status, filled_qty, avg_price, attempts, risk, reason, decision_ts, created_at, updated_at)
            VALUES ('aiq-legacy-1', 'paper-default', 'paper', 'k1', 0, 's1', 1, 'h', 'rebalance', false, 'BTCUSDT',
            'buy', 'MARKET', 0.1, 0.1, 'FILLED', 0.1, 100.0, 1, '{}', '', :t, :t, :t)"""), {"t": now})
        c.execute(text("""INSERT INTO kill_switch_events (scope, mode, actor, reason, ts)
            VALUES ('paper:paper-default', 'HALT_NEW_ORDERS', 'risk_guardian', 'legacy', :t)"""), {"t": now})
    out = dbmigrate.upgrade(eng)
    assert out["stamped_legacy"] and out["to"] == dbmigrate.head_revision()
    with eng.connect() as c:
        assert c.execute(text("SELECT status, oco_with FROM exec_orders WHERE client_order_id='aiq-legacy-1'"
                              )).one() == ("FILLED", None)
        assert c.execute(text("SELECT count(*) FROM kill_switch_events")).scalar() == 1
    assert dbmigrate.upgrade(eng)["from"] == dbmigrate.head_revision()   # idempotent
    eng.dispose()


def test_mismatching_legacy_database_fails_closed_and_is_not_modified(fresh_db):
    eng = _legacy(fresh_db)
    with eng.begin() as c:
        c.execute(text("ALTER TABLE exec_orders DROP COLUMN decision_key"))   # pre-hardening shape
    with pytest.raises(dbmigrate.SchemaMismatch, match="exec_orders.decision_key"):
        dbmigrate.upgrade(eng)
    assert dbmigrate.current_revision(eng) is None
    eng.dispose()


def test_auto_migrate_off_fails_closed(fresh_db, monkeypatch):
    from aiq.registry.db import make_session_factory
    _legacy(fresh_db).dispose()
    monkeypatch.setenv("AIQ_DB_AUTO_MIGRATE", "0")
    with pytest.raises(dbmigrate.SchemaMismatch, match="aiq db upgrade"):
        make_session_factory(fresh_db)


def test_concurrent_upgrades_are_serialised(fresh_db):
    errs = []

    def run():
        try:
            e = create_engine(fresh_db)
            dbmigrate.upgrade(e)
            e.dispose()
        except Exception as exc:  # noqa: BLE001
            errs.append(exc)
    ts = [threading.Thread(target=run) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs
    e = create_engine(fresh_db)
    assert dbmigrate.current_revision(e) == dbmigrate.head_revision()
    e.dispose()


def test_locked_execution_path_needs_no_second_pooled_connection(pg_url):
    """R10: with a pool of ONE connection per worker, risk authorisation (kill-switch read, strategy authoriser,
    reservations) completes inside the locked transaction; the venue has its own pool."""
    from aiq.config import load_yaml
    from aiq.execution.models import load_markets
    from aiq.execution.paper_engine import ensure_paper_schema
    from aiq.execution.paper_venue import PaperVenue
    from aiq.execution.service import ExecutionService
    from aiq.portfolio.tracker import PortfolioTracker
    from aiq.registry.db import make_session_factory
    from aiq.risk.engine import MarketState, OrderIntent, RiskEngine, RiskLimits
    from aiq.risk.persistence import PersistentKillSwitch
    rules, _ = load_markets(REPO / "config" / "markets" / "binance_spot.yaml")
    limits = RiskLimits(**load_yaml(REPO / "config" / "risk" / "limits.v1.yaml"))
    account = f"pool-{uuid.uuid4().hex[:8]}"
    t0 = datetime(2026, 1, 1, 10, tzinfo=UTC)
    venue_sf = make_session_factory(pg_url)
    venue = PaperVenue(venue_sf, rules, account=account, orders_per_second=1e6)
    venue.fund("USDT", 100_000.0)
    venue.mark_price("BTCUSDT", t0, 100.0)
    results, errs = [], []
    seen_sessions = []

    def authorize(session=None):
        seen_sessions.append(session is not None)
        return None

    def worker(i):
        try:
            sf = make_session_factory(pg_url, pool_size=1, max_overflow=0, pool_timeout=5)
            ensure_paper_schema(sf)
            kill = PersistentKillSwitch(sf, scope=f"paper:{account}")
            svc = ExecutionService(sf, venue, RiskEngine(limits, kill_switch=kill), PortfolioTracker(sf, account, 1e5),
                                   account=account, sleeper=lambda s: None, client_orders_per_second=1e6)
            it = OrderIntent(client_order_id="x" * 12, strategy_id="s1", strategy_version=1, environment="paper",
                             symbol="BTCUSDT", side="buy", quantity=0.05, timeframe="1h")
            row = svc.submit(it, {"BTCUSDT": 100.0}, MarketState(last_bar_close_time={"BTCUSDT": t0}), t0,
                             decision_key=f"pool-{i}", attached_stop_price=99.0, authorize=authorize)
            results.append(row.status)
        except Exception as exc:  # noqa: BLE001
            errs.append(repr(exc))
    ts = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs, errs
    assert len(results) == 4 and all(seen_sessions)


def test_postgres_concurrent_promotions_cannot_exceed_the_mandate(fresh_db, tmp_path, owner):
    from aiq.registry.db import make_session_factory
    from aiq.risk.autonomy import AutonomyAllocationRow, AutonomyMode
    from tests.unit.test_autonomy_mode import _candidate, _enable
    cfg = tmp_path / "config"
    (cfg / "risk").mkdir(parents=True)
    shutil.copy(REPO / "config" / "autonomy.yaml", cfg / "autonomy.yaml")
    shutil.copy(REPO / "config" / "risk" / "limits.v1.yaml", cfg / "risk" / "limits.v1.yaml")
    owner.install(cfg)
    sf = make_session_factory(fresh_db)
    am = AutonomyMode(sf, cfg, kill_switch_mode=lambda: "NORMAL")
    _enable(cfg, am, owner, max_live_strategies=2)
    vids = {f"s{i}": _candidate(sf, f"s{i}") for i in range(6)}
    res, errs = [], []

    def go(k):
        try:
            own = AutonomyMode(make_session_factory(fresh_db), cfg, kill_switch_mode=lambda: "NORMAL")
            res.append(own.execute("promote_to_live", k, vids[k], 1000).allowed)
        except Exception as exc:  # noqa: BLE001
            errs.append(repr(exc))
    ts = [threading.Thread(target=go, args=(k,)) for k in vids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs, errs
    assert sum(res) == 2
    with sf() as s:
        assert s.query(AutonomyAllocationRow).count() == 2
    with sf.begin() as s, pytest.raises(Exception, match="append-only"):   # database trigger, not only the ORM
        s.execute(text("UPDATE autonomy_allocations SET amount_usd = 1e9"))
    sf.kw["bind"].dispose()


def test_postgres_database_role_cannot_rewrite_append_only_logs(fresh_db):
    """The runtime role from infrastructure/postgres/roles.sql has no UPDATE/DELETE on append-only tables."""
    from aiq.registry.db import make_session_factory
    sf = make_session_factory(fresh_db)
    role = f"aiq_rt_{uuid.uuid4().hex[:6]}"
    sql = (REPO / "infrastructure" / "postgres" / "roles.sql").read_text().replace("aiq_runtime", role)
    try:
        with sf.kw["bind"].begin() as c:
            c.exec_driver_sql(f"CREATE ROLE {role} NOLOGIN")
            c.exec_driver_sql(f"GRANT {role} TO CURRENT_USER")   # PostgreSQL 16+: allow SET ROLE in this test
    except Exception as exc:  # noqa: BLE001
        if "permission denied to create role" in str(exc):
            pytest.skip("test database user lacks CREATEROLE")
        raise
    with sf.kw["bind"].begin() as c:
        c.exec_driver_sql(sql)
    with sf.kw["bind"].begin() as c:
        c.exec_driver_sql(f"SET LOCAL ROLE {role}")
        c.exec_driver_sql("INSERT INTO kill_switch_events (scope, mode, actor, reason, ts) "
                          "VALUES ('x', 'HALT_NEW_ORDERS', 'risk_guardian', 't', now())")
    for stmt in ("UPDATE kill_switch_events SET mode='NORMAL'", "DELETE FROM autonomy_authorizations",
                 "DELETE FROM experiments", "UPDATE ml_events SET actor='owner'", "TRUNCATE owner_authorization_nonces"):
        with sf.kw["bind"].begin() as c, pytest.raises(Exception, match="permission denied|append-only"):
            c.exec_driver_sql(f"SET LOCAL ROLE {role}")
            c.exec_driver_sql(stmt)
    with sf.kw["bind"].begin() as c:
        c.exec_driver_sql(f"DROP OWNED BY {role}")
        c.exec_driver_sql(f"DROP ROLE {role}")
    sf.kw["bind"].dispose()


def test_backup_and_restore_round_trip(fresh_db, tmp_path):
    """`aiq db backup` writes a 0600 pg_dump that pg_restore accepts and that holds the ledger rows."""
    import shutil
    import subprocess

    from aiq.dbmigrate import backup
    from aiq.registry.db import make_session_factory
    if not shutil.which("pg_dump") or not shutil.which("pg_restore"):
        pytest.skip("pg_dump/pg_restore not installed")
    sf = make_session_factory(fresh_db)
    with sf.kw["bind"].begin() as c:
        c.exec_driver_sql("INSERT INTO kill_switch_events (scope, mode, actor, reason, ts) "
                          "VALUES ('bk', 'HALT_NEW_ORDERS', 'risk_guardian', 'backup test', now())")
    sf.kw["bind"].dispose()
    path = backup(fresh_db, tmp_path / "bk")
    assert path.exists() and (path.stat().st_mode & 0o777) == 0o600
    listing = subprocess.run(["pg_restore", "--list", str(path)], capture_output=True, text=True, check=True).stdout
    assert "kill_switch_events" in listing and "alembic_version" in listing


def test_postgres_notification_enqueue_reports_inserts_and_guardian_runs_are_append_only(fresh_db):
    """Regression (real run 2026-12-18): on PostgreSQL `enqueue` returned False for a new item (rowcount -1)."""
    from aiq.config import REPO_ROOT
    from aiq.monitoring.guardian import SystemGuardian
    from aiq.notifications import Notifier
    from aiq.registry.db import make_session_factory
    sf = make_session_factory(fresh_db)
    n = Notifier(sf, REPO_ROOT / "config", adapter=object())
    assert n.enqueue("k1", "warning", "operations", "t", "b") is True
    assert n.enqueue("k1", "warning", "operations", "t", "b") is False          # deduplicated
    rep = SystemGuardian(sf, REPO_ROOT / "config", REPO_ROOT / "data").run("cli", recover=False)
    assert rep["alerts"] >= 1                                                     # scheduler never ran: WARN
    with sf.kw["bind"].begin() as c, pytest.raises(Exception, match="append-only"):
        c.execute(text("UPDATE guardian_runs SET overall = 'OK'"))
    sf.kw["bind"].dispose()
