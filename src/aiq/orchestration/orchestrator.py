"""Chief Orchestrator runtime: executes durable tasks with bounded concurrency and safe shutdown.

Handlers are plain deterministic callables (or agents behind the LLM gateway). A handler returns a result dict
and may return follow-up tasks; spawning is bounded by the task store's depth limit and idempotency keys.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .task_store import DepthExceeded, LeaseLost, TaskRow, TaskStore

log = logging.getLogger("aiq.orchestrator")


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


Handler = Callable[[TaskRow], HandlerResult]


class Orchestrator:
    def __init__(self, store: TaskStore, handlers: dict[str, Handler], worker_id: str = "orchestrator-1",
                 concurrency: int = 2, lease_seconds: int = 300):
        if concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        self.store, self.handlers, self.worker_id = store, handlers, worker_id
        self.concurrency, self.lease_seconds = concurrency, lease_seconds
        self._stop = threading.Event()

    def _execute(self, task: TaskRow) -> str:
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
            return "SUCCEEDED"
        except LeaseLost:
            log.error("lease lost for task %s; result discarded", task.id)
            return "LEASE_LOST"
        except PermanentError as exc:
            return self.store.fail(task.id, task.lease_token, f"permanent: {exc}", permanent=True)
        except Exception as exc:  # noqa: BLE001 - every failure is recorded and bounded by max_attempts
            return self.store.fail(task.id, task.lease_token, f"{type(exc).__name__}: {exc}")

    def run_once(self) -> list[str]:
        """Claim up to `concurrency` tasks, run them in parallel, wait for all. Returns final statuses."""
        if self._stop.is_set():
            return []
        tasks = self.store.claim(self.worker_id, list(self.handlers), self.lease_seconds, self.concurrency)
        if not tasks:
            return []
        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            return list(pool.map(self._execute, tasks))

    def run_forever(self, poll_seconds: float = 5.0, tick: Callable[[datetime], None] | None = None) -> None:
        """Main loop. `tick` (e.g. Scheduler.tick) runs each iteration. Stops cleanly after in-flight tasks."""
        while not self._stop.is_set():
            if tick:
                tick(datetime.now(UTC))
            if not self.run_once():
                self._stop.wait(poll_seconds)

    def stop(self) -> None:
        self._stop.set()
