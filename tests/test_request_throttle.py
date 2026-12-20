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


def test_request_throttle_preserves_active_keys_when_capacity_is_reached():
    now = [10.0]
    throttle = RequestThrottle(
        max_requests=1,
        window_seconds=60,
        max_keys=1,
        clock=lambda: now[0],
    )

    assert throttle.retry_after("first") == 0
    assert throttle.retry_after("second") == 60

    assert len(throttle._records) == 1
    assert "first" in throttle._records
    assert "second" not in throttle._records

    now[0] += 60
    assert throttle.retry_after("second") == 0
    assert "second" in throttle._records


def test_request_throttle_capacity_waits_for_earliest_key_expiry():
    now = [10.0]
    throttle = RequestThrottle(
        max_requests=2,
        window_seconds=60,
        max_keys=2,
        clock=lambda: now[0],
    )

    assert throttle.retry_after("first") == 0
    now[0] += 10
    assert throttle.retry_after("second") == 0
    now[0] += 5

    assert throttle.retry_after("third") == 45
    assert list(throttle._records) == ["first", "second"]


def test_request_throttle_prunes_expired_keys_before_rejecting_new_key():
    now = [10.0]
    throttle = RequestThrottle(
        max_requests=1,
        window_seconds=60,
        max_keys=1,
        clock=lambda: now[0],
    )

    assert throttle.retry_after("first") == 0
    now[0] += 60

    assert throttle.retry_after("second") == 0
    assert list(throttle._records) == ["second"]


def test_request_throttle_rejects_invalid_limits():
    for kwargs in (
        {"max_requests": 0, "window_seconds": 60},
        {"max_requests": 1, "window_seconds": 0},
        {"max_requests": 1, "window_seconds": 60, "max_keys": 0},
    ):
        try:
            RequestThrottle(**kwargs)
        except ValueError:
            continue
        raise AssertionError("Invalid throttle configuration was accepted")
