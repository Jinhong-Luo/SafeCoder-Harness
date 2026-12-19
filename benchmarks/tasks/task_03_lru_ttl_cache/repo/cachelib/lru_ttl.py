"""In-memory LRU cache with per-entry TTL and injectable clock."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from typing import Any


class LRUTTLCache:
    def __init__(
        self,
        capacity: int,
        default_ttl: float,
        clock: Callable[[], float],
    ) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be > 0")
        self.capacity = capacity
        self.default_ttl = default_ttl
        self.clock = clock
        self._store: OrderedDict[str, tuple[Any, float]] = OrderedDict()

    def _purge_expired(self, now: float) -> None:
        # BUG 1: uses `>` instead of `>=`, leaving entries alive at exact expiry boundary
        expired = [k for k, (_, exp) in self._store.items() if now > exp]
        for k in expired:
            del self._store[k]

    def get(self, key: str, default: Any = None) -> Any:
        now = self.clock()
        if key not in self._store:
            return default
        val, exp = self._store[key]
        if now >= exp:
            del self._store[key]
            return default
        # BUG 2: does not move key to most-recently-used position on get
        return val

    def put(self, key: str, value: Any, ttl: float | None = None) -> None:
        now = self.clock()
        effective_ttl = self.default_ttl if ttl is None else ttl
        if effective_ttl <= 0:
            self._store.pop(key, None)
            return
        expires_at = now + effective_ttl
        if key in self._store:
            self._store[key] = (value, expires_at)
            # BUG 3: does not refresh LRU recency on update
            return
        # BUG 4: forgets to purge expired entries before evicting oldest live entry
        if len(self._store) >= self.capacity:
            self._store.popitem(last=False)
        self._store[key] = (value, expires_at)

    def __len__(self) -> int:
        self._purge_expired(self.clock())
        return len(self._store)
