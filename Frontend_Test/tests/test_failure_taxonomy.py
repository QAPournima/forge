from frontend_test.failure_taxonomy import (
    failure_type_for_status,
    should_notify_failure,
    should_notify_recovery,
)


def test_failure_type_none_status_is_timeout():
    assert failure_type_for_status(None) == "delivery_timeout"


def test_failure_type_never_left_statuses_are_send():
    assert failure_type_for_status("not_sent") == "send"
    assert failure_type_for_status("failed") == "send"


def test_failure_type_undelivered_is_delivery_failed():
    assert failure_type_for_status("undelivered") == "delivery_failed"


def test_failure_type_unknown_status_defaults_to_timeout():
    assert failure_type_for_status("pending") == "delivery_timeout"
    assert failure_type_for_status("some_future_status") == "delivery_timeout"


def test_should_notify_failure_thresholds():
    # No notification below streak 3
    for count in (0, 1, 2):
        assert should_notify_failure(count) is False
    # First notification at exactly 3
    assert should_notify_failure(3) is True
    # Not at 4
    assert should_notify_failure(4) is False
    # Then every 5th after that: 5, 10, 15...
    assert should_notify_failure(5) is True
    assert should_notify_failure(6) is False
    assert should_notify_failure(10) is True
    assert should_notify_failure(15) is True
    assert should_notify_failure(12) is False


def test_should_notify_recovery_only_after_real_alert_threshold():
    assert should_notify_recovery(0) is False
    assert should_notify_recovery(1) is False
    assert should_notify_recovery(2) is False
    assert should_notify_recovery(3) is True
    assert should_notify_recovery(10) is True
