from datetime import datetime, timezone

from cdo_agent import idle

WD = (1, 2, 3, 4, 5)


def at(day, hour, minute=0):
    return datetime(2026, 10, day, hour, minute, tzinfo=timezone.utc)  # 6 Oct 2026 is a Tuesday


def hours(start, end, weekdays=WD):
    return idle.working_hours_between(start, end, weekdays, 8, 19)


def test_hours_inside_one_working_day():
    assert hours(at(6, 10), at(6, 13, 30)) == 3.5


def test_overnight_counts_only_working_hours():
    # 17:30 Tue to 19:00 is 1.5h, then 08:00 to 09:30 Wed is 1.5h more
    assert hours(at(6, 17, 30), at(7, 9, 30)) == 3.0
    assert hours(at(6, 11, 30), at(7, 8, 0)) == 7.5   # yesterday 11:30 is well past 3h by 08:00


def test_weekend_is_skipped_and_weekdays_come_from_config():
    assert hours(at(9, 18), at(12, 9)) == 2.0          # Fri 18:00 to Mon 09:00: 1h + 1h
    assert hours(at(10, 10), at(11, 18)) == 0.0         # all inside the weekend
    assert hours(at(10, 10), at(11, 18), weekdays=(1, 2, 3, 4, 5, 6, 7)) == 19.0   # Sat 10:00-19:00 is 9h, Sun 08:00-18:00 is 10h


def test_end_before_start_or_outside_hours_is_zero():
    assert hours(at(6, 12), at(6, 11)) == 0.0
    assert hours(at(6, 19, 30), at(7, 7, 30)) == 0.0


def test_sunday_can_be_written_as_zero_or_seven():
    assert hours(at(11, 8), at(11, 10), weekdays=(0,)) == 2.0
    assert hours(at(11, 8), at(11, 10), weekdays=(7,)) == 2.0


def test_last_activity_is_the_latest_of_the_known_fields_and_says_if_it_is_an_ack():
    g = {"last_seen_ts": "100.0", "hinted_ts": "300.0", "woke_ts": "200.0"}
    assert idle.last_activity(g) == (300.0, "idle")
    assert idle.last_activity({**g, "ack_ts": "400.5"}) == (400.5, "ack")
    assert idle.last_activity({**g, "ack_ts": "50.0", "ack_at": "500.0"}) == (500.0, "ack")
    assert idle.last_activity({"last_seen_ts": "100.0", "ack_ts": "50.0"}) == (100.0, "idle")
    assert idle.last_activity({}) == (None, "idle")
