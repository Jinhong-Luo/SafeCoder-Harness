"""Multi-tenant token bucket rate limiter."""

from __future__ import annotations

from collections.abc import Callable


class TokenBucketLimiter:
    def __init__(
        self,
        capacity: float,
        refill_rate: float,
        clock: Callable[[], float],
    ) -> None:
        if capacity <= 0 or refill_rate < 0:
            raise ValueError("Invalid bucket parameters")
        self.capacity = float(capacity)
        self.refill_rate = float(refill_rate)
        self.clock = clock
        self._state: dict[str, tuple[float, float]] = {}

    def allow(self, tenant: str, cost: float = 1.0) -> bool:
        # BUG 1: does not reject cost <= 0
        now = self.clock()
        if tenant not in self._state:
            tokens, last_ts = self.capacity, now
        else:
            tokens, last_ts = self._state[tenant]
        # BUG 2: backward clock yields negative elapsed, draining tokens
        elapsed = now - last_ts
        # BUG 3: does not cap refilled tokens at self.capacity
        tokens = tokens + elapsed * self.refill_rate
        # BUG 4: drains tokens even when denied!
        tokens -= cost
        self._state[tenant] = (max(0.0, tokens), now)
        return tokens >= 0.0
