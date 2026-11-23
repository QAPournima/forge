"""The validate rules QualityHub shares with the canary's ticket_ci, kept small and standalone (no AI client import)."""

from ondemand import ai_rules

ROWS = [
    {"id": "S-01", "title": "A", "priority": "P3"},
    {"id": "S-02", "title": "B", "priority": "P1"},
    {"id": "S-03", "title": "C", "priority": "P2", "test": "tests/x_live.py"},
    {"id": "S-04", "title": "D <b>", "priority": "P2", "limit": {"kind": "data", "reason": "no line"}},
    {"id": "S-05", "title": "E", "priority": "P1", "category": "signal"},
    {"id": "S-06", "title": "F", "priority": "P2"},
]


def test_only_rows_with_no_test_no_limit_and_no_signal_are_written_by_the_ai():
    assert [r["id"] for r in ai_rules.ai_rows(ROWS)] == ["S-02", "S-06", "S-01"]


def test_rows_without_ids_or_priority_still_count():
    assert len(ai_rules.ai_rows([{"title": "x"}, "junk", {"title": "y", "priority": "P1"}])) == 2


def test_split_gives_part_one_the_larger_half_p1_first():
    one, two = ai_rules.split_ai_rows(ai_rules.ai_rows(ROWS))
    assert [r["id"] for r in one] == ["S-02", "S-06"] and [r["id"] for r in two] == ["S-01"]


def test_limit_lines_name_the_row_and_the_reason():
    assert ai_rules.limit_lines(ROWS) == [
        "S-04 D <b>: Skipped: Limitation to run with data – please provide the required test data for testing (no line)"]
    assert ai_rules.limit_lines([{"title": "x"}]) == []


def test_over_45_minutes_is_split():
    assert not ai_rules.needs_split(3, 4) and ai_rules.needs_split(5, 12)
