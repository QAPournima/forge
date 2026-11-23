"""Working-hours clock for threads that wait for the person: when has a thread been quiet long enough?"""

from __future__ import annotations

from datetime import datetime, timedelta


def working_hours_between(start: datetime, end: datetime, weekdays, start_hour: int, end_hour: int) -> float:
    """Hours between start and end that fall inside the schedule (weekdays 1=Mon..7=Sun, 0 also = Sunday)."""
    days = {7 if d == 0 else d for d in weekdays}
    end = end.astimezone(start.tzinfo) if start.tzinfo else end
    total, day = 0.0, start.replace(hour=0, minute=0, second=0, microsecond=0)
    while day <= end:
        if day.isoweekday() in days:
            lo, hi = max(start, day.replace(hour=start_hour)), min(end, day.replace(hour=end_hour))
            if hi > lo:
                total += (hi - lo).total_seconds() / 3600
        day += timedelta(days=1)
    return total


def last_activity(g: dict) -> tuple[float | None, str]:
    """(Slack ts of the newest sign of life in a thread, "ack" when that is the person's acknowledgement else "idle").
    Reads last_seen_ts, shown_ts, hinted_ts, woke_ts, ack_ts and ack_at (when an ack was noticed); missing fields are skipped."""
    best, kind = None, "idle"
    for name in ("last_seen_ts", "shown_ts", "hinted_ts", "woke_ts", "ack_ts", "ack_at"):
        try:
            ts = float(g.get(name))
        except (TypeError, ValueError):
            continue
        if best is None or ts >= best:
            best, kind = ts, "ack" if name in ("ack_ts", "ack_at") else "idle"
    return best, kind
