from frontend_test.markers import (
    find_execution_id,
    ping_text,
    pong_text,
    parse_ping,
    parse_pong,
)

SAMPLE_ID = "8e7f986c-089a-4ec3-8ea5-32e92a7d1745"


def test_ping_text_roundtrip():
    text = ping_text(SAMPLE_ID)
    assert text == f"ping {SAMPLE_ID}"
    assert parse_ping(text) == SAMPLE_ID


def test_pong_text_roundtrip():
    text = pong_text(SAMPLE_ID)
    assert text == f"pong {SAMPLE_ID}"
    assert parse_pong(text) == SAMPLE_ID


def test_parse_ping_is_case_insensitive():
    assert parse_ping(f"PING {SAMPLE_ID.upper()}") == SAMPLE_ID


def test_parse_ping_rejects_pong_text():
    assert parse_ping(pong_text(SAMPLE_ID)) is None


def test_parse_pong_rejects_ping_text():
    assert parse_pong(ping_text(SAMPLE_ID)) is None


def test_parse_ping_none_input():
    assert parse_ping(None) is None


def test_parse_ping_rejects_extra_text():
    assert parse_ping(f"hey ping {SAMPLE_ID} there") is None


def test_find_execution_id_extracts_bare_uuid():
    assert find_execution_id(SAMPLE_ID) == SAMPLE_ID


def test_find_execution_id_extracts_uuid_from_surrounding_text():
    assert find_execution_id(f"some message with {SAMPLE_ID} embedded") == SAMPLE_ID


def test_find_execution_id_none_when_absent():
    assert find_execution_id("no id here") is None


def test_find_execution_id_none_input():
    assert find_execution_id(None) is None
