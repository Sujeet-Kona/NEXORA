"""Lightweight, in-process login throttle.

Repeated failed logins for a given email are counted within a bounded failure
window; after a configurable number of consecutive failures the account is
locked out for a fixed window. The mechanism is deterministic (a caller-
supplied clock can drive it), recoverable, and requires no external service.
"""

import math
from collections.abc import Callable
from threading import Lock
from time import monotonic


_MAX_TRACKED_EMAILS = 10_000


class LoginThrottle:
    def __init__(
        self,
        *,
        max_attempts: int,
        lockout_seconds: int,
        clock: Callable[[], float] = monotonic,
        failure_window_seconds: int = 900,
    ):
        if max_attempts <= 0:
            raise ValueError("max_attempts must be greater than zero")
        if lockout_seconds < 0:
            raise ValueError("lockout_seconds cannot be negative")
        if failure_window_seconds <= 0:
            raise ValueError("failure_window_seconds must be greater than zero")

        self.max_attempts = max_attempts
        self.lockout_seconds = lockout_seconds
        self.failure_window_seconds = failure_window_seconds
        self._clock = clock
        self._lock = Lock()
        self._records: dict[str, dict[str, float]] = {}

    def _now(self) -> float:
        return self._clock()

    def _is_record_active(self, record: dict[str, float]) -> bool:
        now = self._now()
        if now < record["locked_until"]:
            return True

        return (
            record["failures"] > 0
            and now - record["last_failure_at"] < self.failure_window_seconds
        )

    def seconds_until_unlock(self, email: str) -> int:
        with self._lock:
            record = self._records.get(email)

            if record is None:
                return 0

            remaining = record["locked_until"] - self._now()
            if remaining <= 0:
                return 0

            return math.ceil(remaining)

    def is_locked(self, email: str) -> bool:
        return self.seconds_until_unlock(email) > 0

    def register_failure(self, email: str) -> int:
        """Record a failure or return a retry delay when capacity is saturated.

        Existing account state is never evicted to admit attacker-controlled
        email keys. A new key rejected at capacity must also be rate-limited by
        the caller rather than silently bypassing the per-account throttle.
        """
        with self._lock:
            now = self._now()
            record = self._records.get(email)

            if record is not None and not self._is_record_active(record):
                del self._records[email]
                record = None

            if record is None and len(self._records) >= _MAX_TRACKED_EMAILS:
                self._prune_expired_locked(now)
                if len(self._records) >= _MAX_TRACKED_EMAILS:
                    expiry_times = []
                    for active_record in self._records.values():
                        locked_until = active_record["locked_until"]
                        if locked_until > now:
                            expiry_times.append(locked_until)
                        else:
                            expiry_times.append(
                                active_record["last_failure_at"]
                                + self.failure_window_seconds
                            )
                    return max(1, math.ceil(min(expiry_times) - now))

            if record is None:
                record = {
                    "failures": 0.0,
                    "locked_until": 0.0,
                    "last_failure_at": now,
                }
                self._records[email] = record

            record["failures"] += 1
            record["last_failure_at"] = now

            if record["failures"] >= self.max_attempts:
                record["locked_until"] = now + self.lockout_seconds
                record["failures"] = 0.0

            return 0

    def reset(self, email: str) -> None:
        with self._lock:
            self._records.pop(email, None)

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def _prune_expired_locked(self, now: float) -> None:
        for email in list(self._records):
            record = self._records[email]
            failure_window_expired = (
                record["failures"] > 0
                and now - record["last_failure_at"] >= self.failure_window_seconds
            )
            lockout_expired = (
                record["failures"] <= 0
                and record["locked_until"] <= now
            )
            if failure_window_expired or lockout_expired:
                del self._records[email]
