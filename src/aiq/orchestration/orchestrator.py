"""Chief Orchestrator runtime: executes durable tasks with bounded concurrency and safe shutdown.

Handlers are plain deterministic callables (or agents behind the LLM gateway). A handler returns a result dict
and may return follow-up tasks; spawning is bounded by the task store's depth limit and idempotency keys.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Integer, String, Text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from ..registry.db import Base, _clean, utcnow
from .task_store import DepthExceeded, LeaseLost, TaskRow, TaskStore

log = logging.getLogger("aiq.orchestrator")


# Short tasks that must not wait behind hours of research (paper trading safety, alerts, health).
TIME_CRITICAL_KINDS = frozenset({"paper_step", "paper_reconcile", "notify_dispatch", "system_health"})


class AgentStateRow(Base):
    """Persistent per-agent runtime state (survives restarts; read by monitoring and the dashboard)."""
    __tablename__ = "agent_state"
    agent: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="IDLE")   # IDLE | RUNNING
    current_task_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    runs: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    last_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_result: Mapped[dict | None] = mapped_column(JSON, nullable=True)


@dataclass
class FollowUp:
    kind: str
    payload: dict
    idempotency_key: str


@dataclass
class HandlerResult:
    result: dict = field(default_factory=dict)
    follow_ups: list[FollowUp] = field(default_factory=list)


class PermanentError(Exception):
    """Raise from a handler when retrying cannot help (e.g. invalid input, policy violation)."""


class Defer(Exception):  # noqa: N818 - control-flow signal, not an error
    """Raise from a handler that must wait for other tasks; re-run after `seconds` without using an attempt."""

    def __init__(self, seconds: int, reason: str = ""):
        super().__init__(reason)
        self.seconds = seconds


Handler = Callable[[TaskRow], HandlerResult]


class Orchestrator:
    def __init__(self, store: TaskStore, handlers: dict[str, Handler], worker_id: str = "orchestrator-1",
                 concurrency: int = 2, lease_seconds: int = 300):
        if concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        self.store, self.handlers, self.worker_id = store, handlers, worker_id
        self.concurrency, self.lease_seconds = concurrency, lease_seconds
        self._stop = threading.Event()
        Base.metadata.create_all(store.sf.kw["bind"])  # agent_state table (idempotent)

    def _state(self, task: TaskRow, start: bool, outcome: str = "", result: dict | None = None,
               error: str | None = None) -> None:
        for _ in range(3):  # concurrent first runs of the same agent race on the insert: retry as update
            try:
                self._state_once(task, start, outcome, result, error)
                return
            except IntegrityError:
                continue

    def _state_once(self, task, start, outcome, result, error) -> None:
        with self.store.sf.begin() as s:
            row = s.get(AgentStateRow, task.kind, with_for_update=True)
            if row is None:
                row = AgentStateRow(agent=task.kind, runs=0, failures=0)
                s.add(row)
            now = utcnow()
            if start:
                row.status, row.current_task_id, row.last_started_at = "RUNNING", task.id, now
            else:
                if row.current_task_id == task.id:
                    row.status, row.current_task_id = "IDLE", None
                row.last_finished_at = now
                row.runs = (row.runs or 0) + 1
                row.last_outcome = outcome
                if outcome not in ("SUCCEEDED", "DEFERRED"):
                    row.failures = (row.failures or 0) + 1
                    row.last_error = (error or "")[:2000]
                if result is not None:
                    row.last_result = _clean({k: v for k, v in result.items() if not isinstance(v, (list, dict))})

    def _heartbeat(self, task: TaskRow, done: threading.Event) -> None:
        """Keep the lease alive while a long task runs; a crashed process stops renewing and the lease expires."""
        while not done.wait(max(1.0, self.lease_seconds / 3)):
            try:
                self.store.heartbeat(task.id, task.lease_token, self.lease_seconds)
            except LeaseLost:
                return
            except Exception as exc:  # noqa: BLE001 - a transient database error must not end the renewal
                log.warning("lease renewal of task %s failed, retrying: %s", task.id, type(exc).__name__)

    def recover(self) -> int:
        n = self.store.release_owned(self.worker_id)
        if n:
            log.warning("restart recovery: %d task(s) left RUNNING by a previous %s process re-queued", n,
                        self.worker_id)
        return n

    def _execute(self, task: TaskRow) -> str:
        self._state(task, True)
        log.info("task %s kind=%s started (attempt %d)", task.id[:8], task.kind, task.attempts)
        done = threading.Event()
        hb = threading.Thread(target=self._heartbeat, args=(task, done), daemon=True)
        hb.start()
        try:
            status, result, err = self._run(task)
        finally:
            done.set()
        self._state(task, False, status, result, err)
        log.info("task %s kind=%s -> %s %s", task.id[:8], task.kind, status, (err or "")[:200])
        return status

    def _run(self, task: TaskRow) -> tuple[str, dict | None, str | None]:
        handler = self.handlers.get(task.kind)
        try:
            if handler is None:
                raise PermanentError(f"no handler for kind {task.kind!r}")
            out = handler(task)
            for f in out.follow_ups:
                try:
                    self.store.enqueue(f.kind, f.payload, f.idempotency_key, parent=task)
                except DepthExceeded as exc:
                    log.warning("follow-up dropped: %s", exc)
                    out.result.setdefault("dropped_follow_ups", []).append(f.idempotency_key)
            self.store.complete(task.id, task.lease_token, out.result)
            return "SUCCEEDED", out.result, None
        except LeaseLost:
            log.error("lease lost for task %s; result discarded", task.id)
            return "LEASE_LOST", None, "lease lost"
        except Defer as d:
            st = self.store.defer(task.id, task.lease_token, d.seconds)
            return ("DEFERRED" if st == "PENDING" else st), None, str(d)
        except PermanentError as exc:
            return self.store.fail(task.id, task.lease_token, f"permanent: {exc}", permanent=True), None, str(exc)
        except Exception as exc:  # noqa: BLE001 - every failure is recorded and bounded by max_attempts
            log.exception("task %s failed", task.id)
            err = f"{type(exc).__name__}: {exc}"
            return self.store.fail(task.id, task.lease_token, err), None, err

    def run_once(self) -> list[str]:
        """Claim up to `concurrency` tasks, run them in parallel, wait for all. Returns final statuses."""
        if self._stop.is_set():
            return []
        tasks = self.store.claim(self.worker_id, list(self.handlers), self.lease_seconds, self.concurrency)
        if not tasks:
            return []
        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            return list(pool.map(self._execute, tasks))

    def run_forever(self, poll_seconds: float = 5.0, tick: Callable[[datetime], None] | None = None,
                    heartbeat_path: str | None = None) -> None:
        """Main loop. `tick` (e.g. Scheduler.tick) runs each iteration. Stops cleanly after in-flight tasks.
        `heartbeat_path`: a file touched every iteration, read by the container health check (`aiq health`).
        Slots are refilled as they free up, so a long research task never holds back the others; one extra slot is
        reserved for TIME_CRITICAL_KINDS even while every normal slot is busy."""
        inflight: dict[Future, tuple[str, bool]] = {}
        with ThreadPoolExecutor(max_workers=self.concurrency + 1) as pool:
            while not self._stop.is_set():
                claimed, ok = 0, True
                # errors (e.g. a database outage) never end the loop: leaving it would wait for the in-flight tasks
                # while nothing else runs. The heartbeat stays stale until an iteration succeeds, so it is visible.
                try:
                    if tick:
                        tick(datetime.now(UTC))
                except Exception:  # noqa: BLE001
                    ok = False
                    log.exception("scheduler tick failed; retrying")
                try:
                    claimed = self._fill(pool, inflight)
                except Exception:  # noqa: BLE001
                    ok = False
                    log.exception("claiming tasks failed; retrying")
                if heartbeat_path and ok:
                    try:
                        with open(heartbeat_path, "w") as fh:
                            fh.write(datetime.now(UTC).isoformat())
                    except OSError as exc:  # never fatal: the health check reports the stale heartbeat
                        log.warning("heartbeat file %s not writable: %s", heartbeat_path, exc)
                if not claimed and inflight:
                    wait(inflight, timeout=poll_seconds, return_when=FIRST_COMPLETED)
                elif not claimed:
                    self._stop.wait(poll_seconds)

    def _fill(self, pool: ThreadPoolExecutor, inflight: dict[Future, tuple[str, bool]]) -> int:
        """Reap finished tasks and claim new ones into free slots. Values: (task id, reserved lane)."""
        for f in [f for f in inflight if f.done()]:
            del inflight[f]
            if f.exception() is not None:   # e.g. the lease was lost while recording a failure: it is reclaimed later
                log.error("task execution error: %s", f.exception())
        n = 0
        critical = [k for k in self.handlers if k in TIME_CRITICAL_KINDS]
        for reserved, kinds, size in ((False, list(self.handlers), self.concurrency), (True, critical, 1)):
            free = size - sum(1 for _, r in inflight.values() if r is reserved)
            if self._stop.is_set() or free <= 0 or not kinds:
                continue
            running = {tid for tid, _ in inflight.values()}
            for t in self.store.claim(self.worker_id, kinds, self.lease_seconds, free, exclude=running):
                inflight[pool.submit(self._execute, t)] = (t.id, reserved)
                n += 1
        return n

    def stop(self) -> None:
        self._stop.set()
