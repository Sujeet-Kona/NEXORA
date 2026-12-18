import pytest

from backend.services.request_throttle import RequestThrottle


def test_request_throttle_limits_and_expires_sliding_window():
    now = [100.0]
    throttle = RequestThrottle(
        max_requests=2,
        window_seconds=60,
        clock=lambda: now[0],
    )

    assert throttle.retry_after("org:1:user:1") == 0
    assert throttle.retry_after("org:1:user:1") == 0
    assert throttle.retry_after("org:1:user:1") == 60
    assert throttle.retry_after("org:1:user:2") == 0

    now[0] += 60
    assert throttle.retry_after("org:1:user:1") == 0


def test_request_throttle_returns_remaining_retry_after():
    now = [10.0]
    throttle = RequestThrottle(
        max_requests=1,
        window_seconds=30,
        clock=lambda: now[0],
    )

    assert throttle.retry_after("query:user") == 0
    now[0] += 11.2
    assert throttle.retry_after("query:user") == 19


def test_request_throttle_bounds_tracked_keys():
    throttle = RequestThrottle(
        max_requests=1,
        window_seconds=60,
        max_keys=1,
        clock=lambda: 10.0,
    )

    throttle.retry_after("first")
    throttle.retry_after("second")

    assert len(throttle._records) == 1
    assert "second" in throttle._records
