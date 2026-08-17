"""A token bucket sized for PlusVibe's documented 5 requests/second limit."""

from __future__ import annotations

import threading
import time


class RateLimiter:
    """Thread-safe token bucket.

    PlusVibe documents a flat 5 rps ceiling plus an internal weighting system
    that makes some database-heavy endpoints count for more than one request.
    ``acquire(cost=n)`` lets callers spend more than one token for those.
    """

    def __init__(self, rate: float = 5.0, burst: float | None = None, *, sleep=time.sleep, clock=time.monotonic):
        if rate <= 0:
            raise ValueError("rate must be positive")
        self.rate = float(rate)
        self.capacity = float(burst if burst is not None else rate)
        self._tokens = self.capacity
        self._clock = clock
        self._sleep = sleep
        self._updated = clock()
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = self._clock()
        elapsed = now - self._updated
        if elapsed > 0:
            self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
            self._updated = now

    def acquire(self, cost: float = 1.0) -> float:
        """Block until ``cost`` tokens are available. Returns seconds waited."""
        if cost > self.capacity:
            cost = self.capacity
        waited = 0.0
        while True:
            with self._lock:
                self._refill()
                if self._tokens >= cost:
                    self._tokens -= cost
                    return waited
                deficit = cost - self._tokens
                delay = deficit / self.rate
            self._sleep(delay)
            waited += delay
