from datetime import UTC, datetime, timedelta

import pytest

from aiq.orchestration.task_store import MAX_DEPTH, DepthExceeded, LeaseLost, Status, TaskStore
from aiq.registry.db import make_session_factory


class Clock:
    def __init__(self):
        self.t = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += timedelta(seconds=s)


@pytest.fixture
def db(tmp_path):
    return f"sqlite:///{tmp_path / 'tasks.db'}"


def test_idempotent_enqueue(db):
    st = TaskStore(make_session_factory(db))
    a = st.enqueue("research_run", {"x": 1}, "key-1")
    b = st.enqueue("research_run", {"x": 2}, "key-1")
    assert a.id == b.id and st.counts() == {"PENDING": 1}


def test_restart_recovery_reclaims_expired_lease(db):
    clock = Clock()
    st1 = TaskStore(make_session_factory(db), clock)
    t = st1.enqueue("data_refresh", {}, "k")
    [claimed] = st1.claim("worker-A", lease_seconds=60)
    assert claimed.id == t.id
    # worker A crashes; a NEW process (new store, new session factory) starts later
    clock.advance(61)
    st2 = TaskStore(make_session_factory(db), clock)
    [again] = st2.claim("worker-B", lease_seconds=60)
    assert again.id == t.id and again.attempts == 2 and again.lease_owner == "worker-B"
    with pytest.raises(LeaseLost):  # fencing: the stale worker cannot overwrite the result
        st1.complete(t.id, claimed.lease_token, {"stale": True})
    st2.complete(t.id, again.lease_token, {"ok": True})
    assert st2.get(t.id).status == Status.SUCCEEDED and st2.get(t.id).result == {"ok": True}


def test_bounded_retries_with_backoff_then_dead(db):
    clock = Clock()
    st = TaskStore(make_session_factory(db), clock)
    t = st.enqueue("research_run", {}, "k", max_attempts=2)
    [c] = st.claim("w")
    assert st.fail(t.id, c.lease_token, "boom", backoff_base_seconds=30) == "PENDING"
    assert st.claim("w") == []          # backoff not elapsed
    clock.advance(31)
    [c2] = st.claim("w")
    assert st.fail(t.id, c2.lease_token, "boom again") == "DEAD"
    clock.advance(10_000)
    assert st.claim("w") == []


def test_crash_loop_ends_dead(db):
    clock = Clock()
    st = TaskStore(make_session_factory(db), clock)
    t = st.enqueue("x", {}, "k", max_attempts=2)
    for _ in range(2):
        assert st.claim("w", lease_seconds=10)
        clock.advance(11)            # worker dies every time
    assert st.claim("w") == [] and st.get(t.id).status == Status.DEAD


def test_spawn_depth_is_bounded(db):
    st = TaskStore(make_session_factory(db))
    parent = st.enqueue("a", {}, "k0")
    for i in range(MAX_DEPTH):
        parent = st.enqueue("a", {}, f"k{i + 1}", parent=parent)
    with pytest.raises(DepthExceeded):
        st.enqueue("a", {}, "too-deep", parent=parent)


def test_cancel_pending(db):
    st = TaskStore(make_session_factory(db))
    st.enqueue("research_run", {}, "a")
    st.enqueue("data_refresh", {}, "b")
    assert st.cancel_pending(["research_run"]) == 1
    assert st.counts() == {"CANCELLED": 1, "PENDING": 1}
