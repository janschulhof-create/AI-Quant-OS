import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from aiq.registry.db import Registry, make_session_factory

pytestmark = pytest.mark.postgres


def test_postgres_append_only_triggers(pg_url):
    reg = Registry(make_session_factory(pg_url))
    sid = f"pg-{uuid.uuid4().hex[:8]}"
    reg.register_strategy(sid, "t", f"rule {sid}", "s", "r", [])
    reg.record_experiment(sid, "c", "d", "development", "grid", {"x": 1})
    assert reg.verify_ledger()[0]
    eng = create_engine(pg_url)
    with pytest.raises(DBAPIError, match="append-only"), eng.begin() as con:
        con.execute(text("UPDATE experiments SET payload='{}' WHERE strategy_id=:s"), {"s": sid})
    with pytest.raises(DBAPIError, match="append-only"), eng.begin() as con:
        con.execute(text("DELETE FROM lifecycle_transitions WHERE strategy_id=:s"), {"s": sid})


def test_postgres_concurrent_ledger_appends_never_fork(pg_url):
    import threading
    import uuid

    from sqlalchemy import text

    from aiq.registry.db import Registry, make_session_factory
    sf = make_session_factory(pg_url)
    reg = Registry(sf)
    tag = uuid.uuid4().hex[:8]
    regs = [Registry(make_session_factory(pg_url)) for _ in range(4)]  # separate engines = separate connections

    def writer(r, i):
        for j in range(20):
            r.record_experiment(f"fork-{tag}-{i}", "c", "d", "development", "grid_dev", {"j": j})
    ts = [threading.Thread(target=writer, args=(r, i)) for i, r in enumerate(regs)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    with sf() as s:
        forks = s.execute(text("SELECT count(*) FROM (SELECT prev_hash FROM experiments GROUP BY prev_hash "
                               "HAVING count(*) > 1) x")).scalar()
    assert forks == 0 and reg.verify_ledger()[0]
