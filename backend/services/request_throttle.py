from __future__ import annotations

from collections import deque
from math import ceil
from threading import Lock
from time import monotonic
from collections.abc import Callable

from fastapi import HTTPException


class RequestThrottle:
    """Bounded, process-local sliding-window limiter for the single-API demo."""

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: int,
        clock: Callable[[], float] = monotonic,
        max_keys: int = 10_000,
    ) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._clock = clock
        self._max_keys = max_keys
        self._lock = Lock()
        self._records: dict[str, deque[float]] = {}

    def retry_after(self, key: str) -> int:
        with self._lock:
            now = self._clock()
            events = self._records.get(key, deque())
            while events and now - events[0] >= self.window_seconds:
                events.popleft()

            if len(events) >= self.max_requests:
                return max(1, ceil(self.window_seconds - (now - events[0])))

            events.append(now)
            self._records[key] = events

            if len(self._records) > self._max_keys:
                self._prune_empty_records()

            return 0

    def _prune_empty_records(self) -> None:
        for key in list(self._records):
            if not self._records[key]:
                del self._records[key]

    def clear(self) -> None:
        with self._lock:
            self._records.clear()


def enforce_rate_limit(throttle: RequestThrottle, key: str) -> None:
    retry_after = throttle.retry_after(key)
    if retry_after:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )


query_throttle = RequestThrottle(max_requests=5, window_seconds=60)
upload_throttle = RequestThrottle(max_requests=5, window_seconds=60)
openrouter_free_throttle = RequestThrottle(max_requests=50, window_seconds=86_400)
