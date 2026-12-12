import threading
import time
from datetime import UTC, datetime

from aiq.orchestration.orchestrator import FollowUp, HandlerResult, Orchestrator, PermanentError
from aiq.orchestration.scheduler import Schedule, Scheduler
from aiq.orchestration.task_store import TaskStore
from aiq.registry.db import make_session_factory


def _store(tmp_path):
    return TaskStore(make_session_factory(f"sqlite:///{tmp_path / 'o.db'}"))


def test_runs_handlers_follow_ups_and_failures(tmp_path):
    st = _store(tmp_path)
    seen = []

    def research(task):
        seen.append(task.kind)
        return HandlerResult({"ok": 1}, [FollowUp("report", {}, "report-1"), FollowUp("report", {}, "report-1")])

    def report(task):
        seen.append(task.kind)
        return HandlerResult({"done": 1})

    def bad(task):
        raise PermanentError("invalid input")

    st.enqueue("research", {}, "r1")
    st.enqueue("bad", {}, "b1")
    st.enqueue("unknown_kind", {}, "u1")
    orch = Orchestrator(st, {"research": research, "report": report, "bad": bad}, concurrency=2)
    while orch.run_once():
        pass
    assert seen.count("report") == 1          # duplicate follow-up de-duplicated
    c = st.counts()
    assert c["SUCCEEDED"] == 2 and c["DEAD"] == 1 and c["PENDING"] == 1  # unknown kind is never claimed


def test_bounded_concurrency(tmp_path):
    st = _store(tmp_path)
    active, peak, lock = [0], [0], threading.Lock()

    def slow(task):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.05)
        with lock:
            active[0] -= 1
        return HandlerResult()

    for i in range(7):
        st.enqueue("slow", {}, f"s{i}")
    orch = Orchestrator(st, {"slow": slow}, concurrency=3)
    while orch.run_once():
        pass
    assert peak[0] <= 3 and st.counts() == {"SUCCEEDED": 7}


def test_safe_shutdown(tmp_path):
    st = _store(tmp_path)
    st.enqueue("x", {}, "x1")
    orch = Orchestrator(st, {"x": lambda t: HandlerResult()})
    orch.stop()
    assert orch.run_once() == [] and st.counts() == {"PENDING": 1}


def test_scheduler_is_idempotent_per_period_across_restarts(tmp_path):
    url = f"sqlite:///{tmp_path / 's.db'}"
    sch = [Schedule(kind="research_run", every_seconds=3600), Schedule(kind="off", every_seconds=60, enabled=False)]
    now = datetime(2026, 1, 1, 10, 5, tzinfo=UTC)
    Scheduler(TaskStore(make_session_factory(url)), sch).tick(now)
    Scheduler(TaskStore(make_session_factory(url)), sch).tick(now.replace(minute=50))  # restarted process
    st = TaskStore(make_session_factory(url))
    assert st.counts() == {"PENDING": 1}
    Scheduler(st, sch).tick(now.replace(hour=11))
    assert st.counts() == {"PENDING": 2}
