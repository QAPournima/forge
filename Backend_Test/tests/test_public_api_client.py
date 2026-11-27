from unittest.mock import MagicMock, patch

import pytest

from lib.public_api_client import DENYLISTED_COMPANY_IDS, DenylistedCompanyError, send_message, send_native_message


def test_send_message_refuses_denylisted_company():
    with pytest.raises(DenylistedCompanyError):
        send_message(
            company_id="488261",
            line_id="810742",
            to_number="+15550001003",
            body="test",
            base_url="https://example.invalid",
            api_id="id",
            api_token="token",
        )


@patch("lib.public_api_client.requests.post")
def test_send_message_denylist_guard_blocks_before_network_call(mock_post):
    with pytest.raises(DenylistedCompanyError):
        send_message(
            company_id="488261",
            line_id="810742",
            to_number="+15550001003",
            body="test",
            base_url="https://example.invalid",
            api_id="id",
            api_token="token",
        )

    mock_post.assert_not_called()


def test_send_message_refuses_denylisted_line():
    with pytest.raises(DenylistedCompanyError):
        send_message(
            company_id="999999",
            line_id="810742",
            to_number="+15550001003",
            body="test",
            base_url="https://example.invalid",
            api_id="id",
            api_token="token",
        )


@patch("lib.public_api_client.requests.post")
def test_send_message_denylisted_line_guard_blocks_before_network_call(mock_post):
    with pytest.raises(DenylistedCompanyError):
        send_message(
            company_id="999999",
            line_id="810742",
            to_number="+15550001003",
            body="test",
            base_url="https://example.invalid",
            api_id="id",
            api_token="token",
        )

    mock_post.assert_not_called()


def test_send_message_refuses_non_staging_base_url():
    with pytest.raises(DenylistedCompanyError):
        send_message(
            company_id="999999",
            line_id="111111",
            to_number="+15550001003",
            body="test",
            base_url="https://api.example.com",
            api_id="id",
            api_token="token",
        )


@patch("lib.public_api_client.requests.post")
def test_send_message_non_staging_base_url_guard_blocks_before_network_call(mock_post):
    with pytest.raises(DenylistedCompanyError):
        send_message(
            company_id="999999",
            line_id="111111",
            to_number="+15550001003",
            body="test",
            base_url="https://api.example.com",
            api_id="id",
            api_token="token",
        )

    mock_post.assert_not_called()


@patch("lib.public_api_client.requests.post")
def test_send_message_returns_message_id_on_success(mock_post):
    mock_response = MagicMock()
    mock_response.json.return_value = {"message": {"id": "msg-123"}}
    mock_post.return_value = mock_response

    result = send_message(
        company_id="999999",
        line_id="111111",
        to_number="+15550001003",
        body="test",
        base_url="https://api.example.com",
        api_id="id",
        api_token="token",
    )

    assert result == "msg-123"
    mock_post.assert_called_once_with(
        "https://api.example.com/v1/numbers/111111/messages/send",
        json={"to": "+15550001003", "body": "test"},
        auth=("id", "token"),
        timeout=10,
    )


def test_send_native_message_refuses_denylisted_line():
    with pytest.raises(DenylistedCompanyError):
        send_native_message(
            company_id="999999",
            line_id="810742",
            to_number="+15550001003",
            body="test",
            base_url="https://example.invalid",
            api_id="id",
            api_token="token",
        )


@patch("lib.public_api_client.requests.post")
def test_send_native_message_denylist_guard_blocks_before_network_call(mock_post):
    with pytest.raises(DenylistedCompanyError):
        send_native_message(
            company_id="488261",
            line_id="810742",
            to_number="+15550001003",
            body="test",
            base_url="https://example.invalid",
            api_id="id",
            api_token="token",
        )

    mock_post.assert_not_called()


@patch("lib.public_api_client.requests.post")
def test_send_native_message_returns_message_id_on_success(mock_post):
    mock_response = MagicMock()
    mock_response.json.return_value = {"message": {"id": "msg-456"}}
    mock_post.return_value = mock_response

    result = send_native_message(
        company_id="999999",
        line_id="111111",
        to_number="+15550001003",
        body="test",
        base_url="https://api.example.com",
        api_id="id",
        api_token="token",
    )

    assert result == "msg-456"
    mock_post.assert_called_once_with(
        "https://api.example.com/v1/numbers/111111/messages/native/send",
        json={"to": "+15550001003", "body": "test"},
        auth=("id", "token"),
        timeout=10,
    )
