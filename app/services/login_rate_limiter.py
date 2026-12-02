from __future__ import annotations

import asyncio
from collections import deque
from datetime import UTC, datetime, timedelta


class LoginRateLimiter:
    """Bound completed and in-flight attempts for the single-worker NAS app."""

    def __init__(
        self, *, max_failures: int, window_seconds: int, max_clients: int = 4096
    ) -> None:
        self.max_failures = max_failures
        self.window = timedelta(seconds=window_seconds)
        self.max_clients = max_clients
        self._failures: dict[str, deque[datetime]] = {}
        self._lock = asyncio.Lock()

    async def reserve_attempt(self, key: str, *, now: datetime | None = None) -> int | None:
        current = now or datetime.now(UTC)
        async with self._lock:
            self._discard_expired_clients(current)
            failures = self._failures.get(key)
            if failures is None:
                if len(self._failures) >= self.max_clients:
                    return int(self.window.total_seconds()) + 1
                failures = self._failures[key] = deque()
            if len(failures) >= self.max_failures:
                return self._remaining(failures, current)
            failures.append(current)
            return None

    async def retry_after(self, key: str, *, now: datetime | None = None) -> int | None:
        current = now or datetime.now(UTC)
        async with self._lock:
            self._discard_expired_clients(current)
            failures = self._failures.get(key)
            if not failures or len(failures) < self.max_failures:
                return None
            return self._remaining(failures, current)

    async def record_failure(self, key: str, *, now: datetime | None = None) -> None:
        await self.reserve_attempt(key, now=now)

    async def clear(self, key: str) -> None:
        async with self._lock:
            self._failures.pop(key, None)

    def _discard_expired(self, failures: deque[datetime], now: datetime) -> None:
        cutoff = now - self.window
        while failures and failures[0] <= cutoff:
            failures.popleft()

    def _discard_expired_clients(self, now: datetime) -> None:
        for key, failures in list(self._failures.items()):
            self._discard_expired(failures, now)
            if not failures:
                del self._failures[key]

    def _remaining(self, failures: deque[datetime], now: datetime) -> int:
        remaining = self.window - (now - failures[0])
        return max(1, int(remaining.total_seconds()) + 1)
