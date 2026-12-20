from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
from math import ceil
from threading import Lock
from time import monotonic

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
        if max_requests <= 0:
            raise ValueError("max_requests must be greater than zero")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be greater than zero")
        if max_keys <= 0:
            raise ValueError("max_keys must be greater than zero")

        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._clock = clock
        self._max_keys = max_keys
        self._lock = Lock()
        self._records: OrderedDict[str, deque[float]] = OrderedDict()

    def _prune_expired_locked(self, now: float) -> None:
        for key, events in list(self._records.items()):
            while events and now - events[0] >= self.window_seconds:
                events.popleft()
            if not events:
                del self._records[key]

    def retry_after(self, key: str) -> int:
        with self._lock:
            now = self._clock()
            events = self._records.get(key)

            if events is None:
                if len(self._records) >= self._max_keys:
                    self._prune_expired_locked(now)
                if len(self._records) >= self._max_keys:
                    # Never evict an active key: doing so would let an attacker
                    # bypass an existing user's limit by spraying new keys.
                    earliest_expiry = min(
                        max(record) + self.window_seconds
                        for record in self._records.values()
                    )
                    return max(1, ceil(earliest_expiry - now))

                events = deque()
                self._records[key] = events
            else:
                self._records.move_to_end(key)
                while events and now - events[0] >= self.window_seconds:
                    events.popleft()

            if len(events) >= self.max_requests:
                return max(1, ceil(self.window_seconds - (now - events[0])))

            events.append(now)
            return 0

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
