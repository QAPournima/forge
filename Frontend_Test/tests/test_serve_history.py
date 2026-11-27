"""Locks in the byte-range parsing fix in scripts/serve_history.py -- see
parse_byte_range's own docstring for the real bug this closes (a suffix
range treated as starting at 0, and no validation of unsatisfiable ranges
before emitting 206 with wrong bytes)."""

from serve_history import parse_byte_range

SIZE = 1000


def test_normal_range_is_returned_as_is():
    assert parse_byte_range("bytes=0-99", SIZE) == (0, 99)


def test_open_ended_range_extends_to_end_of_resource():
    assert parse_byte_range("bytes=500-", SIZE) == (500, 999)


def test_suffix_range_counts_from_the_end_not_from_zero():
    assert parse_byte_range("bytes=-500", SIZE) == (500, 999)


def test_suffix_range_larger_than_the_whole_resource_clamps_to_the_start():
    assert parse_byte_range("bytes=-5000", SIZE) == (0, 999)


def test_zero_length_suffix_range_is_unsatisfiable():
    assert parse_byte_range("bytes=-0", SIZE) is None


def test_end_beyond_resource_size_is_clamped_not_rejected():
    assert parse_byte_range("bytes=900-999999", SIZE) == (900, 999)


def test_start_past_end_of_file_is_unsatisfiable():
    assert parse_byte_range("bytes=999999-", SIZE) is None


def test_start_after_end_is_unsatisfiable():
    assert parse_byte_range("bytes=10-5", SIZE) is None


def test_malformed_header_is_unsatisfiable():
    assert parse_byte_range("not-a-range", SIZE) is None


def test_bare_bytes_with_no_start_or_end_is_unsatisfiable():
    assert parse_byte_range("bytes=-", SIZE) is None
