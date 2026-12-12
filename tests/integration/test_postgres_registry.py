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
