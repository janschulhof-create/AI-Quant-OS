"""Configurable periodic schedules. Each period produces exactly one task (idempotency key = kind + period bucket),
so restarts and duplicate scheduler instances never double-schedule work."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from .task_store import TaskStore


class Schedule(BaseModel):
    kind: str
    every_seconds: int = Field(ge=60)
    payload: dict = Field(default_factory=dict)
    enabled: bool = True
    max_attempts: int = Field(3, ge=1, le=10)


class Scheduler:
    def __init__(self, store: TaskStore, schedules: list[Schedule]):
        self.store, self.schedules = store, schedules

    def tick(self, now: datetime) -> list[str]:
        created = []
        for sch in self.schedules:
            if not sch.enabled:
                continue
            bucket = int(now.timestamp()) // sch.every_seconds
            key = f"schedule:{sch.kind}:{sch.every_seconds}:{bucket}"
            row = self.store.enqueue(sch.kind, sch.payload, key, max_attempts=sch.max_attempts)
            created.append(row.id)
        return created
