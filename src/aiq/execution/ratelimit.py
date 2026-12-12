"""Token-bucket rate limiter (client side) with an injectable clock and sleeper for deterministic tests."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable


class TokenBucket:
    def __init__(self, rate_per_second: float, capacity: float | None = None,
                 clock: Callable[[], float] = time.monotonic, sleeper: Callable[[float], None] = time.sleep):
        if rate_per_second <= 0:
            raise ValueError("rate must be positive")
        self.rate = rate_per_second
        self.capacity = capacity if capacity is not None else max(1.0, rate_per_second)
        self.clock, self.sleeper = clock, sleeper
        self.tokens = self.capacity
        self.updated = clock()
        self.waited = 0.0
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now

    def try_acquire(self, n: float = 1.0) -> float:
        """Take n tokens if available and return 0, otherwise return the seconds to wait (nothing taken)."""
        with self._lock:
            self._refill()
            if self.tokens >= n:
                self.tokens -= n
                return 0.0
            return (n - self.tokens) / self.rate

    def acquire(self, n: float = 1.0) -> None:
        while (wait := self.try_acquire(n)) > 0:
            self.waited += wait
            self.sleeper(wait)
