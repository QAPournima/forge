import json
from unittest.mock import MagicMock, patch

import pytest

from lib.webhook_receiver import WebhookNotReceivedError, get_webhook_payload, list_request_ids


@patch("lib.webhook_receiver.requests.get")
def test_list_request_ids_returns_uuids_from_response(mock_get):
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [{"uuid": "id-1"}, {"uuid": "id-2"}]}
    mock_get.return_value = mock_response

    result = list_request_ids(receiver_uuid="test-uuid")

    assert result == {"id-1", "id-2"}


@patch("lib.webhook_receiver.time.sleep", return_value=None)
@patch("lib.webhook_receiver.requests.get")
def test_get_webhook_payload_returns_first_request_not_in_known_ids(mock_get, mock_sleep):
    new_payload = {"data": {"id": "whatever-arrived"}}
    old_payload = {"data": {"id": "old"}}
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "data": [
            {"uuid": "new-id", "content": json.dumps(new_payload)},
            {"uuid": "old-id", "content": json.dumps(old_payload)},
        ]
    }
    mock_get.return_value = mock_response

    result = get_webhook_payload(known_request_ids={"old-id"}, timeout_s=5, receiver_uuid="test-uuid")

    assert result == (new_payload, 1)


@patch("lib.webhook_receiver.time.sleep", return_value=None)
@patch("lib.webhook_receiver.requests.get")
def test_get_webhook_payload_reports_count_when_multiple_unseen(mock_get, mock_sleep):
    first_payload = {"data": {"id": "first-arrived"}}
    second_payload = {"data": {"id": "second-arrived"}}
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "data": [
            {"uuid": "new-id-1", "content": json.dumps(first_payload)},
            {"uuid": "new-id-2", "content": json.dumps(second_payload)},
            {"uuid": "old-id", "content": json.dumps({"data": {"id": "old"}})},
        ]
    }
    mock_get.return_value = mock_response

    result = get_webhook_payload(known_request_ids={"old-id"}, timeout_s=5, receiver_uuid="test-uuid")

    assert result == (first_payload, 2)


@patch("lib.webhook_receiver.time.sleep", return_value=None)
@patch("lib.webhook_receiver.requests.get")
def test_get_webhook_payload_with_matcher_skips_non_matching_unseen_payloads(mock_get, mock_sleep):
    unrelated_payload = {"data": {"id": "unrelated-message"}}
    target_payload = {"data": {"id": "the-one-we-sent"}}
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "data": [
            {"uuid": "new-id-1", "content": json.dumps(unrelated_payload)},
            {"uuid": "new-id-2", "content": json.dumps(target_payload)},
        ]
    }
    mock_get.return_value = mock_response

    result = get_webhook_payload(
        known_request_ids=set(),
        timeout_s=5,
        receiver_uuid="test-uuid",
        matcher=lambda p: p.get("data", {}).get("id") == "the-one-we-sent",
    )

    assert result == (target_payload, 2)


@patch("lib.webhook_receiver.time.sleep", return_value=None)
@patch("lib.webhook_receiver.time.monotonic")
@patch("lib.webhook_receiver.requests.get")
def test_get_webhook_payload_with_matcher_keeps_polling_until_a_match_arrives(
    mock_get, mock_monotonic, mock_sleep
):
    unrelated_payload = {"data": {"id": "unrelated-message"}}
    target_payload = {"data": {"id": "the-one-we-sent"}}
    first_poll = MagicMock()
    first_poll.json.return_value = {
        "data": [{"uuid": "new-id-1", "content": json.dumps(unrelated_payload)}]
    }
    second_poll = MagicMock()
    second_poll.json.return_value = {
        "data": [
            {"uuid": "new-id-1", "content": json.dumps(unrelated_payload)},
            {"uuid": "new-id-2", "content": json.dumps(target_payload)},
        ]
    }
    mock_get.side_effect = [first_poll, second_poll]
    mock_monotonic.side_effect = [0, 0, 1]

    result = get_webhook_payload(
        known_request_ids=set(),
        timeout_s=60,
        poll_interval_s=0,
        receiver_uuid="test-uuid",
        matcher=lambda p: p.get("data", {}).get("id") == "the-one-we-sent",
    )

    assert result == (target_payload, 2)


@patch("lib.webhook_receiver.time.sleep", return_value=None)
@patch("lib.webhook_receiver.time.monotonic")
@patch("lib.webhook_receiver.requests.get")
def test_get_webhook_payload_with_matcher_raises_on_timeout_when_never_matched(
    mock_get, mock_monotonic, mock_sleep
):
    unrelated_payload = {"data": {"id": "unrelated-message"}}
    mock_response = MagicMock()
    mock_response.json.return_value = {
        "data": [{"uuid": "new-id-1", "content": json.dumps(unrelated_payload)}]
    }
    mock_get.return_value = mock_response
    mock_monotonic.side_effect = [0, 0, 61]

    with pytest.raises(WebhookNotReceivedError):
        get_webhook_payload(
            known_request_ids=set(),
            timeout_s=60,
            poll_interval_s=0,
            receiver_uuid="test-uuid",
            matcher=lambda p: p.get("data", {}).get("id") == "the-one-we-sent",
        )


@patch("lib.webhook_receiver.time.sleep", return_value=None)
@patch("lib.webhook_receiver.time.monotonic")
@patch("lib.webhook_receiver.requests.get")
def test_get_webhook_payload_raises_on_timeout_when_nothing_new(mock_get, mock_monotonic, mock_sleep):
    old_payload = {"data": {"id": "old"}}
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [{"uuid": "old-id", "content": json.dumps(old_payload)}]}
    mock_get.return_value = mock_response
    # 1st call sets the deadline (0 + 60 = 60), 2nd call passes the loop's
    # "still time left" check, 3rd call is past the deadline -- ends the loop.
    mock_monotonic.side_effect = [0, 0, 61]

    with pytest.raises(WebhookNotReceivedError):
        get_webhook_payload(
            known_request_ids={"old-id"}, timeout_s=60, poll_interval_s=0, receiver_uuid="test-uuid"
        )
