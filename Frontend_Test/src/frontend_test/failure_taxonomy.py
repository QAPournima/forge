"""Failure classification and low-noise alert-throttling, ported from messaging-observability.

Ported from:
- services/messaging-canary/src/failure-type.ts (failure_type_for_status, the three-way
  send / delivery_failed / delivery_timeout split)
- services/messaging-canary/src/handler.ts (should_notify_failure / should_notify_recovery,
  the streak thresholds: notify at streak 3, then every 5th; recover-notify once streak was >= 3)

Copied and owned here rather than imported — see README.md's "Design note."
"""

from typing import Literal

CanaryFailureType = Literal["send", "delivery_failed", "delivery_timeout"]

CANARY_FAILURE_TYPES: tuple[CanaryFailureType, ...] = (
    "send",
    "delivery_failed",
    "delivery_timeout",
)

_NEVER_LEFT_STATUSES = {"not_sent", "failed"}
_CARRIER_REPORTED_FAILURE_STATUSES = {"undelivered"}


def failure_type_for_status(status: str | None) -> CanaryFailureType:
    if status is None:
        return "delivery_timeout"
    if status in _NEVER_LEFT_STATUSES:
        return "send"
    if status in _CARRIER_REPORTED_FAILURE_STATUSES:
        return "delivery_failed"
    return "delivery_timeout"


def should_notify_failure(consecutive_failures: int) -> bool:
    """Notify at streak 3, then every 5th failure after that (3, 5, 10, 15, ...)."""
    return consecutive_failures == 3 or (consecutive_failures > 3 and consecutive_failures % 5 == 0)


def should_notify_recovery(previous_failures: int) -> bool:
    """Only worth a recovery notification if the failure streak had actually reached the
    alerting threshold — a recovery after 1-2 silent failures was never announced as broken,
    so announcing its recovery would be a notification about nothing anyone saw."""
    return previous_failures >= 3
